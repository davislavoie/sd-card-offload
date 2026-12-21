#!/usr/bin/env python3
"""Copy photos from a camera card to the photo drive, checked and sorted by date.

    offload.py SOURCE [--dest /mnt/photos/fuji]

SOURCE is a mounted card (or any folder with DCIM inside). The card is only ever read.
Files land in DEST/YYYY/YYYY-MM-DD/. Each copy is read back from disk and compared by
SHA-256 before it gets its real name, so a half-finished file is never left behind.
"""
import argparse, fcntl, hashlib, logging, os, shutil, struct, sys, tempfile, urllib.request
from collections import defaultdict
from datetime import datetime
from pathlib import Path

EXTENSIONS = {".jpg", ".jpeg", ".raf", ".mov", ".mp4", ".avi"}
CHUNK = 4 * 1024 * 1024
SPARE = 5 * 1024**3                      # always leave this much free on the photo drive
LED = os.environ.get("OFFLOAD_LED", "/dev/offload-led")
DEST = Path("/mnt/photos/fuji")
SCAN_URL = "http://localhost:2283/api/libraries/2c0b98f5-5b82-4426-bfa0-32d770366f0a/scan"   # the "Fuji X70" library
KEY_FILE = Path.home() / ".config/sd-offload/immich-key"      # an Immich API key with library.update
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


# ---------- Immich ----------
def immich_scan():
    """Ask Immich to look for new files now. Optional: a problem here never fails the copy."""
    try:
        key = KEY_FILE.read_text().strip()
        req = urllib.request.Request(SCAN_URL, method="POST", headers={"x-api-key": key})
        with urllib.request.urlopen(req, timeout=15):
            log.info("Immich scan started")
    except (OSError, ValueError) as e:
        log.warning("Immich scan not started (it also scans at midnight): %s", e)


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
            found = _jpeg_date(f.read(256 * 1024))
        if found:
            return datetime.strptime(found.strip(), "%Y:%m:%d %H:%M:%S")
    except (struct.error, ValueError):
        pass                                              # damaged or missing EXIF
    return datetime.fromtimestamp(path.stat().st_mtime)


# ---------- copying ----------
def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(CHUNK):
            h.update(block)
    return h.hexdigest()


def same(src, dst):
    a, b = src.stat(), dst.stat()
    if a.st_size != b.st_size:
        return False
    # Copies keep the card's timestamp (FAT rounds to 2 s), so a match means we copied it before
    return abs(a.st_mtime - b.st_mtime) <= 2 or sha256(src) == sha256(dst)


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
    """Where one shot goes. If that name is taken by a different photo, add _2, _3, ..."""
    raw_first = sorted(files, key=lambda p: p.suffix.lower() not in (".jpg", ".jpeg"))
    day = date_taken(raw_first[0])
    folder = dest / f"{day:%Y}" / f"{day:%Y-%m-%d}"
    n = 1
    while True:
        targets = [(p, folder / f"{p.stem}{'' if n == 1 else f'_{n}'}{p.suffix}") for p in files]
        if all(not t.exists() or same(p, t) for p, t in targets):
            return [(p, t) for p, t in targets if not t.exists()], [p for p, t in targets if t.exists()]
        n += 1


def offload(source, dest):
    root, shots = find_shots(source)
    if root is None:
        log.info("No DCIM folder: not a camera card, leaving it alone")
        led("IDLE")
        return 0
    led("COPYING")
    copied = skipped = size = 0
    errors = []
    for files in shots.values():
        try:
            todo, have = plan(files, dest)
            skipped += len(have)
            for src, dst in todo:
                n = src.stat().st_size
                if shutil.disk_usage(dest).free - n < SPARE:
                    raise SystemExit("The photo drive is full")
                copy_verified(src, dst)
                copied, size = copied + 1, size + n
                log.info("copied %s -> %s", src.name, dst.relative_to(dest))
        except OSError as e:
            errors.append(str(e))
            log.error("%s", e)
            if not root.exists():
                raise SystemExit("The card was removed before the copy finished") from e
    log.info("%d copied (%.1f GB), %d already there, %d failed", copied, size / 1e9, skipped, len(errors))
    led("ERROR" if errors else "DONE")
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
            result = offload(args.source, args.dest)
        if args.dest == DEST:                             # Immich only knows about the real folder
            immich_scan()
        return result
    except SystemExit as e:
        log.error("%s", e)
        led("ERROR")
        return 1
    except Exception:
        log.exception("offload failed")
        led("ERROR")
        return 1


if __name__ == "__main__":
    sys.exit(main())
