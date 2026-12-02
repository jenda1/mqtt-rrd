#!/bin/bash
# Run on the development computer (no sudo): builds the wheel and copies it with
# the install files to ~/zigbee-rrd-pkg/ on the host. Then on the host:
#     sudo bash ~/zigbee-rrd-pkg/install.sh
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
    zigbee-rrd.service zigbee-rrd-web.service nginx-zigbee.conf |
    ssh "${SSH[@]}" 'rm -rf ~/zigbee-rrd-pkg && mkdir ~/zigbee-rrd-pkg && tar -C ~/zigbee-rrd-pkg -xf - && ls -l ~/zigbee-rrd-pkg'
echo "now on the host: sudo bash ~/zigbee-rrd-pkg/install.sh"
