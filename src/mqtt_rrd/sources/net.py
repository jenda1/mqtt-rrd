"""Network interface traffic from /sys/class/net/<iface>/statistics.

One device per interface, "net-<iface>" (the prefix is configurable):
    rx_mbps, tx_mbps   average throughput since the last read, Mbit/s
    rx_pps, tx_pps     packets per second
    errors             rx/tx errors + drops since the last read
    up                 operstate is "up" (interfaces without carrier
                       detection, e.g. wg0, report "unknown" and count as up)

Options: interfaces (list; default every interface except lo), prefix ("net-").
"""

import os
import time

from . import Source

SYS = "/sys/class/net"
COUNTERS = ("rx_bytes", "tx_bytes", "rx_packets", "tx_packets",
            "rx_errors", "tx_errors", "rx_dropped", "tx_dropped")


class Net(Source):
    def __init__(self, name, *, interfaces=None, prefix="net-", sys_dir=SYS):
        super().__init__(name)
        self.interfaces = list(interfaces) if interfaces else None
        self.prefix = prefix
        self.sys_dir = sys_dir
        self.prev = {}  # iface -> (time, counters)

    def _ifaces(self):
        if self.interfaces is not None:
            return self.interfaces
        return sorted(i for i in os.listdir(self.sys_dir) if i != "lo")

    def _read_file(self, iface, rel):
        with open(os.path.join(self.sys_dir, iface, rel)) as f:
            return f.read().strip()

    def read(self):
        out = {}
        now = time.monotonic()
        for iface in self._ifaces():
            try:
                cur = {c: int(self._read_file(iface, "statistics/" + c)) for c in COUNTERS}
                oper = self._read_file(iface, "operstate")
            except (OSError, ValueError):
                self.prev.pop(iface, None)  # gone (e.g. USB NIC unplugged)
                continue
            prev = self.prev.get(iface)
            self.prev[iface] = (now, cur)
            if prev is None:
                continue
            dt = now - prev[0]
            d = {c: cur[c] - prev[1][c] for c in COUNTERS}
            if dt <= 0 or any(v < 0 for v in d.values()):
                continue  # counters reset (interface recreated)
            out[self.prefix + iface] = {
                "rx_mbps": round(d["rx_bytes"] * 8 / dt / 1e6, 4),
                "tx_mbps": round(d["tx_bytes"] * 8 / dt / 1e6, 4),
                "rx_pps": round(d["rx_packets"] / dt, 2),
                "tx_pps": round(d["tx_packets"] / dt, 2),
                "errors": d["rx_errors"] + d["tx_errors"] + d["rx_dropped"] + d["tx_dropped"],
                "up": oper in ("up", "unknown"),
            }
        return out
