"""Basic host health as one device (default name: the instance name, "system").

    load        1-minute load average
    cpu_temp    °C, first thermal zone (missing on hosts without one)
    mem_used    % of RAM in use (MemTotal - MemAvailable)
    disk_used   % of the root filesystem; with several `disks`, one field
                per mount point: disk_used_<name> ("/" -> root, "/var/lib" -> var_lib)

Options: device (name), disks (list of mount points, default ["/"]),
thermal_zone (path, default /sys/class/thermal/thermal_zone0/temp).
"""

import os

from . import Source

THERMAL = "/sys/class/thermal/thermal_zone0/temp"


def disk_field(mount, single):
    if single:
        return "disk_used"
    name = mount.strip("/").replace("/", "_") or "root"
    return "disk_used_" + name


class System(Source):
    def __init__(self, name, *, device=None, disks=("/",), thermal_zone=THERMAL,
                 meminfo="/proc/meminfo"):
        super().__init__(name)
        self.device = device or name
        self.disks = list(disks)
        self.thermal_zone = thermal_zone
        self.meminfo = meminfo

    def read(self):
        p = {"load": round(os.getloadavg()[0], 2)}
        try:
            with open(self.thermal_zone) as f:
                p["cpu_temp"] = round(int(f.read()) / 1000, 1)
        except (OSError, ValueError):
            pass
        mem = {}
        with open(self.meminfo) as f:
            for line in f:
                k, _, v = line.partition(":")
                if v.split():
                    mem[k] = int(v.split()[0])
        if mem.get("MemTotal"):
            p["mem_used"] = round(100 * (1 - mem["MemAvailable"] / mem["MemTotal"]), 1)
        for mount in self.disks:
            st = os.statvfs(mount)
            used = (st.f_blocks - st.f_bfree) * st.f_frsize
            avail = st.f_bavail * st.f_frsize  # like df: what non-root users can reach
            if used + avail:
                p[disk_field(mount, len(self.disks) == 1)] = round(100 * used / (used + avail), 1)
        return {self.device: p}
