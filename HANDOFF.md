# SD card offload: handoff

Last updated 2026-12-30. `README.md` says what each file does. The photo editor and the whole pipeline are described in
`apps/studio-server/HANDOFF.md` of the local LightCraft clone.

## State
Working and in daily use. When a card goes in: verified copy to dated folders → Immich scan → identical phone copies to
Immich's trash → each RAW under its JPG → the editor imports the photos → new exposure brackets are merged and put in Immich.

- Everything after the copy is optional: a problem there never fails the copy. Watch it with
  `journalctl -u 'sd-offload*' -f`; the editor's part with `journalctl --user -u fuji-studio -f`.
- Python changes work at once (the services run from this folder). Changes in `system/` need `sudo bash install.sh`.
- Card readers can lose contact as the card slides in: the first run fails after seconds and a second one starts by itself.
- Tests: `python3 -m unittest discover -s tests`. They never touch the real Immich or send notifications.

## Settings (30 Dec 2026)
Everything personal (folders, Immich IDs, Fuji Studio, geotag.py) is in `~/.config/sd-offload/config.toml`, read by `config.py`; `config.example.toml` explains
each one. **Without that file nothing runs**, so restore it with the keys. `system/` and `user/` are templates (`@DIR@` and so on) that the two `install.sh` fill in.
The NUC's installed units are from before this and do the same thing. `geotag.py` is not in this repo. Album, trashing phone copies and Immich are off unless set.

## Other cameras (26 Dec 2026)
Any camera but the X70 (by the model in the photo's EXIF) goes to `/mnt/photos/cameras/MODEL/YYYY/YYYY-MM-DD/`, so same-named files can't mix with X70
shots and Fuji Studio doesn't import them. Videos and photos without a model go with most of the card; none at all: `Unknown camera`.
Immich mounts it as `/mnt/cameras`, a second import path of the "Fuji X70" library (`~/Documents/immich/compose.yml`). The nightly backup includes it.
Unknown kinds of file are named in the "done" notification. Tried with a made-up FinePix J10 card (JPG + AVI), not yet with the real one.

## Time zones (26 Dec 2026)
The X70 and FinePix J10 save no time zone; Immich then took their clock for UTC and sorted them 5 hours early among located and iPhone photos.
`~/photo-locations/geotag.py --apply` (after each card, and hourly by cron) now labels them New York, with a small `.xmp` beside each file; the time
shown stays the same, and a location found later replaces a time-only `.xmp`. The J10's clock was wrong (2007): its first 19 photos (DSCF1219-1237)
were moved by 7295 days 16:02, in Immich and `.xmp` only. The files and their 2007 folders are unchanged, so the card isn't copied twice.
X70 videos (30 Dec): the MOV labels the camera's clock as UTC, so they were skipped until `geotag.py` learned to ignore that label on card videos.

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

Install the timer: `bash user/install.sh`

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
4. Travel box (planned 31 Dec 2026, nothing built, not decided on): a Raspberry Pi left plugged in at the hotel. Card -> `offload.py` -> the Pi's own storage,
   then a slow, resumable rsync over Tailscale to an inbox on the NUC (not in `dest`), laid out like a card (`DCIM`), so `offload.py` on the NUC checks, sorts and
   skips as usual, then `immich.py --scan`. Never upload straight to Immich (makes duplicates, skips Fuji Studio). The Pi's key may only write to the inbox. The Pi
   deletes nothing in the first version. Same time zone on the Pi as the NUC (videos are dated by file time). Order: test inbox from the NUC, Pi at home, one trip.
   To check: does Fuji Studio cope with JPGs arriving before their RAWs? A busy day is about 130 shots, 5.6 GB (RAF 34 MB, JPG 9 MB).
