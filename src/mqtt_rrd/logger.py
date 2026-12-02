"""MQTT -> RRD logger (mqtt-rrd).

Subscribes to <MQTT_TOPIC>/# (default zigbee2mqtt/#) and stores every numeric
field of every JSON object message in its own RRD file. Messages follow the
Zigbee2MQTT convention, <topic>/<device> with a flat JSON object, so anything
that publishes the same shape is logged too:

    $RRD_DIR/<device>/<field>.rrd      (one DS called "value", GAUGE)

MQTT_TOPIC may contain "+" levels, e.g. "+/zigbee2mqtt" on a master broker
that bridges several sites (malina/zigbee2mqtt/...). The levels matched by
"+" become leading directories: $RRD_DIR/<site>/<device>/<field>.rrd.
Several base topics are separated by spaces or commas, e.g.
"zigbee2mqtt malina/sensors" to also store what mqtt-monitor publishes; devices
of all base topics share one directory level, so their names should differ.

Sensors (e.g. Zigbee) report irregularly (on change, or roughly hourly), so the last
value of each field is held and written again every minute ("sample and
hold"). Holding stops after HOLD_SECONDS without a new message, so a dead or
unplugged sensor shows up as a gap instead of a flat line forever.
Settings such as *_calibration are not stored.

RRA layout (step 60 s):
    1-minute AVERAGE           kept 1 year  (525600 rows)
    1-hour AVERAGE, MIN, MAX   kept 5 years (43800 rows)
At 1-minute resolution there is a single sample per step, so MIN/MAX would
just duplicate AVERAGE; they only make sense on the hourly archive.
About 5.3 MB per file, preallocated, it never grows.

Config via environment (command-line options override all but the password):
    MQTT_HOST (localhost), MQTT_PORT (1883), MQTT_USER (reader),
    MQTT_PASSWORD (required), MQTT_TOPIC (zigbee2mqtt), RRD_DIR
    (/var/lib/mqtt-rrd), HOLD_SECONDS (7200)
"""

import argparse
import json
import logging
import os
import re
import signal
import sys
import threading
import time

import paho.mqtt.client as mqtt
import rrdtool

from . import __version__

STEP = 60
HEARTBEAT = 180  # >2 steps: if this logger stops, the RRD shows a gap
RRAS = [
    "RRA:AVERAGE:0.5:1:525600",   # 1 min  x 1 year
    "RRA:AVERAGE:0.5:60:43800",   # 1 hour x 5 years
    "RRA:MIN:0.5:60:43800",
    "RRA:MAX:0.5:60:43800",
]
# Numeric-looking fields that are not measurements.
SKIP_FIELDS = {"last_seen", "update_available", "elapsed", "countdown"}
ONOFF = {"ON": 1.0, "OFF": 0.0}

MQTT_HOST = os.environ.get("MQTT_HOST", "localhost")
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
MQTT_USER = os.environ.get("MQTT_USER", "reader")
MQTT_PASSWORD = os.environ.get("MQTT_PASSWORD")
BASE_TOPICS = []   # set by set_topic()
BASE_LEVELS = []
RRD_DIR = os.environ.get("RRD_DIR", "/var/lib/mqtt-rrd")
HOLD_SECONDS = int(os.environ.get("HOLD_SECONDS", "7200"))

log = logging.getLogger("mqtt-rrd")
lock = threading.Lock()
# path -> [value, time of last MQTT message, time of last RRD write]
state = {}


def skip_field(key):
    # *_calibration are device settings (offsets), not measurements.
    return key in SKIP_FIELDS or key.endswith("_calibration")


def safe_name(s):
    s = re.sub(r"[^A-Za-z0-9_.-]+", "_", s).strip("._")
    return s or "_"


def rrd_path(prefix, device, field):
    return os.path.join(RRD_DIR, *(safe_name(p) for p in prefix),
                        safe_name(device), safe_name(field) + ".rrd")


def split_topic(topic):
    """Match topic against the base topics; return (wildcard levels, rest) or None."""
    levels = topic.split("/")
    for base in BASE_LEVELS:
        if len(levels) <= len(base):
            continue
        prefix = []
        for want, got in zip(base, levels):
            if want == "+":
                prefix.append(got)
            elif want != got:
                break
        else:
            return prefix, "/".join(levels[len(base):])
    return None


def ensure_rrd(path):
    if os.path.exists(path):
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    rrdtool.create(path, "--step", str(STEP), "--start", str(int(time.time()) - STEP),
                   "--no-overwrite", f"DS:value:GAUGE:{HEARTBEAT}:U:U", *RRAS)
    log.info("created %s", path)


def last_update(path):
    try:
        return rrdtool.last(path)
    except rrdtool.OperationalError:
        return 0


