# mqtt-rrd

MQTT → RRD logger with a small read-only web interface.

* `mqtt-rrd` subscribes to one MQTT base topic (default `zigbee2mqtt`, `+`
  levels allowed) and stores every numeric field of every JSON object message
  `<topic>/<device>` in its own RRD file
  (`$RRD_DIR/[<site>/]<device>/<field>.rrd`, 1 min × 1 year + 1 h avg/min/max × 5 years).
  The message shape is the Zigbee2MQTT one, but anything publishing a flat
  JSON object per device is logged the same way.
* `mqtt-rrd-web` serves a page with uPlot graphs plus a JSON API
  (`/api/sensors`, `/api/data`) over those files. Subpages show a subset:
  `/mqtt/malina/` one host, `/mqtt/malina/system` one device,
  `/mqtt/malina/net` a group (`net-eth0`, `net-wg0`, ...), with breadcrumbs
  and links one level down. It uses relative URLs (plus a `<base>` the server
  adds on subpages), so it works behind a reverse proxy under a subpath.

* `mqtt-monitor` reads local inputs through pluggable **sources** and
  publishes them to MQTT in the same shape, so `mqtt-rrd` logs them like any
  sensor (see *Monitor* below).

`mqtt-rrd` and `mqtt-rrd-web` are configured from the environment (see the module docstrings in
`src/mqtt_rrd/`); command-line options override it, `--help` lists them.

Until 2026-12 the project was called **zigbee-rrd**; see *Migration* below.

## Monitor

`mqtt-monitor -c /etc/mqtt-monitor.toml` (example:
`deploy/mqtt-monitor.toml.example`) reads each configured source every
`interval` seconds and publishes `<topic>/<device>` (JSON object) plus
`<topic>/bridge/state` online/offline. The default topic is
`{hostname}/sensors`, e.g. `malina/sensors/net-eth0`, in line with how the
Zigbee2MQTT data appears on the master broker (`malina/zigbee2mqtt/...`). `--once` prints one
reading as JSON without MQTT, `--list-sources` lists the source types.

| type | devices / fields |
|---|---|
| `system` | `system`: `load`, `cpu_temp`, `mem_used` %, `disk_used` % |
| `net` | `net-<iface>`: `rx_mbps`, `tx_mbps`, `rx_pps`, `tx_pps`, `errors`, `up` |
| `pipower5` | `pipower5`: input/output/battery voltage (V) and current (A), `battery_level` %, `on_battery`, `input_plugged`, `charging` |
| `command` | whatever a command prints as a JSON object |

A new source is a class with `read() -> {device: {field: value}}` (see
`src/mqtt_rrd/sources/__init__.py`). Built-ins are registered as entry points
in the group `mqtt_rrd.sources`; another package can add its own the same way,
or the config can name a class directly (`type = "mymodule:MySource"`).
A failing source is logged once (and again when it recovers) and skipped; the
others keep running.

For the logger to store the monitor's data, its `MQTT_TOPIC` must include the
monitor's topic, e.g. on malina `MQTT_TOPIC=zigbee2mqtt malina/sensors` (several
base topics are separated by spaces or commas). The monitor's MQTT user needs
write access to `malina/sensors/#`, and the logger's user read access. The
bridge to gyarab forwards it unchanged (`topic malina/sensors/# out 1` in the
bridge config; gyarab's `malina` user may already write `malina/#`), and
gyarab's logger with `MQTT_TOPIC=+/zigbee2mqtt +/sensors` stores it as
`malina/<device>`, next to the Zigbee devices. A monitor on gyarab itself
publishes `gyarab/sensors/...` straight to its broker.

## Development

```shell
sudo apt install python3-rrdtool python3-paho-mqtt   # the rrdtool binding comes from Debian
uv venv --system-site-packages --python /usr/bin/python3
uv sync
uv run pytest
uv run mqtt-rrd-web --rrd-dir /path/to/rrd --port 8081
uv build           # dist/mqtt_rrd-<version>-py3-none-any.whl
```

The PyPI `rrdtool` binding (0.1.16) no longer builds on Python ≥ 3.13, so it
is not a declared dependency; it comes from `python3-rrdtool`.

## Deployment (Debian hosts gyarab and malina)

The wheel is installed into a venv at `/opt/mqtt-rrd` created with
`--system-site-packages`, so the dependencies come from apt
(`python3-paho-mqtt`, `python3-rrdtool`) and nothing is downloaded from PyPI.

```shell
deploy/deploy.sh gyarab          # or: malina; builds + copies to ~/mqtt-rrd-pkg/
ssh -p 44 10.13.0.1              # then on the host:
sudo bash ~/mqtt-rrd-pkg/install.sh
```

Alternatively, with a checkout of this repository on the host (and `uv` there):
`uv build && sudo bash deploy/install.sh` (or `deploy/migrate-from-zigbee-rrd.sh`);
the scripts take the newest wheel from next to themselves or from `../dist/`.

Host settings are kept outside the package and `install.sh` never overwrites them:

| file | content |
|---|---|
| `/etc/mqtt-monitor.toml` | monitor config; without it the monitor service stays disabled (`install.sh` puts an `.example` next to it) |
| `/etc/mqtt-monitor.env` | `MQTT_PASSWORD` of the monitor's MQTT user |
| `/etc/mqtt-rrd.env` (root:mqtt-rrd 640) | `MQTT_HOST`, `MQTT_USER`, `MQTT_PASSWORD`, `MQTT_TOPIC` (gyarab: `+/zigbee2mqtt`) |
| `/etc/mqtt-rrd-web.env` | `LISTEN`, `PORT` (gyarab: `LISTEN=127.0.0.1` behind nginx) |

On gyarab nginx includes `deploy/nginx-mqtt-rrd.conf` as
`/etc/nginx/snippets/mqtt-rrd.conf` (https://lanovi.ddns.net/mqtt/; the old
`/zigbee/` URL redirects there). `install.sh` only updates that snippet when it
already exists. `rollback.sh` removes the services; RRD data is never touched.

## Migration from zigbee-rrd

Hosts that still run the old zigbee-rrd scripts: copy the package with
`deploy/deploy.sh <host>`, then on the host

```shell
sudo bash ~/mqtt-rrd-pkg/migrate-from-zigbee-rrd.sh
```

It backs up everything it replaces to `/root/zigbee-rrd-before-mqtt-rrd-*.tgz`,
stops the old services, renames the user/group (same uid/gid), moves
`/var/lib/zigbee-rrd` → `/var/lib/mqtt-rrd` and `/etc/zigbee-rrd.env` →
`/etc/mqtt-rrd.env`, takes LISTEN/PORT from the old web unit into
`/etc/mqtt-rrd-web.env`, removes the old program and units, switches nginx to
the new snippet (`/zigbee/` → `/mqtt/`, with a redirect from the old URL) and
runs `install.sh`. `undo-migrate.sh` puts the old zigbee-rrd back from that
backup (the data collected meanwhile is kept).
