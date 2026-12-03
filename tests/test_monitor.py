import json
import sys
import threading

import paho.mqtt.client as mqtt
import pytest

from mqtt_rrd import logger, monitor, sources
from mqtt_rrd.sources.command import Command
from mqtt_rrd.sources.net import Net
from mqtt_rrd.sources.pipower5 import decode
from mqtt_rrd.sources.system import System


def test_builtin_sources_registered():
    assert {"net", "system", "pipower5", "command"} <= set(sources.available())
    assert sources.load("net") is Net
    assert sources.load("mqtt_rrd.sources.system:System") is System
    with pytest.raises(LookupError):
        sources.load("nope")


def write_iface(root, name, rx, tx, oper="up"):
    st = root / name / "statistics"
    st.mkdir(parents=True, exist_ok=True)
    vals = dict(rx_bytes=rx, tx_bytes=tx, rx_packets=rx // 1000, tx_packets=tx // 1000,
                rx_errors=0, tx_errors=1, rx_dropped=0, tx_dropped=0)
    for k, v in vals.items():
        (st / k).write_text(f"{v}\n")
    (root / name / "operstate").write_text(oper + "\n")


def test_net_rates(tmp_path, monkeypatch):
    write_iface(tmp_path, "lo", 0, 0)
    write_iface(tmp_path, "eth0", 1_000_000, 2_000_000)
    clock = iter([100.0, 110.0])
    monkeypatch.setattr("mqtt_rrd.sources.net.time.monotonic", lambda: next(clock))
    src = Net("net", sys_dir=str(tmp_path))
    assert src.read() == {}  # the first sample only primes the counters
    write_iface(tmp_path, "eth0", 1_000_000 + 12_500_000, 2_000_000, oper="down")
    got = src.read()
    assert list(got) == ["net-eth0"]
    p = got["net-eth0"]
    assert p["rx_mbps"] == 10.0 and p["tx_mbps"] == 0.0
    assert p["rx_pps"] == 1250.0 and p["errors"] == 0 and p["up"] is False


def test_net_counter_reset_and_missing_iface(tmp_path, monkeypatch):
    write_iface(tmp_path, "wg0", 5000, 5000, oper="unknown")
    clock = iter([0.0, 60.0])
    monkeypatch.setattr("mqtt_rrd.sources.net.time.monotonic", lambda: next(clock))
    src = Net("net", interfaces=["wg0", "missing0"], sys_dir=str(tmp_path))
    src.read()
    write_iface(tmp_path, "wg0", 10, 10, oper="unknown")
    assert src.read() == {}


def test_system(tmp_path):
    (tmp_path / "meminfo").write_text("MemTotal: 1000 kB\nMemFree: 100 kB\nMemAvailable: 250 kB\n")
    (tmp_path / "temp").write_text("48312\n")
    p = System("system", meminfo=str(tmp_path / "meminfo"),
               thermal_zone=str(tmp_path / "temp")).read()["system"]
    assert p["mem_used"] == 75.0 and p["cpu_temp"] == 48.3
    assert 0 <= p["disk_used"] <= 100 and "load" in p
    two = System("host", disks=["/", str(tmp_path)], thermal_zone="/nonexistent",
                 meminfo=str(tmp_path / "meminfo")).read()["host"]
    assert "disk_used_root" in two and "cpu_temp" not in two


def test_pipower5_decode():
    # values as printed by `pipower5d status` on malina
    b = bytearray(21)
    for i, v in ((0, 14893), (2, 564), (4, 5262), (6, 580), (8, 8264), (10, 65536 - 484)):
        b[i], b[i + 1] = v & 0xFF, v >> 8
    b[12], b[15], b[16], b[18] = 94, 0, 1, 1
    p = decode(bytes(b))
    assert p["input_voltage"] == 14.893 and p["battery_voltage"] == 8.264
    assert p["battery_current"] == -0.484 and p["battery_level"] == 94
    assert p["on_battery"] is False and p["input_plugged"] is True and p["charging"] is True


def test_command_flat_and_multi():
    flat = Command("boiler", command=[sys.executable, "-c", 'print(\'{"temp": 55}\')'])
    assert flat.read() == {"boiler": {"temp": 55}}
    multi = Command("x", command=[sys.executable, "-c",
                                  'print(\'{"a": {"v": 1}, "b": {"v": 2}}\')'])
    assert multi.read() == {"a": {"v": 1}, "b": {"v": 2}}
    bad = Command("x", command=f"{sys.executable} -c 'import sys; sys.exit(3)'")
    with pytest.raises(RuntimeError):
        bad.read()


