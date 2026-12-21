#!/bin/bash
# Make the offload start by itself when a card goes in. Run with: sudo bash install.sh
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Run with sudo" >&2; exit 1; }
cd "$(dirname "${BASH_SOURCE[0]}")/system"
install -m 644 sd-offload@.service sd-offload-immich.service /etc/systemd/system/
install -m 644 99-sd-offload.rules /etc/udev/rules.d/
systemctl daemon-reload; udevadm control --reload
echo "SD card offload installed. Watch it with: journalctl -f -u 'sd-offload@*'"
