#!/usr/bin/env python3
"""Keep photos deleted in Immich deleted, and tell the editor about them and about hearts.

    deleted.py                          run by a timer every 10 minutes, and before each scan after a card (user/install.sh)
    deleted.py --bring-back DSCF1440    let Immich show a photo again whose trash was emptied

Immich may only read the photo folders, so deleting there never deletes the file, and the next scan would add it again.
- A JPG in the trash takes its RAW along, which would show up in its place. Restoring the JPG restores the RAW.
- A photo gone from the trash too goes on the library's list of files to skip (its exclusion patterns).
- The Fuji Studio editor, if you use it, is told, and moves these photos to its Recently Deleted (and back).
- A heart in Immich is a star in Fuji Studio.
- The album, if you set one, is kept up to date (immich.fill_album).
The files themselves are never touched. Until the trash is emptied, everything can be restored in Immich as usual.
"""
import argparse, fcntl, json, logging, os, re, sys, urllib.request
from pathlib import Path

import immich
from config import SETTINGS

STATE = Path.home() / ".config/sd-offload/immich-photos.json"      # what Immich had last time, to see what went
CARDS = SETTINGS["immich.library_name"]
LIBRARIES = {CARDS: (immich.LIBRARY, immich.DEST, immich.INSIDE)}      # by their names in Immich
if SETTINGS["extras.edits_library"]:
    LIBRARIES["Edits"] = (SETTINGS["extras.edits_library"], Path(SETTINGS["extras.edits_dir"]), SETTINGS["extras.edits_inside"])
log = logging.getLogger("offload")


def load():
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def save(state):
    part = STATE.with_suffix(".part")
    part.write_text(json.dumps(state, indent=1))
    os.replace(part, STATE)


def skipped(name, change=None):
    """The library's exclusion patterns, after `change` if given. (Naming it as it is named changes nothing, and answers with them.)"""
    where = f"/libraries/{LIBRARIES[name][0]}"
    now = immich.api("PUT", where, {"name": name})["exclusionPatterns"]
    new = change(now) if change else now
    return now if new == now else immich.api("PUT", where, {"exclusionPatterns": new})["exclusionPatterns"]


def pattern(path):
    return re.sub(r"([\\*?{}()\[\]!+@|])", r"\\\1", path)


def trash_raws(photos, state):
    """The RAW of a JPG in the trash goes there too, and comes back with it."""
    ours, take, back = set(state.get("raws", [])), [], []
    for path, a in photos.items():
        if os.path.splitext(path)[1].lower() not in immich.RAWS:
            continue
        jpg = next((photos[p] for e in (".JPG", ".jpg", ".JPEG", ".jpeg") if (p := os.path.splitext(path)[0] + e) in photos), None)
        if jpg and jpg["isTrashed"] and not jpg.get("isOffline") and not a["isTrashed"]:
            # (a RAW restored by itself after we trashed it is wanted: leave it)
            if a["id"] not in ours:
                take.append(a["id"])
        elif jpg and not jpg["isTrashed"] and a["id"] in ours:
            ours.discard(a["id"])
            if a["isTrashed"]:
                back.append(a["id"])
    if take:
        immich.api("DELETE", "/assets", {"ids": take, "force": False})
        log.info("%d RAWs moved to Immich's trash with their JPG", len(take))
    if back:
        immich.api("POST", "/trash/restore/assets", {"ids": back})
        log.info("%d RAWs restored with their JPG", len(back))
    state["raws"] = sorted(ours | set(take))


