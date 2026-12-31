#!/bin/bash
# Optional, for Immich: every 10 minutes, keep photos deleted in Immich deleted (deleted.py). Run without sudo: bash user/install.sh
set -euo pipefail
[ "$(id -u)" != 0 ] || { echo "Run it without sudo" >&2; exit 1; }
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
[ -n "$(python3 "$here/../config.py" immich.library)" ] || { echo "Fill in [immich] in config.toml first" >&2; exit 1; }
units=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user
mkdir -p "$units"
text=$(<"$here/immich-deleted.service")
printf '%s\n' "${text//@DIR@/"$(dirname "$here")"}" > "$units/immich-deleted.service"
cp "$here/immich-deleted.timer" "$units/"
systemctl --user daemon-reload
systemctl --user enable --now immich-deleted.timer
echo "Timer installed. To keep it running while you're logged out: sudo loginctl enable-linger $USER"
