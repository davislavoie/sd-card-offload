import os, struct, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))
import offload


def jpeg(date="2026:12:15 17:30:00", body=b"pixels"):
    text = date.encode() + b"\0"
    ifd0 = struct.pack("<HHHIII", 1, 0x8769, 4, 1, 26, 0)            # points at the EXIF block
    exif = struct.pack("<HHHIII", 1, 0x9003, 2, len(text), 44, 0)
    tiff = b"II*\0" + struct.pack("<I", 8) + ifd0 + exif + text
    app1 = b"Exif\0\0" + tiff
    return b"\xff\xd8\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + b"\xff\xda\0\2" + body


def raf(**kw):
    return b"FUJIFILMCCD-RAW ".ljust(84, b"\0") + struct.pack(">II", 160, 0).ljust(76, b"\0") + jpeg(**kw) + b"raw" * 1000


class Offload(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.card, self.dest = Path(t.name, "card"), Path(t.name, "fuji")
        self.dcim = self.card / "DCIM" / "100_FUJI"
        self.dcim.mkdir(parents=True); self.dest.mkdir()
        self.states = []
        p = mock.patch.object(offload, "led", self.states.append); p.start(); self.addCleanup(p.stop)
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

    def test_raf_alone_uses_its_own_exif(self):
        self.put("DSCF0002.RAF", raf(date="2025:01:02 03:04:05")); self.run_it()
        self.assertEqual(self.files(), ["2025/2025-01-02/DSCF0002.RAF"])

    def test_no_exif_falls_back_to_file_date(self):
        self.put("DSCF0003.MOV", b"movie"); self.put("DSCF0004.JPG", b"\xff\xd8broken"); self.assertEqual(self.run_it(), 0)
        self.assertEqual({f.split("/")[1] for f in self.files()}, {"2023-11-14"})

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


class ImmichScan(unittest.TestCase):
    def scan(self, urlopen):
        with tempfile.TemporaryDirectory() as d:
            key = Path(d) / "key"
            key.write_text("secret\n")
            with mock.patch.object(offload, "KEY_FILE", key), mock.patch("urllib.request.urlopen", urlopen):
                offload.immich_scan()

    def test_sends_the_key(self):
        urlopen = mock.MagicMock()
        self.scan(urlopen)
        req = urlopen.call_args[0][0]
        self.assertEqual((req.get_method(), req.get_header("X-api-key")), ("POST", "secret"))

    def test_immich_down_is_not_an_error(self):
        self.scan(mock.Mock(side_effect=OSError("refused")))

    def test_no_key_is_not_an_error(self):
        with mock.patch.object(offload, "KEY_FILE", Path("/nonexistent")):
            offload.immich_scan()


if __name__ == "__main__":
    unittest.main()
