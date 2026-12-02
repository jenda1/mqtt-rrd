#!/bin/bash
# Remove mqtt-rrd services and /opt/mqtt-rrd.
# Run as: sudo bash ~honza/mqtt-rrd-pkg/rollback.sh
# RRD data (/var/lib/mqtt-rrd), /etc/mqtt-rrd*.env and nginx are left alone.
# To go back to the old zigbee-rrd after a migration, use undo-migrate.sh instead.
set -euo pipefail
systemctl disable --now mqtt-monitor.service mqtt-rrd-web.service mqtt-rrd.service 2>/dev/null || true
rm -f /etc/systemd/system/mqtt-rrd.service /etc/systemd/system/mqtt-rrd-web.service \
      /etc/systemd/system/mqtt-monitor.service
rm -rf /etc/systemd/system/mqtt-monitor.service.d
rm -rf /opt/mqtt-rrd
systemctl daemon-reload
echo "services removed (data in /var/lib/mqtt-rrd kept)"
