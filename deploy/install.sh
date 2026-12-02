#!/bin/bash
# Install / upgrade zigbee-rrd + zigbee-rrd-web from the wheel next to this
# script. Run as: sudo bash ~honza/zigbee-rrd-pkg/install.sh
#
# The package goes into a venv at /opt/zigbee-rrd that sees Debian's
# python3-paho-mqtt and python3-rrdtool (--system-site-packages), with the
# entry points /opt/zigbee-rrd/bin/zigbee-rrd and .../zigbee-rrd-web.
# Host settings stay outside the package and are never overwritten:
#     /etc/zigbee-rrd.env      MQTT_HOST, MQTT_USER, MQTT_PASSWORD, MQTT_TOPIC, ...
#     /etc/zigbee-rrd-web.env  LISTEN, PORT (created from the old unit on first run)
# The old script install in /usr/local/lib/zigbee-rrd{,-web} is backed up to
# /root/zigbee-rrd-legacy-*.tgz and removed. Idempotent: rerun for a new version.
set -euo pipefail
SRC=$(cd "$(dirname "$0")" && pwd)
VENV=/opt/zigbee-rrd
UNITS=/etc/systemd/system
WHEEL=$(ls "$SRC"/zigbee_rrd-*.whl | sort -V | tail -n 1)
echo "== $(basename "$WHEEL")"

[ -f /etc/zigbee-rrd.env ] || {
    echo "/etc/zigbee-rrd.env is missing; create it first (root:zigbee-rrd 640):" >&2
    echo "    MQTT_HOST=... MQTT_USER=reader MQTT_PASSWORD=... MQTT_TOPIC=zigbee2mqtt" >&2
    exit 1
}

echo "== packages"
apt-get install -y --no-install-recommends \
    python3-paho-mqtt python3-rrdtool rrdtool python3-installer

getent passwd zigbee-rrd >/dev/null || \
    useradd --system --home-dir /var/lib/zigbee-rrd --no-create-home \
            --shell /usr/sbin/nologin zigbee-rrd

if [ ! -e /etc/zigbee-rrd-web.env ]; then
    echo "== /etc/zigbee-rrd-web.env from the current unit"
    { grep -E '^Environment=(LISTEN|PORT)=' "$UNITS/zigbee-rrd-web.service" 2>/dev/null || true; } |
        sed 's/^Environment=//' > /etc/zigbee-rrd-web.env
    chmod 644 /etc/zigbee-rrd-web.env
    sed 's/^/   /' /etc/zigbee-rrd-web.env
fi

LEGACY=()
for f in /usr/local/lib/zigbee-rrd /usr/local/lib/zigbee-rrd-web; do
    [ -e "$f" ] && LEGACY+=("$f")
done
if [ ${#LEGACY[@]} -gt 0 ]; then
    BK=/root/zigbee-rrd-legacy-$(date +%Y%m%d-%H%M%S).tgz
    tar -czf "$BK" --ignore-failed-read "${LEGACY[@]}" \
        "$UNITS/zigbee-rrd.service" "$UNITS/zigbee-rrd-web.service" 2>/dev/null
    echo "== old scripts backed up to $BK (rollback.sh restores them)"
fi

echo "== venv $VENV"
systemctl stop zigbee-rrd-web.service zigbee-rrd.service 2>/dev/null || true
rm -rf "$VENV"
python3 -m venv --without-pip --system-site-packages "$VENV"
"$VENV/bin/python" -m installer "$WHEEL"
"$VENV/bin/zigbee-rrd" --version
"$VENV/bin/zigbee-rrd-web" --version
"$VENV/bin/python" -c 'import paho.mqtt.client, rrdtool'

echo "== services"
install -m 644 "$SRC/zigbee-rrd.service" "$UNITS/zigbee-rrd.service"
install -m 644 "$SRC/zigbee-rrd-web.service" "$UNITS/zigbee-rrd-web.service"
systemctl daemon-reload
systemctl enable zigbee-rrd.service zigbee-rrd-web.service
systemctl restart zigbee-rrd.service zigbee-rrd-web.service
if [ ${#LEGACY[@]} -gt 0 ]; then rm -rf "${LEGACY[@]}"; fi

if [ -f /etc/nginx/snippets/zigbee-rrd.conf ] && \
   ! cmp -s "$SRC/nginx-zigbee.conf" /etc/nginx/snippets/zigbee-rrd.conf; then
    echo "== nginx snippet changed"
    cp -a /etc/nginx/snippets/zigbee-rrd.conf /root/nginx-zigbee-rrd.conf.bak
    install -m 644 "$SRC/nginx-zigbee.conf" /etc/nginx/snippets/zigbee-rrd.conf
    if nginx -t; then systemctl reload nginx
    else cp -a /root/nginx-zigbee-rrd.conf.bak /etc/nginx/snippets/zigbee-rrd.conf; exit 1; fi
fi

sleep 3
systemctl --no-pager status zigbee-rrd.service zigbee-rrd-web.service | grep -E '●|Active:'
journalctl -u zigbee-rrd -n 5 --no-pager
PORT=$(sed -n 's/^PORT=//p' /etc/zigbee-rrd-web.env); PORT=${PORT:-8081}
curl -fsS -o /dev/null -w "local /api/sensors -> %{http_code}\n" "http://127.0.0.1:$PORT/api/sensors" || true
