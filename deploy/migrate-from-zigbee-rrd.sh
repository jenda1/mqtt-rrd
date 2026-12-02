#!/bin/bash
# One-time rename of an existing zigbee-rrd installation to mqtt-rrd, then
# install the mqtt-rrd package. Run as:
#     sudo bash ~honza/mqtt-rrd-pkg/migrate-from-zigbee-rrd.sh
#
#   services   zigbee-rrd{,-web}.service      -> mqtt-rrd{,-web}.service
#   program    /usr/local/lib/zigbee-rrd{,-web} (old scripts) or /opt/zigbee-rrd
#                                             -> /opt/mqtt-rrd (venv, install.sh)
#   user/group zigbee-rrd                     -> mqtt-rrd (same uid/gid, renamed)
#   data       /var/lib/zigbee-rrd            -> /var/lib/mqtt-rrd (moved, not copied)
#   config     /etc/zigbee-rrd.env            -> /etc/mqtt-rrd.env
#              LISTEN/PORT from the old web unit (or /etc/zigbee-rrd-web.env)
#                                             -> /etc/mqtt-rrd-web.env
#   nginx      snippets/zigbee-rrd.conf       -> snippets/mqtt-rrd.conf, URL /zigbee/
#              -> /mqtt/ (the old URL redirects); the include line in every
#              nginx file that has it is switched to the new snippet.
#
# Everything replaced is first saved to /root/zigbee-rrd-before-mqtt-rrd-*.tgz;
# undo-migrate.sh restores it. The RRD data is moved, not in the backup.
set -euo pipefail
SRC=$(cd "$(dirname "$0")" && pwd)
UNITS=/etc/systemd/system
OLD_SNIPPET=/etc/nginx/snippets/zigbee-rrd.conf
NEW_SNIPPET=/etc/nginx/snippets/mqtt-rrd.conf

[ "$(id -u)" = 0 ] || { echo "run with sudo" >&2; exit 1; }
if [ ! -e "$UNITS/zigbee-rrd.service" ] && [ ! -e /var/lib/zigbee-rrd ] && [ ! -e /etc/zigbee-rrd.env ]; then
    echo "no zigbee-rrd installation found, nothing to migrate (use install.sh)"; exit 0
fi
if [ -e /var/lib/zigbee-rrd ] && [ -e /var/lib/mqtt-rrd ]; then
    echo "both /var/lib/zigbee-rrd and /var/lib/mqtt-rrd exist; sort that out by hand" >&2; exit 1
fi
[ -f /etc/zigbee-rrd.env ] || [ -f /etc/mqtt-rrd.env ] || {
    echo "/etc/zigbee-rrd.env not found" >&2; exit 1; }
# The wheel: next to this script (deploy.sh copies it there) or in ../dist
# (uv build in a checkout of the repository); the newest version wins.
WHEEL=$(ls "$SRC"/mqtt_rrd-*.whl "$SRC"/../dist/mqtt_rrd-*.whl 2>/dev/null | sort -V | tail -n 1 || true)
[ -n "$WHEEL" ] || { echo "no mqtt_rrd-*.whl in $SRC or $(cd "$SRC/.." && pwd)/dist: run 'uv build' first" >&2; exit 1; }

trap 'echo; echo "!! migration FAILED; to go back: sudo bash $SRC/undo-migrate.sh" >&2' ERR

echo "== backup"
NGINX_FILES=$(grep -rlF 'snippets/zigbee-rrd.conf' /etc/nginx 2>/dev/null | grep -v "^$OLD_SNIPPET$" || true)
BK=/root/zigbee-rrd-before-mqtt-rrd-$(date +%Y%m%d-%H%M%S).tgz
SAVE=()
for f in "$UNITS/zigbee-rrd.service" "$UNITS/zigbee-rrd-web.service" \
         /etc/zigbee-rrd.env /etc/zigbee-rrd-web.env \
         /usr/local/lib/zigbee-rrd /usr/local/lib/zigbee-rrd-web /opt/zigbee-rrd \
         "$OLD_SNIPPET" $NGINX_FILES; do
    [ -e "$f" ] && SAVE+=("$f")
done
tar -czf "$BK" "${SAVE[@]}" 2>/dev/null
chmod 600 "$BK"
echo "   $BK:"; printf '     %s\n' "${SAVE[@]}"

echo "== stop old services"
systemctl disable --now zigbee-rrd-web.service zigbee-rrd.service 2>/dev/null || true

echo "== user/group zigbee-rrd -> mqtt-rrd"
if getent passwd zigbee-rrd >/dev/null; then
    usermod -l mqtt-rrd -d /var/lib/mqtt-rrd zigbee-rrd
fi
if getent group zigbee-rrd >/dev/null; then
    groupmod -n mqtt-rrd zigbee-rrd
fi
id mqtt-rrd

echo "== data /var/lib/zigbee-rrd -> /var/lib/mqtt-rrd"
if [ -e /var/lib/zigbee-rrd ]; then
    mv /var/lib/zigbee-rrd /var/lib/mqtt-rrd
fi
du -sh /var/lib/mqtt-rrd

echo "== config"
if [ -e /etc/zigbee-rrd.env ]; then
    mv /etc/zigbee-rrd.env /etc/mqtt-rrd.env
fi
chown root:mqtt-rrd /etc/mqtt-rrd.env
chmod 640 /etc/mqtt-rrd.env
if [ -e /etc/zigbee-rrd-web.env ]; then
    mv /etc/zigbee-rrd-web.env /etc/mqtt-rrd-web.env
elif [ ! -e /etc/mqtt-rrd-web.env ]; then
    { grep -E '^Environment=(LISTEN|PORT)=' "$UNITS/zigbee-rrd-web.service" 2>/dev/null || true; } |
        sed 's/^Environment=//' > /etc/mqtt-rrd-web.env
    chmod 644 /etc/mqtt-rrd-web.env
fi
echo "   /etc/mqtt-rrd-web.env: $(tr '\n' ' ' < /etc/mqtt-rrd-web.env)"

echo "== remove the old program and units"
rm -f "$UNITS/zigbee-rrd.service" "$UNITS/zigbee-rrd-web.service"
rm -rf /usr/local/lib/zigbee-rrd /usr/local/lib/zigbee-rrd-web /opt/zigbee-rrd
systemctl daemon-reload

if [ -e "$OLD_SNIPPET" ] || [ -n "$NGINX_FILES" ]; then
    echo "== nginx: /zigbee/ -> /mqtt/"
    install -m 644 "$SRC/nginx-mqtt-rrd.conf" "$NEW_SNIPPET"
    for f in $NGINX_FILES; do
        sed -i 's#snippets/zigbee-rrd\.conf#snippets/mqtt-rrd.conf#' "$f"
        echo "   include switched in $f"
    done
    rm -f "$OLD_SNIPPET"
    if ! nginx -t; then
        echo "nginx -t failed, restoring the nginx files" >&2
        rm -f "$NEW_SNIPPET"
        REL=()
        for f in "$OLD_SNIPPET" $NGINX_FILES; do REL+=("${f#/}"); done
        tar -C / -xzf "$BK" "${REL[@]}" 2>/dev/null || true
        false
    fi
    systemctl reload nginx
fi

echo "== install mqtt-rrd"
bash "$SRC/install.sh"
trap - ERR
echo
echo "migration done. Backup: $BK (undo: sudo bash $SRC/undo-migrate.sh)"
