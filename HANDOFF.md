# SD card offload: handoff

Last updated 2026-12-21. `README.md` says what each file does. The photo editor and the whole pipeline are described in
`apps/studio-server/HANDOFF.md` of the local LightCraft clone.

## State
Working and in daily use. When a card goes in: verified copy to dated folders → Immich scan → identical phone copies to
Immich's trash → each RAW under its JPG → the editor imports the photos → new exposure brackets are merged and put in Immich.

- Everything after the copy is optional: a problem there never fails the copy. Watch it with
  `journalctl -u 'sd-offload*' -f`; the editor's part with `journalctl --user -u fuji-studio -f`.
- Python changes work at once (the services run from this folder). Changes in `system/` need `sudo bash install.sh`.
- Card readers can lose contact as the card slides in: the first run fails after seconds and a second one starts by itself.
- Tests: `python3 -m unittest discover -s tests`. They never touch the real Immich or send notifications.

## How to set up and change it
    sudo bash install.sh                        # once, and after changes in system/: udev rule and services
    python3 -m unittest discover -s tests       # after any change
    python3 offload.py /path/to/card            # copy by hand
    python3 immich.py --dry-run                 # what the Immich step would do
There is nothing to compile, and no Python packages to install.

## Next steps
0. Star ratings: built (`find_rating`, `send_ratings`), not yet seen with a really rated card. Check that a photo rated after its
   copy isn't copied again as `_2`, and that its stars reach the editor.
1. Merge branch `reader-name-immich-scan` into `main`.
2. Notifications don't pop up on the iPhone with ntfy (a known problem of its app): switch `notify.py` to another service if wanted.
3. The bracket step has only run on a test copy so far: check it with the next card that has a real bracket.
4. The status light (`pico/`) is still untested.
