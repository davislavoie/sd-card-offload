#!/usr/bin/env python3
"""After a copy: have Immich scan the photo folder, trash phone copies of the same photos, and
group each RAW under its JPG. Does nothing unless [immich] is filled in in config.toml.

    immich.py [--dry-run | --scan]

Phone copies are only touched with trash_phone_copies = true. Only a phone upload that is exactly the same file (SHA-1) as a card photo is touched. Its heart
and albums go to the card photo first, once that has a thumbnail, then it goes to Immich's trash, never straight to deletion.
Needs an Immich API key with library.update, asset.read, asset.copy, asset.delete, stack.read and stack.create,
and for the album album.read, album.create, albumAsset.create and albumAsset.delete.
"""
import argparse, base64, hashlib, json, logging, subprocess, sys, time, urllib.error, urllib.request
from pathlib import Path

from config import SETTINGS
from offload import RAWS

URL = SETTINGS["immich.url"]
LIBRARY = SETTINGS["immich.library"]                          # "" without Immich
KEY_FILE = Path.home() / ".config/sd-offload/immich-key"
DEST, INSIDE = Path(SETTINGS["photos.dest"]), SETTINGS["immich.inside"]         # the same folder, here and inside Immich
CAMERAS = SETTINGS["immich.cameras_inside"]                   # other cameras, in the same library; "" if Immich doesn't show them
CAMERA = SETTINGS["photos.camera"]
TRASH_COPIES = SETTINGS["immich.trash_phone_copies"]
STUDIO = SETTINGS["extras.studio"]                            # Fuji Studio, the photo editor; "" without it
ALBUM, ALBUM_FILE = SETTINGS["immich.album"], Path.home() / ".config/sd-offload/album.json"      # its id, and the photos put in it
GEOTAG = SETTINGS["extras.geotag"]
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


def on_disk(original):
    """The file on this machine for a path inside Immich, or None if it isn't in a card folder."""
    for inside, folder in ((INSIDE, DEST), (CAMERAS, DEST.parent / "cameras")):
        if inside and original.startswith(inside):
            return folder / original.removeprefix(inside)


def card_assets(trashed=False):
    """Photos Immich knows in the card folders: {file on disk: asset}. `trashed`: also those in its trash."""
    return {p: a for a in search(libraryId=LIBRARY, withDeleted=trashed) if (p := on_disk(a["originalPath"])) and (trashed or not a["isTrashed"])}


def wait_for_scan(limit=300):
    """Wait until every JPG in the folder has a thumbnail in Immich. Whatever it misses is handled next time."""
    import deleted
    wanted = {p for d in (DEST, *([DEST.parent / "cameras"] if CAMERAS else [])) for p in d.rglob("*") if p.suffix.lower() in (".jpg", ".jpeg") and not p.name.startswith(".")} - deleted.hidden()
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
    if not TRASH_COPIES:
        return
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
        kind = "raw" if path.suffix.lower() in RAWS else "jpg" if path.suffix.lower() in (".jpg", ".jpeg") else None
        if kind and asset["id"] not in stacked:               # leave existing stacks as they are
            shots.setdefault(path.with_suffix(""), {})[kind] = asset["id"]
    pairs = [s for s in shots.values() if len(s) == 2]
    log.info("%d RAWs to group under their JPG", len(pairs))
    for s in [] if dry_run else pairs:
        api("POST", "/stacks", {"assetIds": [s["jpg"], s["raw"]]})        # the first one is the one shown


def album_photos():
    """(photos to show, photos not to show): one per shot. Immich closes up stacks in the timeline but not in albums or
    search, so the album gets only the top of each stack, and no phone copy of a shot that is there from the card."""
    stacks = api("GET", "/stacks")
    under = {a["id"] for s in stacks for a in s["assets"] if a["id"] != s["primaryAssetId"]}
    photos = [a for a in search(model=CAMERA) if not a["isTrashed"]]
    seconds = {a["localDateTime"][:19] for a in photos if a.get("libraryId")}
    twice = {a["id"] for a in photos if not a.get("libraryId") and a["localDateTime"][:19] in seconds}
    return {a["id"] for a in photos} - under - twice, under | twice


def fill_album(dry_run=False):
    """Keep the album of the main camera's photos up to date. Photos somebody takes out or adds, a new name, and deleting the album are respected."""
    if not ALBUM:
        return
    show, hide = album_photos()
    state = json.loads(ALBUM_FILE.read_text()) if ALBUM_FILE.exists() else None
    if state and state["id"] not in {a["id"] for a in api("GET", "/albums")}:
        return log.info("the album was deleted in Immich: left that way (remove %s to have it made again)", ALBUM_FILE)
    inside = {a["id"] for a in search(albumIds=[state["id"]])} if state else set()
    ours = set(state["photos"]) if state else set()
    new, old = sorted(show - inside - ours), sorted(inside & hide & ours)
    if new or old or dry_run:
        log.info("album: %d photos to add, %d to take out", len(new), len(old))
    if dry_run:
        return

    def save():
        ALBUM_FILE.parent.mkdir(parents=True, exist_ok=True)
        part = ALBUM_FILE.with_suffix(".part")
        part.write_text(json.dumps({"id": state["id"], "photos": sorted(ours)}))
        part.replace(ALBUM_FILE)
    if not state:
        if new:
            state, ours = api("POST", "/albums", {"albumName": ALBUM, "assetIds": new}), set(new)
            save()
        return
    if new:
        api("PUT", f"/albums/{state['id']}/assets", {"ids": new})
        ours |= set(new); save()
    if old:
        api("DELETE", f"/albums/{state['id']}/assets", {"ids": old})
    if ours & hide:                                     # (so that one that comes back on top goes in again)
        ours -= hide; save()


def tell_studio(what="refresh", did="Fuji Studio is importing"):
    """Have the editor import the new photos, or merge the new brackets. Optional, like everything after the copy."""
    if not STUDIO:
        return
    try:
        with urllib.request.urlopen(urllib.request.Request(STUDIO + what, method="POST"), timeout=15):
            log.info(did)
    except (OSError, ValueError) as e:
        log.warning("Fuji Studio not told about new photos: %s", e)


def set_time_zones():
    """Run your own script (extras.geotag). Many cameras don't save a time zone, and Immich then sorts their photos at the wrong hour."""
    if not GEOTAG:
        return
    try:
        subprocess.run([sys.executable, GEOTAG, "--apply"], check=True, timeout=900, stdout=subprocess.DEVNULL)
        log.info("time zones and locations are up to date")
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("time zones not set: %s", e)


def after_copy():
    """Optional: a problem here never fails the copy."""
    if not LIBRARY:
        return log.info("Immich isn't set up in config.toml: photos were only copied")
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
            set_time_zones()
            # last: a merged photo goes on top of its shots, so Immich must show them first
            tell_studio("brackets", "Fuji Studio is merging new brackets")
        elif not LIBRARY:
            sys.exit("Fill in [immich] in config.toml first")
        else:
            clean_up(args.dry_run)
            stack_raws(args.dry_run)
            fill_album(args.dry_run)
    except OSError as e:
        sys.exit(str(e))
