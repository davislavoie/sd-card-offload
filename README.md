# sd-card-offload

Put a camera's SD card in a Linux computer's USB card reader and the photos copy themselves: checked, sorted by date, with a
message on your phone when it's safe to take the card out. **The card is mounted read-only and never erased.**

    /mnt/photos/x70/2026/2026-12-30/DSCF1778.JPG       your main camera
    /mnt/photos/cameras/FinePix J10/2026/...           any other camera

Every copy is read back from disk and compared before it gets its real name. Photos already copied are skipped, so putting the same card
in again is fine. JPG, HEIC, video and most RAW formats are copied. Files of an unknown kind are named in the "done" message.

Optional: it can work with [Immich](https://immich.app), and show its status on a Raspberry Pi Pico.

Made for a Fujifilm X70 on Ubuntu and used there daily. Other cameras should work, but have had little testing.

## What you need
- Linux with systemd and Python 3.11 or newer. No Python packages.
- A **USB** card reader. Slots that show up as `/dev/mmcblk...` (many laptops) don't start the copy by themselves; run it by hand there.
- A card formatted by the camera (FAT or exFAT).

## Install
```bash
git clone https://github.com/davislavoie/sd-card-offload.git
cd sd-card-offload
mkdir -p ~/.config/sd-offload
cp config.example.toml ~/.config/sd-offload/config.toml
nano ~/.config/sd-offload/config.toml      # set dest and camera; dest must exist and be yours
python3 config.py                          # checks the settings
```
Try it by hand on a mounted card, or any folder with a `DCIM` folder in it:
```bash
python3 offload.py /path/to/card
```
The log names the cameras it found; `camera` in the settings must match your main one exactly. Then make it start by itself:
```bash
sudo bash install.sh
journalctl -f -u 'sd-offload*'             # watch it, then put a card in
```
The services run from this folder. After moving it, or after a `git pull`, run `sudo bash install.sh` again. Any USB drive with a `DCIM`
folder starts a copy too; other drives are left alone.

## Phone notifications (optional)
Install the [ntfy](https://ntfy.sh) app and subscribe to a long random topic name. Anyone who knows the name can read the messages, which hold only counts and errors.
```bash
echo my-long-random-topic > ~/.config/sd-offload/ntfy-topic && chmod 600 ~/.config/sd-offload/ntfy-topic
python3 notify.py                          # sends a test
```

## Immich (optional)
After each copy, `immich.py` has Immich scan the folder and groups each RAW under its JPG, so the timeline shows one photo per shot.
Two more things are off until you turn them on in the settings:

- `album`: keeps an album of everything from your main camera.
- `trash_phone_copies`: moves phone uploads that are exactly the same file as a card photo to Immich's trash, after passing on their heart and albums.

To set it up (last used with Immich 3.4):

1. Mount `dest` in Immich's server container, read-only, for example `- /mnt/photos/x70:/mnt/camera:ro` under `volumes:`.
2. In Immich, as an administrator, make an external library with the import path `/mnt/camera`. To show other cameras too, mount the
   `cameras` folder and add it as a second import path.
3. Make an API key with `library.read`, `library.update`, `asset.read`, `asset.copy`, `asset.delete`, `stack.read` and `stack.create`;
   for the album also `album.read`, `album.create`, `albumAsset.create` and `albumAsset.delete`. Save it in `~/.config/sd-offload/immich-key` and `chmod 600` it.
4. Find the library's `id` and `name`, and put them in `[immich]` in the settings with the paths from step 1:
   ```bash
   curl -s -H "x-api-key: $(cat ~/.config/sd-offload/immich-key)" http://localhost:2283/api/libraries
   ```
   Use the exact name: `deleted.py` would otherwise rename the library.
5. `python3 immich.py --dry-run` only counts, and shows whether the key works.

Immich can't delete photos from a read-only folder, so ones you delete come back at its next scan. `bash user/install.sh` adds a timer that
keeps them deleted in Immich (the files stay on your drive) and keeps the album up to date.
`python3 deleted.py --bring-back DSCF1440` undoes it for one photo.

**Photos at the wrong hour in Immich?** Many cameras save no time zone, and Immich then takes their clock for UTC. This project doesn't fix that
itself; `geotag` in the settings can run a script of yours after each scan.

## Also here
- `to_card.sh` puts chosen Fujifilm photos back on the card, for the camera's own RAW conversion: `sudo CARD=/dev/sdX1 bash to_card.sh DSCF1360`
  (`lsblk` shows the name). It's the only thing here that writes to a card, and it never overwrites or deletes. Needs coreutils 9.5 or newer.
- `pico/main.py` is a status light on a Raspberry Pi Pico with MicroPython: yellow = copying, green = done, red = error. Not tested on hardware yet.

## Good to know
- If you delete a photo from `dest`, it's copied again next time unless it's also gone from the card.
- Tests: `python3 -m unittest discover -s tests`
- Uninstall:
  ```bash
  sudo rm /etc/systemd/system/sd-offload@.service /etc/systemd/system/sd-offload-immich.service /etc/udev/rules.d/99-sd-offload.rules
  sudo systemctl daemon-reload && sudo udevadm control --reload
  systemctl --user disable --now immich-deleted.timer      # if you added it
  ```

MIT license.
