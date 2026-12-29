# sd-card-offload

Put the Fujifilm X70's SD card in the NUC's reader. Photos are copied to the photo drive, checked, sorted by date, and show up in Immich.

- `offload.py`: copies JPG, RAF and video from `DCIM` to `/mnt/photos/fuji/YYYY/YYYY-MM-DD/`. Other cameras go to `/mnt/photos/cameras/MODEL/`. Every copy is read back and compared before it gets its real name. Photos already copied are skipped. **The card is mounted read-only and never erased**: format it in the camera once the light is green.
- `system/`: starts the copy when a card goes in (udev + systemd).
- `to_card.sh`: puts chosen X70 photos back on the card, for the camera's own RAW Conversion (`sudo bash to_card.sh DSCF1360`). The only thing here that writes to a card; it never overwrites or deletes.
- `notify.py`: phone notifications (copying, done, failed) through the ntfy app. Put a long random topic name in `~/.config/sd-offload/ntfy-topic` and subscribe to it in the app. `python3 notify.py` sends a test.
- `pico/`: status light on a Raspberry Pi Pico. Yellow = copying, green = done, red = error, off = idle. Optional, and not tested on hardware yet.

Immich reads the folder as a read-only external library. After each copy, `immich.py` asks it to scan, then moves phone uploads that are exactly the same file as a card photo to Immich's trash, passing on their heart and albums first. It also groups each RAW under its JPG, so the timeline shows one photo per shot, and tells the Fuji Studio editor to import new photos and to merge new exposure brackets. A phone copy stays until the card photo has a thumbnail; any still waiting after 5 minutes are handled at the next card, or by running `python3 immich.py`. Smaller or edited phone copies are left alone. It needs an Immich API key with `library.update`, `asset.read`, `asset.copy`, `asset.delete`, `stack.read` and `stack.create` in `~/.config/sd-offload/immich-key`; without one, the copy still works and new photos appear after the midnight scan. `python3 immich.py --dry-run` only counts.

    sudo bash install.sh                          # set up the automatic start
    python3 offload.py /path/to/card              # or run it by hand
    journalctl -u 'sd-offload@*'                  # what happened
    python3 -m unittest discover -s tests         # tests

If you delete a photo from the `fuji` folder, it's copied again next time unless you've also cleared it from the card.
