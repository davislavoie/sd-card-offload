#!/usr/bin/env python3
"""Copy photos from a camera card to the photo drive, checked and sorted by date.

    offload.py SOURCE [--dest /mnt/photos/fuji]

SOURCE is a mounted card (or any folder with DCIM inside). The card is only ever read.
Files land in DEST/YYYY/YYYY-MM-DD/. Each copy is read back from disk and compared by
SHA-256 before it gets its real name, so a half-finished file is never left behind.
"""
import argparse, fcntl, hashlib, json, logging, os, shutil, struct, sys, tempfile, urllib.request
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import notify

EXTENSIONS = {".jpg", ".jpeg", ".raf", ".mov", ".mp4", ".avi"}
CHUNK = 4 * 1024 * 1024
SPARE = 5 * 1024**3                      # always leave this much free on the photo drive
LED = os.environ.get("OFFLOAD_LED", "/dev/offload-led")
DEST = Path("/mnt/photos/fuji")
STUDIO = "http://100.107.153.41:8095/api/"                   # Fuji Studio, the photo editor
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


# ---------- date taken ----------
def _exif_date(tiff):
    """DateTimeOriginal (or DateTime) from a TIFF/EXIF block."""
    order = {b"II": "<", b"MM": ">"}.get(tiff[:2])
    if not order:
        return None

    def entries(offset):
        count, = struct.unpack_from(order + "H", tiff, offset)
        for i in range(count):
            tag, _kind, n, value = struct.unpack_from(order + "HHII", tiff, offset + 2 + 12 * i)
            yield tag, n, value

    def text(n, offset):
        return tiff[offset:offset + n].split(b"\0")[0].decode("ascii", "ignore")

    first, = struct.unpack_from(order + "I", tiff, 4)
    fallback = exif = None
    for tag, n, value in entries(first):
        if tag == 0x0132:
            fallback = text(n, value)
        elif tag == 0x8769:
            exif = value
    if exif:
        for tag, n, value in entries(exif):
            if tag == 0x9003:
                return text(n, value) or fallback
    return fallback


def _jpeg_date(data):
    pos = 2
    while data[:2] == b"\xff\xd8" and pos + 4 <= len(data) and data[pos] == 0xFF:
        marker, size = data[pos + 1], int.from_bytes(data[pos + 2:pos + 4], "big")
        if marker == 0xE1 and data[pos + 4:pos + 10] == b"Exif\0\0":
            return _exif_date(data[pos + 10:pos + 2 + size])
        if marker == 0xDA:
            break
        pos += 2 + size
    return None


def date_taken(path):
    """The EXIF date, else the file's own date."""
    try:
        with open(path, "rb") as f:
            head = f.read(16)
            start = 0
            if head.startswith(b"FUJIFILMCCD-RAW"):       # RAF: a JPEG preview with EXIF sits inside
                f.seek(84)
                start = int.from_bytes(f.read(4), "big")
            f.seek(start)
            found = _jpeg_date(f.read(HEAD))
        if found:
            return datetime.strptime(found.strip(), "%Y:%m:%d %H:%M:%S")
    except (struct.error, ValueError):
        pass                                              # damaged or missing EXIF
    return datetime.fromtimestamp(path.stat().st_mtime)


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
    """Group files by shot, so DSCF0001.JPG and DSCF0001.RAF stay together."""
    root = next((p for p in source.iterdir() if p.is_dir() and p.name.upper() == "DCIM"), None)
    shots = defaultdict(list)
    if root:
        for p in sorted(root.rglob("*")):
            if p.suffix.lower() in EXTENSIONS and not p.name.startswith(".") and p.is_file():
                shots[(p.parent, p.stem)].append(p)
    return root, shots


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
    root, shots = find_shots(source)
    if root is None:
        log.info("No DCIM folder: not a camera card, leaving it alone")
        led("IDLE")
        return 0
    led("COPYING")
    notify.send("SD card copying", f"{sum(map(len, shots.values()))} files on the card. Transfer in progress.")
    copied = skipped = size = 0
    errors, stars = [], {}
    for files in shots.values():
        try:
            todo, have, place = plan(files, dest)
            skipped += len(have)
            for src, dst in todo:
                n = src.stat().st_size
                if shutil.disk_usage(dest).free - n < SPARE:
                    raise SystemExit("The photo drive is full")
                copy_verified(src, dst)
                copied, size = copied + 1, size + n
                log.info("copied %s -> %s", src.name, dst.relative_to(dest))
            rated = [r[1] for r in map(find_rating, files) if r]
            if rated:
                stars[str(place.relative_to(dest))] = max(rated)
        except OSError as e:
            errors.append(str(e))
            log.error("%s", e)
            if not root.exists():
                raise SystemExit("The card was removed before the copy finished") from e
    log.info("%d copied (%.1f GB), %d already there, %d failed", copied, size / 1e9, skipped, len(errors))
    if stars:
        send_ratings(stars)
    led("ERROR" if errors else "DONE")
    counts = f"{copied} copied, {skipped} already there"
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
