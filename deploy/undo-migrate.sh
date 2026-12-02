#!/bin/bash
# Undo migrate-from-zigbee-rrd.sh: back to the old zigbee-rrd as it was.
# Run as: sudo bash ~honza/mqtt-rrd-pkg/undo-migrate.sh [BACKUP.tgz]
# (default: the newest /root/zigbee-rrd-before-mqtt-rrd-*.tgz)
# Data collected under /var/lib/mqtt-rrd meanwhile is kept (moved back).
set -euo pipefail
UNITS=/etc/systemd/system
[ "$(id -u)" = 0 ] || { echo "run with sudo" >&2; exit 1; }
BK=${1:-$(ls /root/zigbee-rrd-before-mqtt-rrd-*.tgz 2>/dev/null | sort | tail -n 1 || true)}
[ -f "$BK" ] || { echo "no backup /root/zigbee-rrd-before-mqtt-rrd-*.tgz found" >&2; exit 1; }
echo "== restoring from $BK"

systemctl disable --now mqtt-monitor.service mqtt-rrd-web.service mqtt-rrd.service 2>/dev/null || true
rm -f "$UNITS/mqtt-rrd.service" "$UNITS/mqtt-rrd-web.service" "$UNITS/mqtt-monitor.service"
rm -rf "$UNITS/mqtt-monitor.service.d"
rm -rf /opt/mqtt-rrd

if getent passwd mqtt-rrd >/dev/null && ! getent passwd zigbee-rrd >/dev/null; then
    usermod -l zigbee-rrd -d /var/lib/zigbee-rrd mqtt-rrd
fi
if getent group mqtt-rrd >/dev/null && ! getent group zigbee-rrd >/dev/null; then
    groupmod -n zigbee-rrd mqtt-rrd
fi
if [ -e /var/lib/mqtt-rrd ] && [ ! -e /var/lib/zigbee-rrd ]; then
    mv /var/lib/mqtt-rrd /var/lib/zigbee-rrd
fi

# units, env files, old program, nginx snippet + the files that include it
tar -C / -xzf "$BK"
rm -f /etc/mqtt-rrd.env /etc/mqtt-rrd-web.env /etc/nginx/snippets/mqtt-rrd.conf
systemctl daemon-reload
systemctl enable --now zigbee-rrd.service zigbee-rrd-web.service
if [ -e /etc/nginx/snippets/zigbee-rrd.conf ]; then
    nginx -t && systemctl reload nginx
fi
sleep 3
systemctl --no-pager status zigbee-rrd.service zigbee-rrd-web.service | grep -E '●|Active:' || true
echo "back on zigbee-rrd"
