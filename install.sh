#!/bin/bash
# Make the offload start by itself when a card goes in. Fill in ~/.config/sd-offload/config.toml first, then: sudo bash install.sh
# Run it again after moving this folder, changing require_mount, or updating. DESTDIR=/some/folder writes the files there instead (to look at them).
set -euo pipefail
stop() { echo "STOPPED: $*" >&2; exit 1; }
dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
root=${DESTDIR:-}
if [ -z "$root" ]; then
  [ "$(id -u)" = 0 ] || stop "run it with sudo"
  user=${SUDO_USER:-root}
  [ "$user" != root ] || stop "run it with sudo from your own account, not as root: the copy runs as you"
  as_user=(sudo -u "$user" -H)
else
  user=$(id -un); as_user=(env)
fi
[[ $dir =~ ^[A-Za-z0-9/._\ -]+$ ]] || stop "move this folder to a path with only plain letters, digits, spaces and . _ -"
setting() { "${as_user[@]}" python3 "$dir/config.py" "$1"; }
dest=$(setting photos.dest) || stop "the settings aren't right"
mount=$(setting photos.require_mount); mount=${mount:-/}
[[ $mount =~ ^[A-Za-z0-9/._\ -]+$ ]] || stop "require_mount has unusual characters: $mount"
mountpoint -q "$mount" || stop "$mount (require_mount) isn't a mounted drive"
"${as_user[@]}" test -w "$dest" -a -d "$dest" || stop "$dest doesn't exist, or $user can't write there"

install -d "$root/etc/systemd/system" "$root/etc/udev/rules.d"
for unit in sd-offload@.service sd-offload-immich.service; do
  text=$(<"$dir/system/$unit")
  text=${text//@USER@/"$user"}; text=${text//@DIR@/"$dir"}
  text=${text//@MOUNT_UNIT@/"$(systemd-escape -p --suffix=mount "$mount")"}; text=${text//@MOUNT@/"$mount"}
  # the group that may use the status light; not every system has it, and the service wouldn't start
  getent group dialout >/dev/null || text=${text//SupplementaryGroups=dialout/}
  printf '%s\n' "$text" > "$root/etc/systemd/system/$unit"
  chmod 644 "$root/etc/systemd/system/$unit"
done
install -m 644 "$dir/system/99-sd-offload.rules" "$root/etc/udev/rules.d/"
[ -z "$root" ] || { echo "Written to $root, nothing installed"; exit 0; }
systemctl daemon-reload; udevadm control --reload
echo "SD card offload installed: photos go to $dest. Watch it with: journalctl -f -u 'sd-offload*'"