def write(path, entry, now):
    ts = int(now)
    # rrdtool needs strictly increasing timestamps. entry[2] starts at the
    # file's own last update, so after a reboot with the clock still behind
    # (no RTC, NTP not synced yet) writes are skipped quietly until the
    # clock passes it, instead of failing every minute.
    if ts <= entry[2]:
        return
    try:
        rrdtool.update(path, f"{ts}:{entry[0]}")
        entry[2] = ts
    except rrdtool.OperationalError as e:
        log.warning("update %s failed: %s", path, e)
        entry[2] = max(entry[2], last_update(path))


def extract(payload):
    """Yield (field, float) for every numeric field of a Z2M JSON message."""
    for key, val in payload.items():
        if skip_field(key):
            continue
        if isinstance(val, bool):
            yield key, float(val)
        elif isinstance(val, (int, float)):
            yield key, float(val)
        elif isinstance(val, str) and val in ONOFF:
            yield key, ONOFF[val]


def on_connect(client, userdata, flags, reason_code, properties):
    if reason_code.is_failure:
        log.error("MQTT connect failed: %s", reason_code)
        return
    log.info("connected to %s:%d", MQTT_HOST, MQTT_PORT)
    for base in BASE_TOPICS:
        client.subscribe(base + "/#")


def on_message(client, userdata, msg):
    m = split_topic(msg.topic)
    if m is None:
        return
    prefix, rest = m
    if not rest or rest.startswith("bridge/") or rest == "bridge":
        return
    if rest.rsplit("/", 1)[-1] in ("set", "get", "availability"):
        return
    try:
        payload = json.loads(msg.payload)
    except ValueError:
        return
    if not isinstance(payload, dict):
        return
    now = time.time()
    with lock:
        for field, value in extract(payload):
            path = rrd_path(prefix, rest, field)
            entry = state.get(path)
            if entry is None:
                try:
                    ensure_rrd(path)
                except (OSError, rrdtool.OperationalError) as e:
                    log.error("create %s failed: %s", path, e)
                    continue
                entry = state[path] = [value, now, last_update(path)]
            entry[0], entry[1] = value, now
            write(path, entry, now)


def set_topic(topic):
    """Set the base topic(s) from a space/comma separated string."""
    global BASE_TOPICS, BASE_LEVELS
    BASE_TOPICS = [t.strip("/") for t in re.split(r"[\s,]+", topic) if t.strip("/")]
    BASE_LEVELS = [t.split("/") for t in BASE_TOPICS]


set_topic(os.environ.get("MQTT_TOPIC", "zigbee2mqtt"))


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        prog="mqtt-rrd",
        description="Log Zigbee2MQTT sensor values into RRD files. "
                    "Defaults come from the environment; MQTT_PASSWORD must be set there.")
    p.add_argument("--mqtt-host", default=MQTT_HOST)
    p.add_argument("--mqtt-port", type=int, default=MQTT_PORT)
    p.add_argument("--mqtt-user", default=MQTT_USER)
    p.add_argument("--topic", default=" ".join(BASE_TOPICS),
                   help='base topic(s), space/comma separated, "+" levels allowed '
                        '(default: %(default)s)')
    p.add_argument("--rrd-dir", default=RRD_DIR, help="(default: %(default)s)")
    p.add_argument("--hold-seconds", type=int, default=HOLD_SECONDS,
                   help="(default: %(default)s)")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p.parse_args(argv)


def main(argv=None):
    global MQTT_HOST, MQTT_PORT, MQTT_USER, RRD_DIR, HOLD_SECONDS
    args = parse_args(argv)
    MQTT_HOST, MQTT_PORT, MQTT_USER = args.mqtt_host, args.mqtt_port, args.mqtt_user
    RRD_DIR, HOLD_SECONDS = args.rrd_dir, args.hold_seconds
    set_topic(args.topic)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s",
                        stream=sys.stdout)
    if not MQTT_PASSWORD:
        sys.exit("MQTT_PASSWORD is not set")
    os.makedirs(RRD_DIR, exist_ok=True)

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *a: stop.set())
    signal.signal(signal.SIGINT, lambda *a: stop.set())

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="mqtt-rrd")
    client.username_pw_set(MQTT_USER, MQTT_PASSWORD)
    client.on_connect = on_connect
    client.on_message = on_message
    client.reconnect_delay_set(1, 60)
    client.connect_async(MQTT_HOST, MQTT_PORT, keepalive=60)
    client.loop_start()

    # Sample and hold: rewrite the last value of every live field each minute.
    while not stop.wait(STEP - time.time() % STEP + 1):
        now = time.time()
        with lock:
            for path, entry in state.items():
                if now - entry[1] <= HOLD_SECONDS:
                    write(path, entry, now)

    client.loop_stop()
    client.disconnect()
    log.info("stopped")


if __name__ == "__main__":
    main()
