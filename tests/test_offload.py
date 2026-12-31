import base64, hashlib, json, os, struct, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))
CONFIG = tempfile.NamedTemporaryFile("w", suffix=".toml")        # never the real settings
CONFIG.write("""[photos]
dest = "/nonexistent/fuji"
camera = "X70"
[immich]
library = "lib"
library_name = "Fuji X70"
inside = "/mnt/fuji/"
cameras_inside = "/mnt/cameras/"
trash_phone_copies = true
album = "Fuji X70"
[extras]
studio = "http://127.0.0.1:9/api/"
"""); CONFIG.flush()
os.environ["SD_OFFLOAD_CONFIG"] = CONFIG.name

import config
import deleted
import immich
import notify
import offload


def jpeg(date="2026:12:15 17:30:00", body=b"pixels", model="X70"):
    text, name = date.encode() + b"\0", model.encode() + b"\0"
    short = len(name) <= 4                                           # then it sits in the entry itself, as "X70" does
    ifd0 = struct.pack("<HHHI", 2, 0x0110, 2, len(name)) + (name.ljust(4, b"\0") if short else struct.pack("<I", 56 + len(text)))
    ifd0 += struct.pack("<HHIII", 0x8769, 4, 1, 38, 0)               # points at the EXIF block
    exif = struct.pack("<HHHIII", 1, 0x9003, 2, len(text), 56, 0)
    tiff = b"II*\0" + struct.pack("<I", 8) + ifd0 + exif + text + name
    app1 = b"Exif\0\0" + tiff
    return b"\xff\xd8\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + b"\xff\xda\0\2" + body


def raf(photo=jpeg, **kw):
    return b"FUJIFILMCCD-RAW ".ljust(84, b"\0") + struct.pack(">II", 160, 0).ljust(76, b"\0") + photo(**kw) + b"raw" * 1000


def rated(stars=0, body=b"pixels"):
    """A photo with a Fujifilm maker note (put where only its header matters)."""
    note = b"FUJIFILM" + struct.pack("<IHHHIII", 12, 1, 0x1431, 4, 1, stars, 0)
    return jpeg(body=note + body)


