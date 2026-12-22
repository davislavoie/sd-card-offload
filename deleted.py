#!/usr/bin/env python3
"""Keep photos deleted in Immich deleted.

    deleted.py                          run by a timer every hour, and before each scan after a card
    deleted.py --bring-back DSCF1440    let Immich show a photo again whose trash was emptied

Immich may only read the photo folders, so deleting there never deletes the file, and the next scan would add it again.
- A JPG in the trash takes its RAW along, which would show up in its place. Restoring the JPG restores the RAW.
- A photo gone from the trash too goes on the library's list of files to skip (its exclusion patterns).
The files themselves are never touched. Until the trash is emptied, everything can be restored in Immich as usual.
"""
import argparse, fcntl, json, logging, os, re, sys
from pathlib import Path

import immich

STATE = Path.home() / ".config/sd-offload/immich-photos.json"      # what Immich had last time, to see what went
LIBRARIES = {"Fuji X70": (immich.LIBRARY, immich.DEST, immich.INSIDE),
             "Edits": ("d3f7ad62-a0be-474b-bfc0-731f0effcfd0", Path("/mnt/photos/edits"), "/mnt/edits/")}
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
        if not path.lower().endswith(".raf"):
            continue
        jpg = next((photos[p] for e in (".JPG", ".jpg", ".JPEG", ".jpeg") if (p := path[:-4] + e) in photos), None)
        if jpg and jpg["isTrashed"] and not a["isTrashed"]:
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


def keep_deleted():
    STATE.parent.mkdir(parents=True, exist_ok=True)
    with open(STATE.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = load()
        for name, (library, folder, inside) in LIBRARIES.items():
            photos = {a["originalPath"]: a for a in immich.search(libraryId=library, withDeleted=True)}
            mine = state.setdefault(name, {"photos": [], "skip": []})
            known = set(mine["photos"])
            gone = sorted(p for p in known - photos.keys() if (folder / p.removeprefix(inside)).is_file())
            if len(gone) > max(20, len(known) // 2):       # a reset or broken Immich, not somebody deleting photos
                log.warning("%s: %d of %d photos are gone from Immich, too many at once: nothing done", name, len(gone), len(known))
                continue
            if gone:
                skipped(name, lambda now: now + [x for x in map(pattern, gone) if x not in now])
                log.info("%s: %d deleted photos stay deleted", name, len(gone))
            mine["photos"] = sorted(photos)
            mine["skip"] = sorted(set(mine["skip"]) - photos.keys() | set(gone))
            if library == immich.LIBRARY:
                trash_raws(photos, state)
            save(state)


def hidden():
    """Files in the card folder that Immich skips."""
    return {immich.DEST / p.removeprefix(immich.INSIDE) for p in load().get("Fuji X70", {}).get("skip", [])}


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
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        bring_back(args.bring_back) if args.bring_back else keep_deleted()
    except OSError as e:
        sys.exit(str(e))
