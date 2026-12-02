"""Pluggable data sources for mqtt-monitor.

A source is a class with this shape (subclassing Source is optional):

    class MySource(Source):
        def __init__(self, name, *, some_option=1):   # options from the config
            super().__init__(name)
        def read(self):
            return {"my-device": {"field": 1.5, "flag": True}}

read() is called every `interval` seconds and returns {device: payload}. Each
payload is published as JSON to <topic>/<device>, the same shape Zigbee2MQTT
uses, so mqtt-rrd stores every numeric / boolean / "ON"/"OFF" field in
<device>/<field>.rrd. Returning {} skips a round (e.g. while a rate source
collects its first sample). Raising an exception logs it and skips the round.

Sources are found by type name: the built-ins below, any installed package
that registers an entry point in the group "mqtt_rrd.sources", or a
"module:Class" path (for a local plugin that is not packaged).
"""

import importlib
from importlib.metadata import entry_points

GROUP = "mqtt_rrd.sources"


class Source:
    """Base class for sources; `name` is the instance name from the config."""

    def __init__(self, name):
        self.name = name

    def read(self):
        raise NotImplementedError

    def close(self):
        pass


def available():
    """{type name: entry point} for every registered source type."""
    return {ep.name: ep for ep in entry_points(group=GROUP)}


def load(type_name):
    """Return the source class for a type name or a "module:Class" path."""
    if ":" in type_name:
        mod, _, attr = type_name.partition(":")
        return getattr(importlib.import_module(mod), attr)
    eps = available()
    if type_name not in eps:
        raise LookupError(f"unknown source type {type_name!r} "
                          f"(available: {', '.join(sorted(eps)) or 'none'})")
    return eps[type_name].load()
