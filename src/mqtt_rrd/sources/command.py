"""Run a command that prints JSON on stdout: the escape hatch for anything
without a Python source (a shell script, curl to some API, ...).

Output either
    {"field": 1.5, ...}                      -> published as device `device`
    {"dev-a": {...}, "dev-b": {...}}         -> several devices (every value an object)

Options: command (list of arguments, or a string split like a shell would;
no shell is involved), device (default: the instance name), timeout (s, 30).
"""

import json
import shlex
import subprocess

from . import Source


class Command(Source):
    def __init__(self, name, *, command, device=None, timeout=30):
        super().__init__(name)
        self.argv = shlex.split(command) if isinstance(command, str) else list(command)
        if not self.argv:
            raise ValueError("command is empty")
        self.device = device or name
        self.timeout = timeout

    def read(self):
        r = subprocess.run(self.argv, capture_output=True, text=True,
                           timeout=self.timeout, check=False)
        if r.returncode != 0:
            raise RuntimeError(f"{self.argv[0]} exited with {r.returncode}: "
                               f"{r.stderr.strip()[:200]}")
        data = json.loads(r.stdout)
        if not isinstance(data, dict):
            raise ValueError("command output is not a JSON object")
        if data and all(isinstance(v, dict) for v in data.values()):
            return data
        return {self.device: data}
