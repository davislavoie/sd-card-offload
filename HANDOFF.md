# SD card offload: handoff

Last updated 2026-12-22. `README.md` says what each file does. The photo editor and the whole pipeline are described in
`apps/studio-server/HANDOFF.md` of the local LightCraft clone.

## State
Working and in daily use. When a card goes in: verified copy to dated folders → Immich scan → identical phone copies to
Immich's trash → each RAW under its JPG → the editor imports the photos → new exposure brackets are merged and put in Immich.

- Everything after the copy is optional: a problem there never fails the copy. Watch it with
  `journalctl -u 'sd-offload*' -f`; the editor's part with `journalctl --user -u fuji-studio -f`.
- Python changes work at once (the services run from this folder). Changes in `system/` need `sudo bash install.sh`.
- Card readers can lose contact as the card slides in: the first run fails after seconds and a second one starts by itself.
- Tests: `python3 -m unittest discover -s tests`. They never touch the real Immich or send notifications.

## Photos deleted in Immich (`deleted.py`)
Immich can't delete the originals, so its next scan used to add them again. Now, every 10 minutes (user timer `immich-deleted`) and before
the scan after a card: a JPG in the trash takes its RAW along (restoring it restores the RAW), and what is gone from the trash too
goes on the library's skip list. It compares with `~/.config/sd-offload/immich-photos.json`; more than half gone at once is taken for
a broken Immich and ignored. `python3 deleted.py --bring-back DSCF1440` undoes it. The files stay on the drive. Fuji Studio
is told too and moves the shots to its Recently Deleted (and back).
The same run sends Fuji Studio the hearted shots, which get one star there (`hearts`): the pushed edit decides, else the JPG, else the RAW.
A hearted phone copy counts for the card photo of the same second, if there is exactly one.
## Album "Fuji X70" (`immich.fill_album`, 23 Dec 2026)
Immich shows stacks closed up in the timeline, not in search or albums. So this album holds one photo per shot: tops of stacks, without raws,
bracket shots, or phone copies taken in the same second as a card photo. `deleted.py` updates it every 10 minutes; `~/.config/sd-offload/album.json`
has its id and what we put in. Photos taken out by hand stay out; a deleted album isn't made again unless that file is removed.
The key has `albumAsset.create` and `albumAsset.delete` (both tried on the real album 23 Dec); without them the album is never updated (403 in the journal).
If the edit on top of a stack is trashed in Immich, the whole shot vanishes from the timeline and the album until the edit is restored (DSCF1390, restored 24 Dec).

Install the timer: `cp user/* ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user enable --now immich-deleted.timer`

## How to set up and change it
    sudo bash install.sh                        # once, and after changes in system/: udev rule and services
    python3 -m unittest discover -s tests       # after any change
    python3 offload.py /path/to/card            # copy by hand
    python3 immich.py --dry-run                 # what the Immich step would do
There is nothing to compile, and no Python packages to install.

## Next steps
0. Star ratings: seen working with a real card on 2026-12-22 (2 photos rated after their copy: stars arrived, no `_2`).
1. iPhone notifications (ntfy): the user reports the last one arrived (2026-12-22). Switch `notify.py` to another service only if they fail again.
2. Real brackets (2026-12-22) weren't merged by themselves: the editor hadn't imported them yet. Fixed in the editor; check with the next one.
3. The status light (`pico/`) is still untested.
