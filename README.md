# zigbee-rrd

Zigbee2MQTT → RRD logger with a small read-only web interface.

* `zigbee-rrd` subscribes to Zigbee2MQTT on an MQTT broker and stores every
  numeric field of every device in its own RRD file
  (`$RRD_DIR/[<site>/]<device>/<field>.rrd`, 1 min × 1 year + 1 h avg/min/max × 5 years).
* `zigbee-rrd-web` serves a page with uPlot graphs plus a JSON API
  (`/api/sensors`, `/api/data`) over those files. It uses relative URLs, so it
  also works behind a reverse proxy under a subpath (`/zigbee/`).

Both are configured from the environment (see the module docstrings in
`src/zigbee_rrd/`); command-line options override it, `--help` lists them.

## Development

```shell
sudo apt install python3-rrdtool python3-paho-mqtt   # the rrdtool binding comes from Debian
uv venv --system-site-packages --python /usr/bin/python3
uv sync
uv run pytest
uv run zigbee-rrd-web --rrd-dir /path/to/rrd --port 8081
uv build           # dist/zigbee_rrd-<version>-py3-none-any.whl
```

## Deployment (Debian hosts gyarab and malina)

The wheel is installed into a venv at `/opt/zigbee-rrd` created with
`--system-site-packages`, so the dependencies come from apt
(`python3-paho-mqtt`, `python3-rrdtool`) and nothing is downloaded from PyPI.

```shell
deploy/deploy.sh gyarab          # or: malina; builds + copies to ~/zigbee-rrd-pkg/
ssh -p 44 10.13.0.1              # then on the host:
sudo bash ~/zigbee-rrd-pkg/install.sh
```

Host settings are kept outside the package and `install.sh` never overwrites them:

| file | content |
|---|---|
| `/etc/zigbee-rrd.env` (root:zigbee-rrd 640) | `MQTT_HOST`, `MQTT_USER`, `MQTT_PASSWORD`, `MQTT_TOPIC` (gyarab: `+/zigbee2mqtt`) |
| `/etc/zigbee-rrd-web.env` | `LISTEN`, `PORT` (gyarab: `LISTEN=127.0.0.1` behind nginx) |

On gyarab nginx includes `deploy/nginx-zigbee.conf` as
`/etc/nginx/snippets/zigbee-rrd.conf` (https://lanovi.ddns.net/zigbee/);
`install.sh` only updates that snippet when it already exists.

`rollback.sh` goes back to the previous script install (backed up by the first
`install.sh` run to `/root/zigbee-rrd-legacy-*.tgz`); `rollback.sh --remove`
removes the services. RRD data is never touched.
