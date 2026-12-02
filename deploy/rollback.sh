#!/bin/bash
# Undo install.sh. Run as: sudo bash ~honza/zigbee-rrd-pkg/rollback.sh [--remove]
#   default   go back to the old scripts from the newest /root/zigbee-rrd-legacy-*.tgz
#   --remove  remove the services completely (no legacy restore)
# RRD data (/var/lib/zigbee-rrd), /etc/zigbee-rrd*.env and nginx are left alone.
set -euo pipefail
systemctl disable --now zigbee-rrd-web.service zigbee-rrd.service 2>/dev/null || true
rm -f /etc/systemd/system/zigbee-rrd.service /etc/systemd/system/zigbee-rrd-web.service
rm -rf /opt/zigbee-rrd
BK=$(ls /root/zigbee-rrd-legacy-*.tgz 2>/dev/null | sort | tail -n 1 || true)
if [ "${1:-}" != --remove ] && [ -n "$BK" ]; then
    tar -C / -xzf "$BK"
    systemctl daemon-reload
    systemctl enable --now zigbee-rrd.service zigbee-rrd-web.service
    echo "restored the old scripts from $BK"
else
    systemctl daemon-reload
    echo "services removed (data in /var/lib/zigbee-rrd kept)"
fi
