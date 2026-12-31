#!/usr/bin/env python3
"""Copy photos from a camera card to the photo drive, checked and sorted by date.

    offload.py SOURCE [--dest FOLDER]

SOURCE is a mounted card (or any folder with DCIM inside). The card is only ever read.
Files from your main camera land in DEST/YYYY/YYYY-MM-DD/, any other camera's in DEST/../cameras/MODEL/YYYY/YYYY-MM-DD/,
so shots with the same name can't be mixed up. The settings are in config.toml (see config.example.toml). Each copy is read back from disk and compared by
SHA-256 before it gets its real name, so a half-finished file is never left behind.
"""
import argparse, fcntl, hashlib, json, logging, os, shutil, struct, sys, tempfile, urllib.request
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

import notify
from config import SETTINGS

RAWS = {".raf", ".dng", ".nef", ".nrw", ".cr2", ".cr3", ".arw", ".orf", ".rw2", ".pef", ".srw"}
EXTENSIONS = {".jpg", ".jpeg", ".mpo", ".heic", ".heif", ".hif", ".png", ".tif", ".tiff",
              ".mov", ".mp4", ".m4v", ".avi", ".mpg", ".3gp", ".mts", ".m2ts"} | RAWS
CLUTTER = {".thm", ".ctg", ".dat", ".ind", ".log", ".db", ".lrv", ".xmp"}      # what cameras and computers leave beside photos
CAMERA = SETTINGS["photos.camera"]       # its photos go in DEST
CHUNK = 4 * 1024 * 1024
SPARE = 5 * 1024**3                      # always leave this much free on the photo drive
LED = os.environ.get("OFFLOAD_LED", "/dev/offload-led")
DEST = Path(SETTINGS["photos.dest"])
STUDIO = SETTINGS["extras.studio"]       # Fuji Studio, the photo editor; "" without it
HEAD = 256 * 1024                        # a photo's EXIF is within this much of its start
log = logging.getLogger("offload")