class Offload(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.card, self.dest = Path(t.name, "card"), Path(t.name, "fuji")
        self.dcim = self.card / "DCIM" / "100_FUJI"
        self.dcim.mkdir(parents=True); self.dest.mkdir()
        self.states = []
        p = mock.patch.object(offload, "led", self.states.append); p.start(); self.addCleanup(p.stop)
        self.sent = []
        p = mock.patch.object(notify, "send", lambda title, *a: self.sent.append(title)); p.start(); self.addCleanup(p.stop)
        offload.logging.disable(offload.logging.CRITICAL)

    def put(self, name, data, mtime=1_700_000_000):
        p = self.dcim / name; p.write_bytes(data); os.utime(p, (mtime, mtime)); return p

    def run_it(self):
        return offload.main([str(self.card), "--dest", str(self.dest)])

    def files(self):
        return sorted(str(p.relative_to(self.dest)) for p in self.dest.rglob("*") if p.is_file() and p.name != ".offload.lock")

    def test_pair_sorted_by_exif_date(self):
        self.put("DSCF0001.JPG", jpeg()); self.put("DSCF0001.RAF", raf())
        self.assertEqual(self.run_it(), 0)
        self.assertEqual(self.files(), ["2026/2026-12-15/DSCF0001.JPG", "2026/2026-12-15/DSCF0001.RAF"])
        self.assertEqual((self.dest / self.files()[1]).read_bytes(), raf())
        self.assertEqual(self.states, ["COPYING", "DONE"])
        self.assertEqual(self.sent, ["SD card copying", "SD card done"])

    def test_stars_go_to_the_editor(self):
        sent = []
        p = mock.patch.object(offload, "send_ratings", sent.append); p.start(); self.addCleanup(p.stop)
        self.put("DSCF0001.JPG", rated(4)); self.put("DSCF0001.RAF", raf(rated)); self.put("DSCF0002.JPG", rated())
        self.put("DSCF0003.JPG", jpeg())
        self.run_it()
        self.assertEqual(sent, [{"2026/2026-12-15/DSCF0001": 4, "2026/2026-12-15/DSCF0002": 0}])

    def test_rated_after_the_copy_is_the_same_photo(self):
        sent = []
        p = mock.patch.object(offload, "send_ratings", sent.append); p.start(); self.addCleanup(p.stop)
        for later in (1_700_000_000, 1_700_009_000):         # whether or not rating changes the file's time
            self.put("DSCF0001.JPG", rated()); self.put("DSCF0001.RAF", raf(rated)); self.run_it()
            before = self.files()
            self.put("DSCF0001.JPG", rated(5), later); self.put("DSCF0001.RAF", raf(rated, stars=5), later); self.run_it()
            self.assertEqual(self.files(), before)
            self.assertEqual((self.dest / before[0]).read_bytes(), rated())      # the copy is never changed
            self.assertEqual(sent[-1], {"2026/2026-12-15/DSCF0001": 5})
        # another photo with the same name, size and other stars is still another photo
        self.put("DSCF0001.JPG", rated(3, b"PIXELS"), 1_700_019_000); self.run_it()
        self.assertIn("2026/2026-12-15/DSCF0001_2.JPG", self.files())

    def test_an_editor_that_is_off_never_fails_the_copy(self):
        with mock.patch.object(offload.urllib.request, "urlopen", side_effect=OSError("off")):
            self.put("DSCF0001.JPG", rated(2))
            self.assertEqual(self.run_it(), 0)

    def test_failed_copy_is_reported(self):
        self.put("DSCF0001.JPG", jpeg())
        with mock.patch.object(offload, "copy_verified", side_effect=OSError("read error")):
            self.assertEqual(self.run_it(), 1)
        self.assertEqual(self.sent, ["SD card copying", "SD card failed"])

    def test_raf_alone_uses_its_own_exif(self):
        self.put("DSCF0002.RAF", raf(date="2025:01:02 03:04:05")); self.run_it()
        self.assertEqual(self.files(), ["2025/2025-01-02/DSCF0002.RAF"])

    def test_no_exif_falls_back_to_file_date(self):
        self.put("DSCF0002.JPG", jpeg()); self.put("DSCF0003.MOV", b"movie"); self.put("DSCF0004.JPG", b"\xff\xd8broken")
        self.assertEqual(self.run_it(), 0)
        self.assertEqual(self.files(), ["2023/2023-11-14/DSCF0003.MOV", "2023/2023-11-14/DSCF0004.JPG", "2026/2026-12-15/DSCF0002.JPG"])

    def others(self):
        d = self.dest.parent / "cameras"
        return sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file())

    def test_another_camera_gets_its_own_folder(self):
        self.put("DSCF0001.RAF", raf()); self.run_it()                # an X70 shot of the same name and day
        self.dcim.joinpath("DSCF0001.RAF").unlink()
        sent = []
        p = mock.patch.object(offload, "send_ratings", sent.append); p.start(); self.addCleanup(p.stop)
        self.put("DSCF0001.JPG", jpeg(model="FinePix J10  ")); self.put("DSCF0002.AVI", b"RIFF movie")
        self.put("DSCF0003.JPG", jpeg(model="FinePix J10", date="0000:00:00 00:00:00"))
        self.put("DSCF0004.JPG", jpeg(model="FinePix J10", body=rated(3)))
        for _ in range(2):
            self.assertEqual(self.run_it(), 0)
            self.assertEqual(self.files(), ["2026/2026-12-15/DSCF0001.RAF"])
            self.assertEqual(self.others(), ["FinePix J10/2023/2023-11-14/DSCF0002.AVI", "FinePix J10/2023/2023-11-14/DSCF0003.JPG",
                                             "FinePix J10/2026/2026-12-15/DSCF0001.JPG", "FinePix J10/2026/2026-12-15/DSCF0004.JPG"])
        self.assertEqual(sent, [])                                    # the editor hears nothing

    def test_odd_camera_names_stay_inside_the_folder(self):
        self.put("A.JPG", jpeg(model="../../x/y")); self.assertEqual(self.run_it(), 0)
        self.assertEqual(self.others(), ["______x_y/2026/2026-12-15/A.JPG"])

    def test_no_camera_name_at_all(self):
        self.put("A.PNG", b"\x89PNG"); self.assertEqual(self.run_it(), 0)
        self.assertEqual(self.others(), ["Unknown camera/2023/2023-11-14/A.PNG"])

    def test_unknown_kinds_of_file_are_mentioned(self):
        said = []
        self.put("A.JPG", jpeg()); self.put("A.THM", b"x"); self.put("B.XYZ", b"x")
        with mock.patch.object(notify, "send", lambda *a: said.append(a[1])):
            self.assertEqual(self.run_it(), 0)
        self.assertIn("1 files of an unknown kind NOT copied (.xyz)", said[-1])

    def test_second_run_copies_nothing(self):
        self.put("DSCF0001.JPG", jpeg()); self.run_it()
        with mock.patch.object(offload, "copy_verified") as c:
            self.assertEqual(self.run_it(), 0); c.assert_not_called()

    def test_same_name_different_photo_keeps_both_and_pairs(self):
        self.put("DSCF0001.JPG", jpeg()); self.put("DSCF0001.RAF", raf()); self.run_it()
        self.put("DSCF0001.JPG", jpeg(body=b"another"), 1_700_009_999); self.put("DSCF0001.RAF", raf(body=b"another"), 1_700_009_999)
        self.run_it(); self.run_it()
        self.assertEqual([Path(f).name for f in self.files()], ["DSCF0001.JPG", "DSCF0001.RAF", "DSCF0001_2.JPG", "DSCF0001_2.RAF"])

    def test_bad_copy_is_reported_and_leaves_nothing(self):
        self.put("DSCF0001.JPG", jpeg())
        with mock.patch.object(offload, "sha256", return_value="wrong"):
            self.assertEqual(self.run_it(), 1)
        self.assertEqual(self.files(), []); self.assertEqual(self.states[-1], "ERROR")

    def test_one_bad_file_does_not_stop_the_rest(self):
        self.put("DSCF0001.JPG", jpeg()); self.put("DSCF0002.JPG", jpeg())
        real = offload.copy_verified
        def flaky(s, d):
            if s.name == "DSCF0001.JPG": raise OSError("read error")
            real(s, d)
        with mock.patch.object(offload, "copy_verified", flaky):
            self.assertEqual(self.run_it(), 1)
        self.assertEqual(self.files(), ["2026/2026-12-15/DSCF0002.JPG"]); self.assertEqual(self.states[-1], "ERROR")

    def test_not_a_camera_card(self):
        self.card = self.card / "DCIM" / "100_FUJI"
        self.assertEqual(self.run_it(), 0); self.assertEqual(self.states, ["IDLE"])

    def test_full_drive_and_missing_drive(self):
        self.put("DSCF0001.JPG", jpeg())
        with mock.patch.object(offload, "SPARE", 10**18):
            self.assertEqual(self.run_it(), 1)
        self.assertEqual(offload.main([str(self.card), "--dest", str(self.dest), "--require-mount", str(self.dest)]), 1)
        self.assertEqual(self.files(), []); self.assertEqual(self.states[-1], "ERROR")

    def test_card_is_untouched(self):
        self.put("DSCF0001.JPG", jpeg()); before = [(p, p.stat().st_mtime_ns) for p in self.card.rglob("*")]
        self.run_it(); self.assertEqual(before, [(p, p.stat().st_mtime_ns) for p in self.card.rglob("*")])


