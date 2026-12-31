#!/bin/bash
# Put Fujifilm photos from the photo drive back on the card in the NUC's reader, for the camera's own RAW Conversion:
#   sudo bash to_card.sh DSCF1360 DSCF0975
# Only adds files: nothing on the card is overwritten or deleted. Each copy is read back from the card and compared.
# It finds the card in the author's reader (system/99-sd-offload.rules). With another reader, name the card's partition (see lsblk):
#   sudo CARD=/dev/sdX1 bash to_card.sh DSCF1360
# TO_CARD_DIR=/some/folder uses a folder instead of the card (for tests, without sudo).
set -euo pipefail
stop() { echo "STOPPED: $*" >&2; exit 1; }
[ $# -gt 0 ] || stop "name the photos, such as DSCF1360"

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
as_user=(); [ -z "${SUDO_USER:-}" ] || as_user=(sudo -u "$SUDO_USER" -H)      # the settings are in your home folder, not root's
PHOTOS=$("${as_user[@]}" python3 "$here/config.py" photos.dest) || stop "the settings aren't right"

files=()
for shot in "$@"; do
  [[ $shot =~ ^DSCF[0-9]{4}$ ]] || stop "$shot isn't a photo name like DSCF1360"
  mapfile -t raws < <(find "$PHOTOS" -type f -name "$shot.RAF")
  [ ${#raws[@]} = 1 ] || stop "found ${#raws[@]} RAWs named $shot, need exactly one"
  files+=("${raws[0]}")
  [ ! -f "${raws[0]%.RAF}.JPG" ] || files+=("${raws[0]%.RAF}.JPG")
done

card=${TO_CARD_DIR:-}; dev=
if [ -z "$card" ]; then
  [ "$(id -u)" = 0 ] || stop "run it with sudo"
  if [ -n "${CARD:-}" ]; then
    [ -b "$CARD" ] && [ "$(lsblk -dno RM "$CARD" | tr -d ' ')" = 1 ] || stop "$CARD isn't a removable card"
    found=("$CARD")
  else
    shopt -s nullglob; found=(/dev/sd-reader-slot[01]-part1); shopt -u nullglob
  fi
  [ ${#found[@]} = 1 ] || stop "found ${#found[@]} cards in the reader, need exactly one"
  dev=$(readlink -f "${found[0]}")
  echo "Waiting for the import of this card to finish..."
  sleep 3
  while [[ $(systemctl show -p ActiveState --value "sd-offload@$(basename "$dev").service") = activating ]]; do sleep 2; done
  ! findmnt -n "$dev" >/dev/null || stop "the card is in use"
  card=$(mktemp -d)
  done_with_card() { ! mountpoint -q "$card" || umount "$card"; rmdir "$card"; }
  trap done_with_card EXIT
  mount -o rw,nosuid,nodev,noexec "$dev" "$card" || stop "can't write to the card: is its lock switch on?"
  [ -w "$card" ] || stop "the card is read-only: is its lock switch on?"
fi

[ -d "$card/DCIM" ] || stop "no DCIM folder: take one photo with the camera first, then try again"
folder=$(find "$card/DCIM" -mindepth 1 -maxdepth 1 -type d -name '[1-9][0-9][0-9]_FUJI' | sort | tail -1)
[ -n "$folder" ] || stop "no Fujifilm folder on the card: take one photo with the camera first, then try again"
need=$(du -cb "${files[@]}" | tail -1 | cut -f1)
[ "$(df --output=avail -B1 "$folder" | tail -1)" -gt $((need + 50000000)) ] || stop "not enough room on the card"
for f in "${files[@]}"; do          # check them all before copying any
  t=$folder/$(basename "$f")
  [ ! -e "$t" ] || cmp -s "$f" "$t" || stop "the card has another photo named $(basename "$f")"
done
for f in "${files[@]}"; do
  t=$folder/$(basename "$f")
  [ -e "$t" ] || { cp --update=none-fail --preserve=timestamps "$f" "$t" || { rm -f "$t"; stop "copying $(basename "$f") failed"; }; }
done
sync -f "$folder"
if [ -n "$dev" ]; then              # so the check reads the card, not memory
  umount "$card"; mount -o ro,nosuid,nodev,noexec "$dev" "$card"
fi
for f in "${files[@]}"; do
  cmp "$f" "$folder/$(basename "$f")" || stop "$(basename "$f") didn't copy well"
  echo "on the card: $(basename "$folder")/$(basename "$f")"
done
[ -z "$dev" ] || { umount "$card"; }
echo "DONE: ${#files[@]} files. You can take the card out now."
