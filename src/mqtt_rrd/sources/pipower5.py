"""SunFounder PiPower 5 HAT status over I2C (MCU at 0x5C).

Fields (device: the instance name, "pipower5"):
    input_voltage, input_current, output_voltage, output_current,
    battery_voltage (V), battery_current (A, negative = discharging),
    battery_level (%), on_battery, input_plugged, charging (booleans)

Needs read/write access to /dev/i2c-N (group i2c) and the pipower5-i2c
overlay. Options: device, bus (number; default: the RP1 I2C1 bus on GPIO2/3,
found through device tree), address (0x5C).
Register map as in pipower5d (the HAT's own shutdown daemon), which keeps
running independently; reads from both are fine.
"""

import ctypes
import fcntl
import glob
import os

from . import Source

I2C_RDWR, I2C_M_RD = 0x0707, 0x0001
RP1_I2C1 = "i2c@40074000"


class _Msg(ctypes.Structure):
    _fields_ = [("addr", ctypes.c_uint16), ("flags", ctypes.c_uint16),
                ("len", ctypes.c_uint16), ("buf", ctypes.c_void_p)]


class _RdwrData(ctypes.Structure):
    _fields_ = [("msgs", ctypes.POINTER(_Msg)), ("nmsgs", ctypes.c_uint32)]


def i2c_read(fd, addr, reg, n):
    """Write the register number, read n bytes (one I2C_RDWR transaction)."""
    w = ctypes.create_string_buffer(bytes([reg]), 1)
    r = ctypes.create_string_buffer(n)
    msgs = (_Msg * 2)(_Msg(addr, 0, 1, ctypes.addressof(w)),
                      _Msg(addr, I2C_M_RD, n, ctypes.addressof(r)))
    fcntl.ioctl(fd, I2C_RDWR, _RdwrData(msgs, 2))
    return r.raw[:n]


def find_bus():
    for d in glob.glob("/sys/bus/i2c/devices/i2c-*"):
        try:
            if os.path.realpath(d + "/of_node").endswith(RP1_I2C1):
                return int(d.rsplit("-", 1)[1])
        except (OSError, ValueError):
            pass
    raise RuntimeError("RP1 I2C1 (GPIO2/3) bus not found: is the pipower5-i2c overlay loaded?")


def decode(b):
    """Decode the 21-byte status block starting at register 0."""
    def u16(i):
        return b[i] | b[i + 1] << 8

    def s16(i):
        v = u16(i)
        return v - 65536 if v > 32767 else v

    return {
        "input_voltage": u16(0) / 1000, "input_current": u16(2) / 1000,
        "output_voltage": u16(4) / 1000, "output_current": u16(6) / 1000,
        "battery_voltage": u16(8) / 1000, "battery_current": s16(10) / 1000,
        "battery_level": b[12],
        "on_battery": bool(b[15]), "input_plugged": bool(b[16]), "charging": bool(b[18]),
    }


class PiPower5(Source):
    def __init__(self, name, *, device=None, bus=None, address=0x5C):
        super().__init__(name)
        self.device = device or name
        self.bus = bus
        self.address = address
        self.fd = None

    def read(self):
        if self.fd is None:
            bus = self.bus if self.bus is not None else find_bus()
            self.fd = os.open(f"/dev/i2c-{bus}", os.O_RDWR)
        try:
            raw = i2c_read(self.fd, self.address, 0, 21)
        except OSError:
            self.close()  # reopen next time
            raise
        return {self.device: decode(raw)}

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