class Notify(unittest.TestCase):
    def test_service_failures_are_reported_once(self):
        for env, expected in [({"SERVICE_RESULT": "success", "EXIT_STATUS": "0"}, 0),
                              ({"SERVICE_RESULT": "exit-code", "EXIT_STATUS": "1"}, 0),     # offload.py told you
                              ({"SERVICE_RESULT": "exit-code"}, 1),                         # the mount failed
                              ({"SERVICE_RESULT": "timeout", "EXIT_STATUS": "TERM"}, 1)]:
            with mock.patch.object(notify, "send") as send:
                notify.service_ended(env)
            self.assertEqual(send.call_count, expected, env)

    def test_no_topic_is_not_an_error(self):
        with mock.patch.object(notify, "TOPIC_FILE", Path("/nonexistent")):
            self.assertFalse(notify.send("a", "b"))


class Immich(unittest.TestCase):
    """A fake Immich with one card photo and some phone uploads."""
    def run_clean_up(self, phone, thumbhash="abc", **kw):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a.JPG").write_bytes(b"photo")
            card = {"id": "card", "originalPath": "/mnt/fuji/a.JPG", "isTrashed": False, "thumbhash": thumbhash}
            calls = []

            def api(method, path, body=None):
                if path == "/search/metadata":
                    items = [card] if "libraryId" in body else phone
                    return {"assets": {"items": items, "nextPage": None}}
                calls.append((method, path, body))
            with mock.patch.object(immich, "DEST", Path(d)), mock.patch.object(immich, "api", api):
                immich.clean_up(**kw)
        return calls

    def upload(self, id, data=b"photo", **kw):
        return {"id": id, "checksum": base64.b64encode(hashlib.sha1(data).digest()).decode(), "libraryId": None,
                "isTrashed": False, "isFavorite": False, "exifInfo": {"fileSizeInByte": len(data)}, **kw}

    def test_copies_heart_then_trashes_only_the_same_file(self):
        calls = self.run_clean_up([self.upload("same", isFavorite=True), self.upload("edited", b"phot0"),
                                   self.upload("small", b"x")])
        self.assertEqual([c[:2] for c in calls], [("PUT", "/assets/copy"), ("DELETE", "/assets")])
        self.assertEqual((calls[0][2]["sourceId"], calls[0][2]["targetId"], calls[0][2]["favorite"]), ("same", "card", True))
        self.assertEqual(calls[1][2], {"ids": ["same"], "force": False})

    def test_never_trashes_the_card_photo_or_acts_in_a_dry_run(self):
        self.assertEqual(self.run_clean_up([self.upload("card", libraryId="lib")]), [])
        self.assertEqual(self.run_clean_up([self.upload("same")], dry_run=True), [])

    def test_waits_for_the_card_thumbnail(self):
        self.assertEqual(self.run_clean_up([self.upload("same", isFavorite=True)], thumbhash=None), [])

    def test_editor_down_is_not_an_error(self):
        with mock.patch("urllib.request.urlopen", side_effect=OSError("refused")):
            immich.tell_studio()

    def test_groups_raw_under_its_jpg_once(self):
        def asset(name):
            return {"id": name, "originalPath": "/mnt/fuji/" + name, "isTrashed": False}
        library = [asset(n) for n in ("d/1.RAF", "d/1.JPG", "d/2.JPG", "e/2.RAF", "d/3.JPG", "d/3.RAF")]
        made = []

        def api(method, path, body=None):
            if (method, path) == ("GET", "/stacks"):
                return [{"primaryAssetId": "d/3.JPG", "assets": [{"id": "d/3.JPG"}, {"id": "d/3.RAF"}]}]
            if path == "/search/metadata":
                return {"assets": {"items": library, "nextPage": None}}
            made.append(body["assetIds"])
        with mock.patch.object(immich, "api", api):
            immich.stack_raws(dry_run=True)
            self.assertEqual(made, [])
            immich.stack_raws()
        self.assertEqual(made, [["d/1.JPG", "d/1.RAF"]])

    def test_album_shows_each_shot_once(self):
        def asset(id, second, library="lib"):
            return {"id": id, "libraryId": library, "isTrashed": False, "localDateTime": f"2026-12-06T10:00:{second:02}.000Z"}
        photos = [asset("jpg", 1), asset("raw", 1), asset("other", 2), asset("copy", 2, None), asset("phone", 3, None)]
        stack = {"primaryAssetId": "jpg", "assets": [{"id": "jpg"}, {"id": "raw"}]}
        albums, calls = {}, []

        def api(method, path, body=None):
            calls.append(method)
            if path == "/stacks":
                return [stack]
            if path == "/search/metadata":
                items = [{"id": i} for i in albums[body["albumIds"][0]]] if "albumIds" in body else photos
                return {"assets": {"items": items, "nextPage": None}}
            if path == "/albums" and method == "GET":
                return [{"id": i} for i in albums]
            if path == "/albums":
                albums["new"] = set(body["assetIds"]); return {"id": "new"}
            (albums["new"].update if method == "PUT" else albums["new"].difference_update)(body["ids"])
        with tempfile.TemporaryDirectory() as d, mock.patch.object(immich, "api", api), mock.patch.object(immich, "ALBUM_FILE", Path(d) / "a.json"):
            immich.fill_album(dry_run=True); self.assertEqual(albums, {})
            immich.fill_album(); self.assertEqual(albums["new"], {"jpg", "other", "phone"})
            albums["new"].remove("other"); albums["new"].add("mine")          # by hand: both stay that way
            photos.append(asset("edit", 1)); stack["assets"].append({"id": "edit"}); stack["primaryAssetId"] = "edit"
            immich.fill_album(); self.assertEqual(albums["new"], {"edit", "phone", "mine"})
            photos.pop(); stack["assets"].pop(); stack["primaryAssetId"] = "jpg"; albums["new"].remove("edit")      # the edit is gone
            immich.fill_album(); self.assertEqual(albums["new"], {"jpg", "phone", "mine"})
            calls.clear(); immich.fill_album(); self.assertNotIn("PUT", calls); self.assertNotIn("DELETE", calls)
            albums.clear(); immich.fill_album(); self.assertEqual(albums, {})

    def test_failed_heart_copy_trashes_nothing(self):
        with mock.patch.object(immich, "matches", return_value=[(self.upload("same"), {"id": "card", "thumbhash": "abc"})]), \
             mock.patch.object(immich, "api", side_effect=OSError("down")) as api:
            self.assertRaises(OSError, immich.clean_up)
        self.assertEqual(api.call_count, 1)

    def test_immich_problem_never_fails_the_copy(self):
        with mock.patch.object(immich, "api", side_effect=OSError("down")):
            immich.after_copy()


