#!/usr/bin/env bash
# Start the mesh logger as a transient user unit (gone after a host reboot; run this again).
#   mesh-log.service   logger.py, connected to the host's node over Wi-Fi (local.py)
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if systemctl --user is-active --quiet mesh-home-log; then
  echo "the old recorder (mesh-home-log) is running; stop it first with home-log/stop.sh" >&2; exit 1
fi
if ! systemctl --user is-active --quiet mesh-log; then
  systemctl --user reset-failed mesh-log.service 2>/dev/null || true
  systemd-run --user --quiet --collect --unit=mesh-log -p Restart=on-failure -p RestartSec=10 \
    -p WorkingDirectory="$here" "$here/../.venv/bin/python" -u "$here/logger.py"
fi
systemctl --user --no-pager list-units 'mesh-log*' | sed -n '1,3p'