# ---------- status light ----------
def led(state):
    """COPYING, DONE, ERROR or IDLE. The light is optional: never let it stop a copy."""
    log.info("status: %s", state)
    try:
        fd = os.open(LED, os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
    except OSError:
        return
    try:
        os.write(fd, (state + "\n").encode())
    except OSError as e:
        log.warning("status light: %s", e)
    finally:
        os.close(fd)


# ---------- date taken and camera ----------
def _exif(tiff):
    """(DateTimeOriginal or DateTime, camera model) from a TIFF/EXIF block; None for what is missing."""
    order = {b"II": "<", b"MM": ">"}.get(tiff[:2])
    if not order:
        return None, None

    def entries(offset):
        count, = struct.unpack_from(order + "H", tiff, offset)
        for i in range(count):
            tag, _kind, n, value = struct.unpack_from(order + "HHII", tiff, offset + 2 + 12 * i)
            yield tag, n, value

    def text(n, offset):
        raw = struct.pack(order + "I", offset) if n <= 4 else tiff[offset:offset + n]      # up to 4 bytes sit in the entry itself
        return raw.split(b"\0")[0].decode("ascii", "ignore")

    first, = struct.unpack_from(order + "I", tiff, 4)
    fallback = exif = model = None
    for tag, n, value in entries(first):
        if tag == 0x0132:
            fallback = text(n, value)
        elif tag == 0x0110:
            model = text(n, value).strip() or None
        elif tag == 0x8769:
            exif = value
    try:
        for tag, n, value in entries(exif) if exif else ():
            if tag == 0x9003:
                return text(n, value) or fallback, model
    except struct.error:
        pass                                              # damaged further on: keep what was found
    return fallback, model


def _jpeg_exif(data):
    pos = 2
    while data[:2] == b"\xff\xd8" and pos + 4 <= len(data) and data[pos] == 0xFF:
        marker, size = data[pos + 1], int.from_bytes(data[pos + 2:pos + 4], "big")
        if marker == 0xE1 and data[pos + 4:pos + 10] == b"Exif\0\0":
            return _exif(data[pos + 10:pos + 2 + size])
        if marker == 0xDA:
            break
        pos += 2 + size
    return None, None


def read_exif(path):
    """(date text, camera model) of a JPG, RAF or TIFF-like RAW; None for what isn't there."""
    try:
        with open(path, "rb") as f:
            head = f.read(16)
            start = 0
            if head.startswith(b"FUJIFILMCCD-RAW"):       # RAF: a JPEG preview with EXIF sits inside
                f.seek(84)
                start = int.from_bytes(f.read(4), "big")
            f.seek(start)
            data = f.read(HEAD)
        return _jpeg_exif(data) if data[:2] == b"\xff\xd8" else _exif(data)
    except struct.error:
        return None, None                                 # damaged


def date_taken(path):
    """The EXIF date, else the file's own date."""
    try:
        return datetime.strptime((read_exif(path)[0] or "").strip(), "%Y:%m:%d %H:%M:%S")
    except ValueError:
        pass                                              # missing, or a clock that was never set
    return datetime.fromtimestamp(path.stat().st_mtime)


def folder_for(model, dest):
    if model == CAMERA:
        return dest
    name = "".join(c if c.isalnum() or c in " -_()" else "_" for c in model or "").strip()
    return dest.parent / "cameras" / (name or "Unknown camera")


# ---------- stars given on the camera ----------
def find_rating(path):
    """Where a photo's stars are (Fujifilm maker note, tag 0x1431) and how many: (position in the file, 0-5), or None."""
    try:
        with open(path, "rb") as f:
            start = 0
            if f.read(16).startswith(b"FUJIFILMCCD-RAW"):
                f.seek(84)
                start = int.from_bytes(f.read(4), "big")
            f.seek(start)
            data = f.read(HEAD)
        note = data.find(b"FUJIFILM\x0c\0\0\0")             # it counts from its own start, little-endian
        if note < 0:
            return None
        count, = struct.unpack_from("<H", data, note + 12)
        for at in range(note + 14, note + 14 + 12 * count, 12):
            if struct.unpack_from("<H", data, at)[0] == 0x1431:
                stars, = struct.unpack_from("<H", data, at + 8)
                return (start + at + 8, stars) if stars <= 5 else None
    except (struct.error, OSError):
        pass                                              # damaged or unreadable: no stars
    return None


def only_stars_differ(src, dst):
    """Whether two files of one size are the same photo, rated on the camera after it was copied."""
    a, b = find_rating(src), find_rating(dst)
    if not a or not b or a[0] != b[0] or a[1] == b[1]:
        return False
    return sha256(src, skip=a[0]) == sha256(dst, skip=a[0])


def send_ratings(shots):
    """Tell the editor the stars of every shot on the card; it knows which are new. Optional: never fails the copy."""
    try:
        body = json.dumps(shots).encode()
        with urllib.request.urlopen(urllib.request.Request(STUDIO + "ratings", body, method="POST"), timeout=15):
            log.info("stars on the card: %d of %d shots", sum(n > 0 for n in shots.values()), len(shots))
    except (OSError, ValueError) as e:
        log.warning("Fuji Studio not told about the stars: %s", e)


# ---------- copying ----------
def sha256(path, skip=None):
    """`skip`: leave out the 2 bytes there."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        if skip is not None:
            h.update(f.read(skip))
            f.seek(skip + 2)
        while block := f.read(CHUNK):
            h.update(block)
    return h.hexdigest()


def same(src, dst):
    a, b = src.stat(), dst.stat()
    if a.st_size != b.st_size:
        return False
    # Copies keep the card's timestamp (FAT rounds to 2 s), so a match means we copied it before
    return abs(a.st_mtime - b.st_mtime) <= 2 or sha256(src) == sha256(dst) or only_stars_differ(src, dst)


def copy_verified(src, dst):
    """Copy, flush to disk, read back and compare, then rename into place."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=dst.parent, prefix=f".{dst.name}.", suffix=".part")
    tmp = Path(name)
    try:
        h = hashlib.sha256()
        with open(src, "rb") as fin, os.fdopen(fd, "wb") as out:
            while block := fin.read(CHUNK):
                h.update(block)
                out.write(block)
            out.flush()
            os.fsync(out.fileno())
            os.posix_fadvise(out.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)   # so the check reads the disk
        if sha256(tmp) != h.hexdigest():
            raise OSError(f"{src.name}: the copy doesn't match the card")
        st = src.stat()
        os.utime(tmp, (st.st_atime, st.st_mtime))
        os.chmod(tmp, 0o644)
        os.link(tmp, dst)                                 # unlike rename, fails rather than overwrite
        d = os.open(dst.parent, os.O_RDONLY)
        try:
            os.fsync(d)
        finally:
            os.close(d)
    finally:
        tmp.unlink(missing_ok=True)


def find_shots(source):
    """Group files by shot, so DSCF0001.JPG and DSCF0001.RAF stay together. Also counts files of a kind we don't know."""
    root = next((p for p in source.iterdir() if p.is_dir() and p.name.upper() == "DCIM"), None)
    shots, strange = defaultdict(list), Counter()
    if root:
        for p in sorted(root.rglob("*")):
            if p.name.startswith(".") or not p.is_file():
                continue
            if p.suffix.lower() in EXTENSIONS:
                shots[(p.parent, p.stem)].append(p)
            elif p.suffix.lower() not in CLUTTER:
                strange[p.suffix.lower() or p.name] += 1
    return root, shots, strange


def models(shots):
    """The camera of each shot. Videos and damaged photos often don't say: those go with most of the card."""
    found = {}
    for key, files in shots.items():
        for p in files:
            try:
                model = read_exif(p)[1]
            except OSError:
                continue                                  # unreadable: the copy will report it
            if model:
                found[key] = model
                break
    usual = Counter(found.values()).most_common(1)
    return {key: found.get(key, usual[0][0] if usual else None) for key in shots}


def plan(files, dest):
    """Where one shot goes. If that name is taken by a different photo, add _2, _3, ...
    What to copy, what is there already, and the shot's place without its extension."""
    raw_first = sorted(files, key=lambda p: p.suffix.lower() not in (".jpg", ".jpeg"))
    day = date_taken(raw_first[0])
    folder = dest / f"{day:%Y}" / f"{day:%Y-%m-%d}"
    n = 1
    while True:
        targets = [(p, folder / f"{p.stem}{'' if n == 1 else f'_{n}'}{p.suffix}") for p in files]
        if all(not t.exists() or same(p, t) for p, t in targets):
            return [(p, t) for p, t in targets if not t.exists()], [p for p, t in targets if t.exists()], targets[0][1].with_suffix("")
        n += 1


def offload(source, dest):
    root, shots, strange = find_shots(source)
    if root is None:
        log.info("No DCIM folder: not a camera card, leaving it alone")
        led("IDLE")
        return 0
    led("COPYING")
    notify.send("SD card copying", f"{sum(map(len, shots.values()))} files on the card. Transfer in progress.")
    copied = skipped = size = 0
    errors, stars = [], {}
    camera = models(shots)
    for key, files in shots.items():
        try:
            home = folder_for(camera[key], dest)
            todo, have, place = plan(files, home)
            skipped += len(have)
            for src, dst in todo:
                n = src.stat().st_size
                if shutil.disk_usage(dest).free - n < SPARE:
                    raise SystemExit("The photo drive is full")
                copy_verified(src, dst)
                copied, size = copied + 1, size + n
                log.info("copied %s -> %s", src.name, dst.relative_to(home))
            rated = [r[1] for r in map(find_rating, files) if r]
            if rated and home == dest:                    # (the editor only has the main camera's shots)
                stars[str(place.relative_to(dest))] = max(rated)
        except OSError as e:
            errors.append(str(e))
            log.error("%s", e)
            if not root.exists():
                raise SystemExit("The card was removed before the copy finished") from e
    log.info("cameras on the card: %s", dict(Counter(map(str, camera.values()))))
    log.info("%d copied (%.1f GB), %d already there, %d failed", copied, size / 1e9, skipped, len(errors))
    if stars and STUDIO:
        send_ratings(stars)
    led("ERROR" if errors else "DONE")
    counts = f"{copied} copied, {skipped} already there"
    if strange:
        log.warning("not copied, unknown kinds of file: %s", dict(strange))
        counts += f", {sum(strange.values())} files of an unknown kind NOT copied ({', '.join(sorted(strange)[:4])})"
    if errors:
        notify.send("SD card failed", f"{len(errors)} photos failed, {counts}. Take the card out and put it back in.", True)
    else:
        notify.send("SD card done", f"{counts}. Safe to take the card out.")
    return 1 if errors else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("source", type=Path)
    ap.add_argument("--dest", type=Path, default=DEST)
    ap.add_argument("--require-mount", type=Path, help="refuse to run unless this is a mounted drive")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        if args.require_mount and not os.path.ismount(args.require_mount):
            raise SystemExit(f"{args.require_mount} is not mounted")
        if not args.dest.is_dir():
            raise SystemExit(f"{args.dest} doesn't exist")
        with open(args.dest / ".offload.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)              # two cards at once take turns
            return offload(args.source, args.dest)
    except SystemExit as e:
        log.error("%s", e)
        led("ERROR")
        notify.send("SD card failed", str(e), True)
        return 1
    except Exception:
        log.exception("offload failed")
        led("ERROR")
        notify.send("SD card failed", "Something unexpected went wrong. Details are in the log.", True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
