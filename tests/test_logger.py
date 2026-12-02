import json
import types

import rrdtool

from zigbee_rrd import logger


def msg(topic, payload):
    return types.SimpleNamespace(topic=topic, payload=json.dumps(payload).encode())


def test_safe_name():
    assert logger.safe_name("Living room/1") == "Living_room_1"
    assert logger.safe_name("..") == "_"


def test_extract_skips_settings():
    got = dict(logger.extract({
        "temperature": 21.5, "humidity": 40, "state": "ON", "child_lock": False,
        "temperature_calibration": 0.3, "last_seen": 123, "battery_state": "low",
    }))
    assert got == {"temperature": 21.5, "humidity": 40.0, "state": 1.0, "child_lock": 0.0}


def test_split_topic_plain():
    logger.set_topic("zigbee2mqtt")
    assert logger.split_topic("zigbee2mqtt/loznice") == ([], "loznice")
    assert logger.split_topic("other/loznice") is None
    assert logger.split_topic("zigbee2mqtt") is None


def test_split_topic_wildcard():
    logger.set_topic("+/zigbee2mqtt/")
    assert logger.split_topic("malina/zigbee2mqtt/loznice") == (["malina"], "loznice")
    assert logger.split_topic("malina/other/loznice") is None


def test_on_message_writes_rrd(tmp_path, monkeypatch):
    monkeypatch.setattr(logger, "RRD_DIR", str(tmp_path))
    monkeypatch.setattr(logger, "state", {})
    logger.set_topic("+/zigbee2mqtt")
    logger.on_message(None, None, msg("malina/zigbee2mqtt/loznice", {"temperature": 21.5}))
    logger.on_message(None, None, msg("malina/zigbee2mqtt/loznice/set", {"state": "ON"}))
    logger.on_message(None, None, msg("malina/zigbee2mqtt/bridge/info", {"x": 1}))
    files = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*.rrd"))
    assert files == ["malina/loznice/temperature.rrd"]
    lu = rrdtool.lastupdate(str(tmp_path / files[0]))
    assert lu["ds"]["value"] == 21.5


def test_cli_overrides(monkeypatch):
    monkeypatch.delenv("MQTT_PASSWORD", raising=False)
    args = logger.parse_args(["--topic", "+/zigbee2mqtt", "--rrd-dir", "/x"])
    assert args.topic == "+/zigbee2mqtt" and args.rrd_dir == "/x"
