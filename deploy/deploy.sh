#!/bin/bash
# Run on the development computer (no sudo): builds the wheel and copies it with
# the install files to ~/mqtt-rrd-pkg/ on the host. Then on the host:
#     sudo bash ~/mqtt-rrd-pkg/migrate-from-zigbee-rrd.sh   # once, on hosts with the old zigbee-rrd
#     sudo bash ~/mqtt-rrd-pkg/install.sh                   # new install / upgrade
# Usage: deploy/deploy.sh gyarab|malina|<ssh destination> [extra ssh options...]
set -euo pipefail
cd "$(dirname "$0")/.."
case "${1:-}" in
    gyarab) SSH=(-p 44 10.13.0.1) ;;
    malina) SSH=(10.13.0.2) ;;
    "") echo "usage: $0 gyarab|malina|<ssh destination> [ssh options]" >&2; exit 2 ;;
    *) SSH=("$@") ;;
esac
rm -rf dist
uv build --wheel
WHEEL=$(ls dist/*.whl)
tar -cf - -C dist "$(basename "$WHEEL")" -C ../deploy install.sh rollback.sh \
    migrate-from-zigbee-rrd.sh undo-migrate.sh \
    mqtt-rrd.service mqtt-rrd-web.service mqtt-monitor.service \
    mqtt-monitor.toml.example nginx-mqtt-rrd.conf |
    ssh "${SSH[@]}" 'rm -rf ~/mqtt-rrd-pkg && mkdir ~/mqtt-rrd-pkg && tar -C ~/mqtt-rrd-pkg -xf - && ls -l ~/mqtt-rrd-pkg'
echo "copied to ~/mqtt-rrd-pkg/ on the host (see the comment at the top of this script)"