class Deleted(unittest.TestCase):
    """Photos deleted in Immich, against a small stand-in for it."""
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.dir = Path(t.name); self.n = 0
        self.db, self.skip = {}, ["**/*.part"]
        libraries = {"Fuji X70": (immich.LIBRARY, self.dir, immich.INSIDE)}
        for p in (mock.patch.object(deleted, "STATE", self.dir / "s" / "state.json"), mock.patch.object(deleted, "LIBRARIES", libraries),
                  mock.patch.object(immich, "DEST", self.dir), mock.patch.object(immich, "api", self.api)):
            p.start(); self.addCleanup(p.stop)
        deleted.log.disabled = True
        self.told, self.loved = [], []
        p = mock.patch.object(deleted.urllib.request, "urlopen", lambda r, timeout: (self.told if r.full_url.endswith("deleted") else self.loved).append(json.loads(r.data)["shots"]) or mock.MagicMock())
        p.start(); self.addCleanup(p.stop)
        for name in ("DSCF1.JPG", "DSCF1.RAF", "DSCF2.JPG", "DSCF2.RAF"):
            (self.dir / name).write_bytes(b"x")
        self.scan(); deleted.keep_deleted()

    def api(self, method, path, body=None):
        if path == "/search/metadata":
            found = [] if "model" in body else [dict(a) for a in self.db.values()]
            return {"assets": {"items": found, "nextPage": None}}
        if path.startswith("/libraries/") and method == "PUT":
            self.skip = body.get("exclusionPatterns", self.skip); return {"exclusionPatterns": self.skip}
        if path.endswith("/scan"):
            return self.scan()
        for a in self.db.values():
            if a["id"] in body["ids"]:
                a["isTrashed"] = {"/assets": True, "/trash/restore/assets": False}[path]

    def scan(self):
        for p in self.dir.glob("DSCF*"):
            inside = immich.INSIDE + p.name
            if inside not in self.db and inside not in self.skip:
                self.n += 1
                self.db[inside] = {"id": str(self.n), "originalPath": inside, "isTrashed": False, "isFavorite": False,
                                   "localDateTime": f"2026-12-06T10:00:{self.n // 2:02}.000Z"}

    def trash(self, name, on=True):
        self.db[immich.INSIDE + name]["isTrashed"] = on

    def shown(self):
        return sorted(Path(p).name for p, a in self.db.items() if not a["isTrashed"])

    def test_a_deleted_photo_stays_deleted_and_can_come_back(self):
        self.trash("DSCF1.JPG"); deleted.keep_deleted()
        self.assertEqual(self.shown(), ["DSCF2.JPG", "DSCF2.RAF"])                      # its RAW went along
        self.db = {p: a for p, a in self.db.items() if not a["isTrashed"]}              # the trash is emptied
        deleted.keep_deleted(); self.scan(); deleted.keep_deleted(); self.scan()
        self.assertEqual(self.shown(), ["DSCF2.JPG", "DSCF2.RAF"])
        self.assertIn("**/*.part", self.skip)
        self.assertEqual(self.told[0], []); self.assertEqual(self.told[1:], [["DSCF1"]] * (len(self.told) - 1))
        self.assertEqual({p.name for p in deleted.hidden()}, {"DSCF1.JPG", "DSCF1.RAF"})
        self.assertTrue((self.dir / "DSCF1.RAF").exists())
        with mock.patch("builtins.print"):
            deleted.bring_back("DSCF1")
        self.assertEqual(len(self.shown()), 4)
        self.assertEqual(self.skip, ["**/*.part"])

    def test_other_cameras_too_but_not_in_the_editor(self):
        with tempfile.TemporaryDirectory() as d:
            fuji, other = Path(d, "fuji"), Path(d, "cameras/J10"); other.mkdir(parents=True); fuji.mkdir()
            (other / "DSCF9.JPG").write_bytes(b"x")
            inside = immich.CAMERAS + "J10/DSCF9.JPG"
            photo = {"id": "j", "originalPath": inside, "isTrashed": False, "isFavorite": True, "localDateTime": "2026-12-06T11:00:00.000Z"}
            with mock.patch.object(immich, "DEST", fuji):
                self.db[inside] = photo; deleted.keep_deleted()
                self.assertEqual(self.loved[-1], [])
                photo["isTrashed"] = True; deleted.keep_deleted()
                self.assertEqual(self.told[-1], [])
                del self.db[inside]; deleted.keep_deleted()               # its trash was emptied
                self.assertIn(inside, self.skip); self.assertEqual(self.told[-1], [])
                self.assertEqual(deleted.hidden(), {other / "DSCF9.JPG"})

    def test_hearts(self):
        self.db[immich.INSIDE + "DSCF2.JPG"]["isFavorite"] = True; deleted.keep_deleted()
        self.assertEqual(self.loved, [[], ["DSCF2"]])
        a = lambda heart, second=1: {"isTrashed": False, "isFavorite": heart, "localDateTime": f"2026-12-06T10:00:{second:02}.000Z"}
        with mock.patch.dict(deleted.LIBRARIES, {"Edits": ("e", self.dir, "/mnt/edits/")}):
            card = {"/mnt/fuji/A.JPG": a(True), "/mnt/fuji/A.RAF": a(False), "/mnt/fuji/B.RAF": a(True, 2), "/mnt/fuji/C.JPG": a(False, 3),
                    "/mnt/fuji/D.JPG": a(False, 4), "/mnt/fuji/E.JPG": a(False, 4)}
            self.assertEqual(deleted.hearts(card, {}, []), ["A", "B"])
            self.assertEqual(deleted.hearts(card, {"/mnt/edits/A.jpg": a(False), "/mnt/edits/C.jpg": a(True)}, []), ["B", "C"])
            # a phone copy counts for the one shot of its second, not for one of two
            self.assertEqual(deleted.hearts(card, {}, [a(True, 3), a(True, 4), a(True, 9)]), ["A", "B", "C"])

    def test_restoring_works_as_usual(self):
        self.trash("DSCF1.JPG"); deleted.keep_deleted()
        self.trash("DSCF1.JPG", False); deleted.keep_deleted()
        self.assertEqual(len(self.shown()), 4)
        # only the RAW restored: it is wanted
        self.trash("DSCF1.JPG"); deleted.keep_deleted(); self.trash("DSCF1.RAF", False); deleted.keep_deleted()
        self.assertIn("DSCF1.RAF", self.shown())

    def test_a_raw_deleted_by_itself_leaves_the_jpg(self):
        self.trash("DSCF1.RAF"); deleted.keep_deleted(); deleted.keep_deleted()
        self.assertEqual(self.shown(), ["DSCF1.JPG", "DSCF2.JPG", "DSCF2.RAF"])
        self.assertEqual(self.told[-1], [])

    def test_an_empty_immich_is_not_somebody_deleting(self):
        for i in range(30):
            (self.dir / f"DSCF9{i}.JPG").write_bytes(b"x")
        self.scan(); deleted.keep_deleted(); self.db = {}; deleted.keep_deleted(); self.scan()
        self.assertEqual(len(self.shown()), 34)