def tell_studio(photos, skip):
    """Which shots are deleted: by their JPG, or by the RAW where that is all there is. Optional: the next run says it again."""
    # (only the main camera's: it doesn't have other cameras)
    photos, skip = {p: a for p, a in photos.items() if p.startswith(immich.INSIDE)}, [p for p in skip if p.startswith(immich.INSIDE)]
    # (offline: the file is missing, say with the drive unplugged; nobody deleted that)
    gone = {p for p, a in photos.items() if a["isTrashed"] and not a.get("isOffline")} | set(skip)
    jpgs = {os.path.splitext(p)[0]: p for p in {*photos, *skip} if p.lower().endswith((".jpg", ".jpeg"))}
    shots = sorted({s for p in gone if jpgs.get(s := os.path.splitext(p)[0], p) == p})
    if len(shots) > max(50, (len(photos) + len(skip)) // 4):       # (two files each: half of all shots)
        log.warning("%d deleted shots, too many to believe: Fuji Studio not told", len(shots))
        return
    post("deleted", [s.removeprefix(immich.INSIDE) for s in shots])


def post(what, shots):
    if not immich.STUDIO:
        return
    try:
        body = json.dumps({"shots": shots}).encode()
        with urllib.request.urlopen(urllib.request.Request(immich.STUDIO + what, body, method="POST"), timeout=15):
            pass
    except (OSError, ValueError) as e:
        log.warning("Fuji Studio not told about %s: %s", what, e)


def hearts(card, edits, phone):
    """Shots with a heart. The photo on top of the stack decides, as that is the one seen: the edit, else the JPG, else the RAW.
    Also a heart on a phone copy (phones re-encode, so it isn't the same file) of the one shot taken in that second."""
    top, at = {}, {}
    for inside, photos in ((immich.INSIDE, card), (LIBRARIES["Edits"][2] if "Edits" in LIBRARIES else "", edits)):
        for path, a in sorted(photos.items(), key=lambda x: not x[0].lower().endswith(".raf")):       # later ones win
            if not a["isTrashed"] and path.startswith(inside):
                shot = os.path.splitext(path.removeprefix(inside))[0]
                top[shot] = a["isFavorite"]
                if photos is card:
                    at.setdefault(a["localDateTime"][:19], set()).add(shot)
    found = {shot for shot, heart in top.items() if heart}
    for a in phone:
        same = at.get(a["localDateTime"][:19], ())
        if len(same) == 1:
            found |= same
    return sorted(found)


def keep_deleted():
    STATE.parent.mkdir(parents=True, exist_ok=True)
    with open(STATE.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state, seen = load(), {}
        for name, (library, folder, inside) in LIBRARIES.items():
            photos = {a["originalPath"]: a for a in immich.search(libraryId=library, withDeleted=True)}
            mine = state.setdefault(name, {"photos": [], "skip": []})
            known = set(mine["photos"])
            gone = sorted(p for p in known - photos.keys() if (immich.on_disk(p) or folder / p.removeprefix(inside)).is_file())
            if len(gone) > max(20, len(known) // 2):       # a reset or broken Immich, not somebody deleting photos
                log.warning("%s: %d of %d photos are gone from Immich, too many at once: nothing done", name, len(gone), len(known))
                continue
            if gone:
                skipped(name, lambda now: now + [x for x in map(pattern, gone) if x not in now])
                log.info("%s: %d deleted photos stay deleted", name, len(gone))
            seen[name] = photos
            mine["photos"] = sorted(photos)
            mine["skip"] = sorted(set(mine["skip"]) - photos.keys() | set(gone))
            if library == immich.LIBRARY:
                trash_raws(photos, state)
            save(state)
            if library == immich.LIBRARY:
                tell_studio(photos, mine["skip"])
        if immich.STUDIO and len(seen) == len(LIBRARIES) and seen[CARDS]:
            phone = [a for a in immich.search(model=immich.CAMERA, isFavorite=True) if not a.get("libraryId") and not a["isTrashed"]]
            post("hearts", hearts(seen[CARDS], seen.get("Edits", {}), phone))


def hidden():
    """Files in the card folder that Immich skips."""
    return {immich.on_disk(p) for p in load().get(CARDS, {}).get("skip", [])}


def bring_back(shot):
    with open(STATE.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state, found = load(), []
        for name, (library, _, _) in LIBRARIES.items():
            mine = state.get(name, {"skip": []})
            back = [p for p in mine["skip"] if Path(p).stem == shot]
            if back:
                skipped(name, lambda now: [x for x in now if x not in set(map(pattern, back))])
                mine["skip"] = [p for p in mine["skip"] if p not in back]
                save(state)
                immich.api("POST", f"/libraries/{library}/scan")
                found += back
    print("\n".join(["Immich is adding:", *found]) if found else f"{shot} isn't among the photos kept out of Immich")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--bring-back", metavar="SHOT")
    args = ap.parse_args()
    if not immich.LIBRARY:
        sys.exit("Fill in [immich] in config.toml first")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        if args.bring_back:
            bring_back(args.bring_back)
        else:
            try:
                keep_deleted()
            finally:
                immich.fill_album()
    except OSError as e:
        sys.exit(str(e))
