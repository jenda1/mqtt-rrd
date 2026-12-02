#!/bin/bash
# Install / upgrade mqtt-rrd + mqtt-rrd-web from the wheel next to this script.
# Run as: sudo bash ~honza/mqtt-rrd-pkg/install.sh
# (A host still running the old zigbee-rrd: run migrate-from-zigbee-rrd.sh
# instead, it renames everything and then calls this script.)
#
# The package goes into a venv at /opt/mqtt-rrd that sees Debian's
# python3-paho-mqtt and python3-rrdtool (--system-site-packages), with the
# entry points /opt/mqtt-rrd/bin/mqtt-rrd and .../mqtt-rrd-web.
# Host settings stay outside the package and are never overwritten:
#     /etc/mqtt-rrd.env      MQTT_HOST, MQTT_USER, MQTT_PASSWORD, MQTT_TOPIC, ...
#     /etc/mqtt-rrd-web.env  LISTEN, PORT (optional)
# Idempotent: rerun for a new version.
set -euo pipefail
SRC=$(cd "$(dirname "$0")" && pwd)
VENV=/opt/mqtt-rrd
UNITS=/etc/systemd/system
SNIPPET=/etc/nginx/snippets/mqtt-rrd.conf
# The wheel: next to this script (deploy.sh copies it there) or in ../dist
# (uv build in a checkout of the repository); the newest version wins.
WHEEL=$(ls "$SRC"/mqtt_rrd-*.whl "$SRC"/../dist/mqtt_rrd-*.whl 2>/dev/null | sort -V | tail -n 1 || true)
[ -n "$WHEEL" ] || { echo "no mqtt_rrd-*.whl in $SRC or $(cd "$SRC/.." && pwd)/dist: run 'uv build' first" >&2; exit 1; }
echo "== $(basename "$WHEEL")"

if [ -e /etc/zigbee-rrd.env ] || [ -e "$UNITS/zigbee-rrd.service" ]; then
    echo "the old zigbee-rrd is still installed: run migrate-from-zigbee-rrd.sh first" >&2
    exit 1
fi
[ -f /etc/mqtt-rrd.env ] || {
    echo "/etc/mqtt-rrd.env is missing; create it first (root:mqtt-rrd 640):" >&2
    echo "    MQTT_HOST=... MQTT_USER=reader MQTT_PASSWORD=... MQTT_TOPIC=zigbee2mqtt" >&2
    exit 1
}

echo "== packages"
apt-get install -y --no-install-recommends \
    python3-paho-mqtt python3-rrdtool rrdtool python3-installer

getent passwd mqtt-rrd >/dev/null || \
    useradd --system --home-dir /var/lib/mqtt-rrd --no-create-home \
            --shell /usr/sbin/nologin mqtt-rrd

echo "== venv $VENV"
systemctl stop mqtt-monitor.service mqtt-rrd-web.service mqtt-rrd.service 2>/dev/null || true
rm -rf "$VENV"
python3 -m venv --without-pip --system-site-packages "$VENV"
"$VENV/bin/python" -m installer "$WHEEL"
"$VENV/bin/mqtt-rrd" --version
"$VENV/bin/mqtt-rrd-web" --version
"$VENV/bin/mqtt-monitor" --version
"$VENV/bin/python" -c 'import paho.mqtt.client, rrdtool'

echo "== services"
install -m 644 "$SRC/mqtt-rrd.service" "$UNITS/mqtt-rrd.service"
install -m 644 "$SRC/mqtt-rrd-web.service" "$UNITS/mqtt-rrd-web.service"
systemctl daemon-reload
systemctl enable mqtt-rrd.service mqtt-rrd-web.service
systemctl restart mqtt-rrd.service mqtt-rrd-web.service

echo "== monitor (mqtt-monitor)"
install -m 644 "$SRC/mqtt-monitor.service" "$UNITS/mqtt-monitor.service"
DROPIN=$UNITS/mqtt-monitor.service.d
if getent group i2c >/dev/null; then
    # PiPower HAT & co.: the I2C device nodes belong to group i2c
    install -d "$DROPIN"
    printf '[Service]\nSupplementaryGroups=i2c\nDeviceAllow=char-i2c rw\n' > "$DROPIN/i2c.conf"
fi
install -m 644 "$SRC/mqtt-monitor.toml.example" /etc/mqtt-monitor.toml.example
systemctl daemon-reload
if [ -f /etc/mqtt-monitor.toml ]; then
    systemctl enable mqtt-monitor.service
    systemctl restart mqtt-monitor.service
else
    systemctl disable mqtt-monitor.service 2>/dev/null || true
    echo "   not configured: copy /etc/mqtt-monitor.toml.example to"
    echo "   /etc/mqtt-monitor.toml (password in /etc/mqtt-monitor.env) and rerun"
fi

if [ -f "$SNIPPET" ] && ! cmp -s "$SRC/nginx-mqtt-rrd.conf" "$SNIPPET"; then
    echo "== nginx snippet changed"
    cp -a "$SNIPPET" /root/nginx-mqtt-rrd.conf.bak
    install -m 644 "$SRC/nginx-mqtt-rrd.conf" "$SNIPPET"
    if nginx -t; then systemctl reload nginx
    else cp -a /root/nginx-mqtt-rrd.conf.bak "$SNIPPET"; exit 1; fi
fi

sleep 3
systemctl --no-pager status mqtt-rrd.service mqtt-rrd-web.service mqtt-monitor.service | grep -E '●|Active:' || true
journalctl -u mqtt-rrd -u mqtt-monitor -n 6 --no-pager
PORT=$(sed -n 's/^PORT=//p' /etc/mqtt-rrd-web.env 2>/dev/null || true); PORT=${PORT:-8081}
curl -fsS -o /dev/null -w "local /api/sensors -> %{http_code}\n" "http://127.0.0.1:$PORT/api/sensors" || true
if [ -f "$SNIPPET" ]; then
    curl -sS -o /dev/null -w "https /mqtt/ -> %{http_code}\n" --resolve lanovi.ddns.net:443:127.0.0.1 https://lanovi.ddns.net/mqtt/ || true
fi