class Config(unittest.TestCase):
    def load(self, text):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "c.toml").write_text(text)
            return config.load(Path(d) / "c.toml")

    def test_example_only_copies(self):
        s = config.load(Path(config.__file__).with_name("config.example.toml"))
        self.assertEqual((s["photos.camera"], s["immich.library"], s["immich.trash_phone_copies"], s["immich.album"], s["extras.studio"]), ("X70", "", False, "", ""))

    def test_slashes_and_home(self):
        s = self.load('[photos]\ndest = "~/p"\ncamera = "X"\n[immich]\ninside = "/a"\nurl = "http://h/api/"')
        self.assertEqual((s["photos.dest"], s["immich.inside"], s["immich.url"]), (os.path.expanduser("~/p"), "/a/", "http://h/api"))

    def test_mistakes_are_named(self):
        ok = '[photos]\ndest = "/p"\ncamera = "X"\n'
        for text, word in (("", "photos.dest"), (ok + 'cam = "Y"', "photos.cam"), (ok + "[immich]\nalbum = true", "immich.album"), ("dest = 1", "dest"),
                           (ok + '[immich]\nlibrary = "x"', "library_name"), ('[photos]\ndest = "p"\ncamera = "X"', "full path"), ("[photos", "c.toml")):
            with self.subTest(text), self.assertRaisesRegex(ValueError, word):
                self.load(text)
        with self.assertRaisesRegex(ValueError, "config.example.toml"):
            config.load("/nonexistent/c.toml")


class OnlyCopying(unittest.TestCase):
    """Without the optional parts nothing is sent anywhere."""
    def test_nothing_is_called(self):
        with mock.patch.multiple(immich, LIBRARY="", STUDIO="", GEOTAG="", ALBUM="", TRASH_COPIES=False), \
             mock.patch("urllib.request.urlopen") as web, mock.patch.object(immich.subprocess, "run") as ran:
            immich.after_copy(); immich.tell_studio(); immich.set_time_zones(); immich.clean_up(); immich.fill_album(); deleted.post("deleted", [])
        web.assert_not_called(); ran.assert_not_called()

    def test_other_cameras_not_in_immich(self):
        with mock.patch.object(immich, "CAMERAS", ""):
            self.assertIsNone(immich.on_disk("/data/upload/IMG_1.JPG"))


if __name__ == "__main__":
    unittest.main()
