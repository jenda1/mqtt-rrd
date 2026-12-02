"""mqtt-monitor: read pluggable sources and publish them to MQTT.

Every source returns {device: {field: value}}; each device is published as a
JSON object to <topic>/<device>, the same shape Zigbee2MQTT uses, so the
mqtt-rrd logger stores it like any Zigbee sensor once its MQTT_TOPIC
includes the monitor's topic. Like Zigbee2MQTT's data reaching the master
broker as <site>/zigbee2mqtt/..., the default topic is <hostname>/sensors
(e.g. malina/sensors/net-eth0), so on malina MQTT_TOPIC="zigbee2mqtt
malina/sensors" and on a master broker "+/zigbee2mqtt +/sensors" store the
monitor's devices next to the Zigbee ones (malina/net-eth0, malina/loznice).
Availability goes to <topic>/bridge/state ("online"/"offline", retained),
which the logger ignores.

Config file (TOML, default /etc/mqtt-monitor.toml):

    interval = 60               # default seconds between reads

    [mqtt]
    host = "localhost"          # port = 1883
    user = "monitor"            # password: env MQTT_PASSWORD or password_file
    topic = "{hostname}/sensors"  # the default; {hostname} = short host name

    [sources.system]            # instance name; type defaults to the name
    [sources.net]
    interfaces = ["eth0", "br-lan", "wg0"]
    [sources.pipower5]
    interval = 30
    [sources.boiler]
    type = "command"            # or "package.module:Class" for a local plugin
    command = ["/usr/local/bin/boiler-status", "--json"]

`mqtt-monitor --once` reads every source once (twice for rate sources)
and prints the result as JSON instead of publishing; no MQTT needed.
"""

import argparse
import json
import logging
import os
import signal
import socket
import sys
import threading
import time
import tomllib

from . import __version__, sources

DEFAULT_CONFIG = "/etc/mqtt-monitor.toml"
log = logging.getLogger("mqtt-monitor")


class ConfigError(Exception):
    pass


def load_config(path):
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"{path}: {e}") from e


def build_sources(cfg):
    """[(source, interval)] from the [sources.*] tables."""
    default_interval = float(cfg.get("interval", 60))
    out = []
    for name, opts in (cfg.get("sources") or {}).items():
        if not isinstance(opts, dict):
            raise ConfigError(f"sources.{name} must be a table")
        opts = dict(opts)
        type_name = opts.pop("type", name)
        interval = float(opts.pop("interval", default_interval))
        if interval < 1:
            raise ConfigError(f"sources.{name}: interval must be >= 1 s")
        try:
            cls = sources.load(type_name)
            out.append((cls(name, **opts), interval))
        except (LookupError, ImportError, AttributeError, TypeError, ValueError) as e:
            raise ConfigError(f"sources.{name}: {e}") from e
    if not out:
        raise ConfigError("no [sources.*] configured")
    return out


_last_error = {}  # source name -> last error text (logged once, not every round)


def read_source(src):
    """Call src.read(); return {} on failure. A failure is logged when it starts
    or changes and once more when the source recovers, not on every round."""
    try:
        data = src.read()
    except Exception as e:  # a broken source must not stop the others
        msg = f"{type(e).__name__}: {e}"
        if _last_error.get(src.name) != msg:
            log.warning("source %s: %s (repeats are not logged)", src.name, msg)
            _last_error[src.name] = msg
        return {}
    if _last_error.pop(src.name, None) is not None:
        log.info("source %s: OK again", src.name)
    if not isinstance(data, dict):
        log.warning("source %s: read() returned %s, not a dict", src.name, type(data).__name__)
        return {}
    return {dev: p for dev, p in data.items() if isinstance(p, dict) and p}


def run_once(srcs, settle=1.0):
    """Read every source; sources that need two samples get a second read."""
    result = {}
    for src, _ in srcs:
        data = read_source(src)
        if not data:
            time.sleep(settle)
            data = read_source(src)
        result.update(data)
    return result


DEFAULT_TOPIC = "{hostname}/sensors"


def expand_topic(topic):
    """Base topic with {hostname} replaced by the short host name, no edge slashes."""
    host = socket.gethostname().split(".")[0]
    return topic.replace("{hostname}", host).strip("/")


def mqtt_password(mcfg):
    pw = os.environ.get("MQTT_PASSWORD")
    if pw:
        return pw
    if "password_file" in mcfg:
        with open(mcfg["password_file"]) as f:
            return f.read().strip()
    return mcfg.get("password")


def run(srcs, mcfg, stop):
    import paho.mqtt.client as mqtt

    host, port = mcfg.get("host", "localhost"), int(mcfg.get("port", 1883))
    topic = expand_topic(mcfg.get("topic", DEFAULT_TOPIC))
    state_topic = topic + "/bridge/state"

    def on_connect(client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            log.error("MQTT connect failed: %s", reason_code)
            return
        log.info("connected to %s:%d, publishing to %s/<device>", host, port, topic)
        client.publish(state_topic, "online", qos=1, retain=True)

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id=mcfg.get("client_id", f"mqtt-monitor-{os.uname().nodename}"))
    user = mcfg.get("user")
    if user:
        client.username_pw_set(user, mqtt_password(mcfg))
    client.will_set(state_topic, "offline", qos=1, retain=True)
    client.on_connect = on_connect
    client.reconnect_delay_set(1, 60)
    client.connect_async(host, port, keepalive=60)
    client.loop_start()

    due = [time.monotonic()] * len(srcs)
    while not stop.is_set():
        now = time.monotonic()
        for i, (src, interval) in enumerate(srcs):
            if now < due[i]:
                continue
            # keep a fixed rhythm, but never try to catch up missed rounds
            due[i] = max(due[i] + interval, now)
            for dev, payload in read_source(src).items():
                client.publish(f"{topic}/{dev}", json.dumps(payload, separators=(",", ":")))
        stop.wait(max(0.0, min(due) - time.monotonic()))

    client.publish(state_topic, "offline", qos=1, retain=True).wait_for_publish(2)
    client.loop_stop()
    client.disconnect()


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="mqtt-monitor",
                                description="Publish readings of pluggable sources to MQTT.")
    p.add_argument("-c", "--config", default=os.environ.get("MONITOR_CONFIG", DEFAULT_CONFIG),
                   help="TOML config (default: %(default)s)")
    p.add_argument("--once", action="store_true",
                   help="read all sources once, print JSON, do not publish")
    p.add_argument("--list-sources", action="store_true", help="list available source types")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s",
                        stream=sys.stderr if args.once else sys.stdout)
    if args.list_sources:
        for name, ep in sorted(sources.available().items()):
            print(f"{name:12} {ep.value}")
        return
    try:
        cfg = load_config(args.config)
        srcs = build_sources(cfg)
    except ConfigError as e:
        sys.exit(f"config error: {e}")
    try:
        if args.once:
            json.dump(run_once(srcs), sys.stdout, indent=2)
            print()
            return
        stop = threading.Event()
        signal.signal(signal.SIGTERM, lambda *a: stop.set())
        signal.signal(signal.SIGINT, lambda *a: stop.set())
        log.info("sources: %s", ", ".join(f"{s.name} ({s.__class__.__name__}, {i:g} s)"
                                          for s, i in srcs))
        run(srcs, cfg.get("mqtt") or {}, stop)
        log.info("stopped")
    finally:
        for s, _ in srcs:
            s.close()


if __name__ == "__main__":
    main()