def test_build_sources_errors():
    with pytest.raises(monitor.ConfigError, match="no"):
        monitor.build_sources({})
    with pytest.raises(monitor.ConfigError, match="unknown source type"):
        monitor.build_sources({"sources": {"foo": {}}})
    with pytest.raises(monitor.ConfigError, match="sources.system"):
        monitor.build_sources({"sources": {"system": {"bogus_option": 1}}})
    srcs = monitor.build_sources({"interval": 30, "sources": {
        "system": {}, "pv": {"type": "command", "command": "true", "interval": 300}}})
    assert [(s.name, i) for s, i in srcs] == [("system", 30.0), ("pv", 300.0)]


class Broken(sources.Source):
    def read(self):
        raise OSError("i2c gone")


def test_broken_source_logged_once(caplog):
    caplog.set_level("INFO")
    src = Broken("x")
    for _ in range(3):
        assert monitor.read_source(src) == {}
    assert sum("i2c gone" in r.message for r in caplog.records) == 1
    src.read = lambda: {"d": {"v": 1}}
    assert monitor.read_source(src) == {"d": {"v": 1}}
    assert "OK again" in caplog.records[-1].message


class FakeClient:
    instances = []

    def __init__(self, *a, client_id=None, **kw):
        self.published, self.will = [], None
        FakeClient.instances.append(self)

    def username_pw_set(self, u, p): self.auth = (u, p)
    def will_set(self, topic, payload, qos, retain): self.will = (topic, payload)
    def reconnect_delay_set(self, *a): pass
    def connect_async(self, *a, **kw): pass
    def loop_start(self): pass
    def loop_stop(self): pass
    def disconnect(self): pass

    def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, payload))
        return type("R", (), {"wait_for_publish": lambda self, t=None: None})()


class Const(sources.Source):
    def read(self):
        return {"dev": {"x": 1}}


def test_expand_topic(monkeypatch):
    monkeypatch.setattr(monitor.socket, "gethostname", lambda: "malina.lan")
    assert monitor.expand_topic(monitor.DEFAULT_TOPIC) == "malina/sensors"
    assert monitor.expand_topic("/home/{hostname}/x/") == "home/malina/x"


def test_default_topic(monkeypatch):
    monkeypatch.setattr(mqtt, "Client", FakeClient)
    monkeypatch.setattr(monitor.socket, "gethostname", lambda: "malina")
    stop = threading.Event()
    stop.set()
    monitor.run([(Const("c"), 60.0)], {}, stop)
    assert FakeClient.instances[-1].will == ("malina/sensors/bridge/state", "offline")


def test_run_publishes(monkeypatch):
    monkeypatch.setattr(mqtt, "Client", FakeClient)
    monkeypatch.setenv("MQTT_PASSWORD", "pw")
    stop = threading.Event()

    class StopAfterRead(Const):  # one round, then stop (no race with the loop)
        def read(self):
            stop.set()
            return super().read()

    monitor.run([(StopAfterRead("c"), 60.0)], {"user": "sensors", "topic": "sensors/"}, stop)
    c = FakeClient.instances[-1]
    assert c.auth == ("sensors", "pw") and c.will == ("sensors/bridge/state", "offline")
    assert ("sensors/dev", '{"x":1}') in c.published
    assert c.published[-1] == ("sensors/bridge/state", "offline")


def test_once_cli(tmp_path, capsys):
    script = tmp_path / "boiler.py"
    script.write_text('print(\'{"temp": 55}\')')
    cfg = tmp_path / "m.toml"
    cfg.write_text(f'[sources.boiler]\ntype = "command"\n'
                   f'command = ["{sys.executable}", "{script}"]\n')
    monitor.main(["-c", str(cfg), "--once"])
    assert json.loads(capsys.readouterr().out) == {"boiler": {"temp": 55}}


def test_example_config_is_valid(tmp_path):
    cfg = monitor.load_config("deploy/mqtt-monitor.toml.example")
    names = [s.name for s, _ in monitor.build_sources(cfg)]
    assert names[:3] == ["system", "net", "pipower5"]


def test_logger_several_topics():
    logger.set_topic("zigbee2mqtt malina/sensors")
    assert logger.split_topic("malina/sensors/system") == ([], "system")
    assert logger.split_topic("zigbee2mqtt/loznice") == ([], "loznice")
    logger.set_topic("+/zigbee2mqtt, +/sensors")
    assert logger.split_topic("malina/sensors/net-eth0") == (["malina"], "net-eth0")
    assert logger.split_topic("malina/zigbee2mqtt/loznice") == (["malina"], "loznice")
    assert logger.split_topic("malina/other/x") is None
    logger.set_topic("zigbee2mqtt")
