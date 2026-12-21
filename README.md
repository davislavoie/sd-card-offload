# sd-card-offload

Put the Fujifilm X70's SD card in the NUC's reader. Photos are copied to the photo drive, checked, sorted by date, and show up in Immich.

- `offload.py`: copies JPG, RAF and video from `DCIM` to `/mnt/photos/fuji/YYYY/YYYY-MM-DD/`. Every copy is read back and compared before it gets its real name. Photos already copied are skipped. **The card is mounted read-only and never erased**: format it in the camera once the light is green.
- `system/`: starts the copy when a card goes in (udev + systemd).
- `pico/`: status light on a Raspberry Pi Pico. Yellow = copying, green = done, red = error, off = idle. Optional, and not tested on hardware yet.

Immich reads the folder as a read-only external library and is asked to scan it after each copy. That needs an Immich API key with the `library.update` permission in `~/.config/sd-offload/immich-key`; without one, new photos appear after Immich's midnight scan.

    sudo bash install.sh                          # set up the automatic start
    python3 offload.py /path/to/card              # or run it by hand
    journalctl -u 'sd-offload@*'                  # what happened
    python3 -m unittest discover -s tests         # tests

If you delete a photo from the `fuji` folder, it's copied again next time unless you've also cleared it from the card.
