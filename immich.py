#!/usr/bin/env python3
"""After a copy: have Immich scan the photo folder, trash phone copies of the same photos, and
group each RAW under its JPG.

    immich.py [--dry-run | --scan]

Only a phone upload that is exactly the same file (SHA-1) as a card photo is touched. Its heart
and albums go to the card photo first, once that has a thumbnail, then it goes to Immich's trash, never straight to deletion.
Needs an Immich API key with library.update, asset.read, asset.copy, asset.delete, stack.read and stack.create.
"""
import argparse, base64, hashlib, json, logging, sys, time, urllib.error, urllib.request
from pathlib import Path

URL = "http://localhost:2283/api"
LIBRARY = "2c0b98f5-5b82-4426-bfa0-32d770366f0a"              # "Fuji X70"
KEY_FILE = Path.home() / ".config/sd-offload/immich-key"
DEST, INSIDE = Path("/mnt/photos/fuji"), "/mnt/fuji/"         # the same folder, here and inside Immich
CAMERA = "X70"
STUDIO = "http://100.107.153.41:8095/api/"                   # Fuji Studio, the photo editor
log = logging.getLogger("offload")


def api(method, path, body=None):
    req = urllib.request.Request(URL + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"x-api-key": KEY_FILE.read_text().strip(), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read()
    except urllib.error.HTTPError as e:
        raise OSError(f"Immich refused {method} {path}: {e.code} {e.read().decode(errors='replace')[:200]}") from e
    return json.loads(data) if data else None


def search(**filters):
    page = 1
    while page:
        found = api("POST", "/search/metadata", {**filters, "size": 1000, "page": int(page)})["assets"]
        yield from found["items"]
        page = found["nextPage"]


def card_assets(trashed=False):
    """Photos Immich knows in the card folder: {file on disk: asset}. `trashed`: also those in its trash."""
    return {DEST / a["originalPath"].removeprefix(INSIDE): a for a in search(libraryId=LIBRARY, withDeleted=trashed)
            if a["originalPath"].startswith(INSIDE) and (trashed or not a["isTrashed"])}


def wait_for_scan(limit=300):
    """Wait until every JPG in the folder has a thumbnail in Immich. Whatever it misses is handled next time."""
    import deleted
    wanted = {p for p in DEST.rglob("*") if p.suffix.lower() in (".jpg", ".jpeg") and not p.name.startswith(".")} - deleted.hidden()
    end = time.monotonic() + limit
    # (a photo deleted in Immich is done too)
    while wanted - {p for p, a in card_assets(trashed=True).items() if a["thumbhash"] or a["isTrashed"]} and time.monotonic() < end:
        time.sleep(10)


def matches():
    """(phone asset, card asset) pairs that are the same file."""
    phone = [a for a in search(model=CAMERA, withExif=True) if not a.get("libraryId") and not a["isTrashed"]]
    sizes = {a["exifInfo"]["fileSizeInByte"] for a in phone}
    card = {}
    for path, asset in card_assets().items():
        if path.is_file() and path.stat().st_size in sizes:   # only read files that could match
            card[base64.b64encode(hashlib.sha1(path.read_bytes()).digest()).decode()] = asset
    return [(a, card[a["checksum"]]) for a in phone if a["checksum"] in card]


def clean_up(dry_run=False):
    pairs = matches()
    hearts = sum(p["isFavorite"] for p, _ in pairs)
    log.info("%d phone copies are the same file as a card photo, %d with a heart", len(pairs), hearts)
    ready = [(p, c) for p, c in pairs if c["thumbhash"]]      # else the photo would look blank in the app
    if len(ready) < len(pairs):
        log.info("%d of them wait until the card photo has a thumbnail", len(pairs) - len(ready))
    pairs = ready
    if dry_run or not pairs:
        return
    for phone, card in pairs:
        # favorite only when set: copying "no heart" would remove one from the card photo
        api("PUT", "/assets/copy", {"sourceId": phone["id"], "targetId": card["id"], "favorite": phone["isFavorite"],
                                    "albums": True, "sharedLinks": True, "stack": False, "sidecar": False})
    api("DELETE", "/assets", {"ids": [p["id"] for p, _ in pairs], "force": False})
    log.info("%d phone copies moved to Immich's trash", len(pairs))


def stack_raws(dry_run=False):
    """Group each RAW under the JPG of the same shot, so the timeline shows one photo."""
    stacked = {i for s in api("GET", "/stacks") for i in [s["primaryAssetId"], *(a["id"] for a in s["assets"])]}
    shots = {}
    for path, asset in card_assets().items():
        kind = {".raf": "raw", ".jpg": "jpg", ".jpeg": "jpg"}.get(path.suffix.lower())
        if kind and asset["id"] not in stacked:               # leave existing stacks as they are
            shots.setdefault(path.with_suffix(""), {})[kind] = asset["id"]
    pairs = [s for s in shots.values() if len(s) == 2]
    log.info("%d RAWs to group under their JPG", len(pairs))
    for s in [] if dry_run else pairs:
        api("POST", "/stacks", {"assetIds": [s["jpg"], s["raw"]]})        # the first one is the one shown


def tell_studio(what="refresh", did="Fuji Studio is importing"):
    """Have the editor import the new photos, or merge the new brackets. Optional, like everything after the copy."""
    try:
        with urllib.request.urlopen(urllib.request.Request(STUDIO + what, method="POST"), timeout=15):
            log.info(did)
    except (OSError, ValueError) as e:
        log.warning("Fuji Studio not told about new photos: %s", e)


def after_copy():
    """Optional: a problem here never fails the copy."""
    import deleted                                        # (it uses this module)
    try:
        deleted.keep_deleted()                            # before the scan, which would add them again
        api("POST", f"/libraries/{LIBRARY}/scan")
        log.info("Immich scan started")
        wait_for_scan()
        clean_up()
        stack_raws()
    except Exception as e:
        log.warning("Immich step stopped: %s (the photos are safe; Immich also scans at midnight)", e)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="only count, change nothing")
    ap.add_argument("--scan", action="store_true", help="have Immich scan first, and never fail")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        if args.scan:
            tell_studio()
            after_copy()
            # last: a merged photo goes on top of its shots, so Immich must show them first
            tell_studio("brackets", "Fuji Studio is merging new brackets")
        else:
            clean_up(args.dry_run)
            stack_raws(args.dry_run)
    except OSError as e:
        sys.exit(str(e))
