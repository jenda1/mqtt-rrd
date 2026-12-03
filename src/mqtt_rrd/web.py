"""Web interface for the MQTT -> RRD logger (mqtt-rrd).

Read-only. Serves one HTML page plus a small JSON API over the RRD files
written by mqtt-rrd ($RRD_DIR/<device>/<field>.rrd, DS "value"). A device
may sit deeper, e.g. $RRD_DIR/<site>/<device>/<field>.rrd; it is then named
"<site>/<device>":

    GET /                    the page (static/index.html in this package)
    GET /<filter>            the same page for a subset of devices, e.g.
                             /malina (one site), /malina/system (one device),
                             /malina/net (malina/net-eth0, malina/net-wg0, ...)
    GET /static/<file>       uPlot JS/CSS (bundled in the package)
    GET /api/sensors[?filter=F]  every device/field with its last value and time
    GET /api/data?field=temperature&start=<epoch>&end=<epoch>[&points=N][&filter=F]
                             all devices that have <field>, on one time axis:
                             {"t": [...], "series": [{"device", "avg", "min", "max"}]}

A filter F selects device F itself, the devices below it (F/...) and the
devices of a group named F-... (net -> net-eth0, net-wg0). The page links are
relative and the server adds a matching <base href>, so the subpages also work
behind a reverse proxy under a subpath.

Resolution is chosen by rrdtool xport (--maxrows). While the needed step is
below one hour and the range lies within the last year, avg/min/max are
reduced from the 1-minute AVERAGE archive; otherwise the hourly AVERAGE,
MIN and MAX archives are used, so long ranges show true extremes.

Config via environment (command-line options override it):
    RRD_DIR (/var/lib/mqtt-rrd), LISTEN (0.0.0.0), PORT (8081),
    UPLOT_DIR (the package's own static/ directory)
"""

import argparse
import gzip
import json
import logging
import os
import re
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import rrdtool

from . import __version__

RRD_DIR = os.environ.get("RRD_DIR", "/var/lib/mqtt-rrd")
LISTEN = os.environ.get("LISTEN", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8081"))
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
UPLOT_DIR = os.environ.get("UPLOT_DIR") or STATIC_DIR

# Names as produced by mqtt-rrd's safe_name(); also keeps ':' (an rrdtool
# argument separator) and path tricks out of DEF strings.
NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")
HOURLY_FROM = 365 * 86400   # the 1-minute archive keeps one year
MAX_RANGE = 6 * 365 * 86400
STATIC = {
    "uPlot.iife.min.js": "application/javascript; charset=utf-8",
    "uPlot.min.css": "text/css; charset=utf-8",
}

log = logging.getLogger("mqtt-rrd-web")
# librrd keeps some global state; one call at a time is plenty here.
rrd_lock = threading.Lock()


def valid(name):
    return bool(name) and NAME_RE.match(name) is not None


MAX_DEPTH = 3  # <site>/<device> plus one spare level


def rrd_file(device, field):
    return os.path.join(RRD_DIR, *device.split("/"), field + ".rrd")


def device_dirs():
    """Every directory below RRD_DIR that holds .rrd files, as "a/b" names."""
    out = []

    def walk(rel):
        try:
            entries = sorted(os.scandir(os.path.join(RRD_DIR, *rel)), key=lambda e: e.name)
        except OSError:
            return
        if rel and any(e.is_file() and e.name.endswith(".rrd") for e in entries):
            out.append("/".join(rel))
        if len(rel) < MAX_DEPTH:
            for e in entries:
                if e.is_dir(follow_symlinks=False) and valid(e.name):
                    walk(rel + [e.name])

    walk([])
    return out


def parse_filter(s):
    """Validate a filter ("", "malina", "malina/system"); None if invalid."""
    parts = [p for p in s.strip("/").split("/") if p]
    if len(parts) > MAX_DEPTH or not all(valid(p) for p in parts):
        return None
    return "/".join(parts)


def matches(device, flt):
    return (not flt or device == flt or device.startswith(flt + "/")
            or device.startswith(flt + "-"))


def page(flt, path):
    """index.html with a <base> pointing back to the app root and the filter."""
    with open(os.path.join(STATIC_DIR, "index.html"), encoding="utf-8") as f:
        html = f.read()
    # The document's directory is path.count("/") levels deep; root is 1.
    base = "../" * (path.count("/") - 1) or "./"
    head = (f'<head>\n<base href="{base}">\n'
            f'<meta name="mqtt-rrd-filter" content="{flt}">')
    return html.replace("<head>", head, 1)


def sensors(flt=""):
    out = []
    for device in device_dirs():
        if not matches(device, flt):
            continue
        ddir = os.path.join(RRD_DIR, *device.split("/"))
        for fname in sorted(os.listdir(ddir)):
            field, ext = os.path.splitext(fname)
            if ext != ".rrd" or not valid(field):
                continue
            try:
                with rrd_lock:
                    lu = rrdtool.lastupdate(os.path.join(ddir, fname))
            except rrdtool.OperationalError as e:
                log.warning("lastupdate %s/%s: %s", device, fname, e)
                continue
            out.append({
                "device": device,
                "field": field,
                "time": int(lu["date"].timestamp()),
                "value": lu["ds"].get("value"),
            })
    return out


def data(field, start, end, points, flt=""):
    devices = [d for d in device_dirs()
               if matches(d, flt) and os.path.isfile(rrd_file(d, field))]
    if not devices:
        return {"t": [], "series": []}
    now = time.time()
    hourly = (end - start) / points >= 3600 or start < now - HOURLY_FROM
    args = ["-s", str(start), "-e", str(end), "-m", str(points)]
    for i, dev in enumerate(devices):
        p = rrd_file(dev, field)
        if hourly:
            args += [f"DEF:a{i}={p}:value:AVERAGE",
                     f"DEF:n{i}={p}:value:MIN:reduce=MIN",
                     f"DEF:x{i}={p}:value:MAX:reduce=MAX"]
        else:
            args += [f"DEF:a{i}={p}:value:AVERAGE",
                     f"DEF:n{i}={p}:value:AVERAGE:reduce=MIN",
                     f"DEF:x{i}={p}:value:AVERAGE:reduce=MAX"]
        args += [f"XPORT:a{i}", f"XPORT:n{i}", f"XPORT:x{i}"]
    with rrd_lock:
        x = rrdtool.xport(*args)
    meta, rows = x["meta"], x["data"]
    # xport aligns the end up to a whole step; drop the empty future rows.
    while rows and all(v is None for v in rows[-1]):
        rows.pop()
    t0, step = meta["start"], meta["step"]
    # Timestamps mark the end of each consolidated interval.
    ts = [t0 + step * (k + 1) for k in range(len(rows))]
    series = []
    for i, dev in enumerate(devices):
        series.append({
            "device": dev,
            "avg": [r[3 * i] for r in rows],
            "min": [r[3 * i + 1] for r in rows],
            "max": [r[3 * i + 2] for r in rows],
        })
    return {"t": ts, "step": step, "hourly": hourly, "series": series}


class Handler(BaseHTTPRequestHandler):
    server_version = "mqtt-rrd-web"

    def log_message(self, fmt, *args):  # journald already timestamps
        log.debug("%s %s", self.address_string(), fmt % args)

    def send(self, status, body, ctype, cache="no-store"):
        if isinstance(body, str):
            body = body.encode()
        gz = len(body) > 1024 and "gzip" in self.headers.get("Accept-Encoding", "")
        if gz:
            body = gzip.compress(body, 5)
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        if gz:
            self.send_header("Content-Encoding", "gzip")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, obj, status=HTTPStatus.OK):
        self.send(status, json.dumps(obj, separators=(",", ":"), allow_nan=False),
                  "application/json")

    def error(self, status, msg):
        self.json({"error": msg}, status)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        url = urlsplit(self.path)
        q = {k: v[-1] for k, v in parse_qs(url.query).items()}
        try:
            if url.path.startswith("/static/"):
                name = url.path[len("/static/"):]
                if name not in STATIC:
                    return self.error(HTTPStatus.NOT_FOUND, "not found")
                with open(os.path.join(UPLOT_DIR, name), "rb") as f:
                    self.send(HTTPStatus.OK, f.read(), STATIC[name],
                              cache="public, max-age=86400")
            elif url.path == "/api/sensors":
                flt = parse_filter(q.get("filter", ""))
                if flt is None:
                    return self.error(HTTPStatus.BAD_REQUEST, "bad filter")
                self.json({"now": int(time.time()), "sensors": sensors(flt)})
            elif url.path == "/api/data":
                self.api_data(q)
            elif url.path.startswith("/api/"):
                self.error(HTTPStatus.NOT_FOUND, "not found")
            else:
                flt = parse_filter(url.path)
                if flt is None:
                    return self.error(HTTPStatus.NOT_FOUND, "not found")
                self.send(HTTPStatus.OK, page(flt, url.path), "text/html; charset=utf-8")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            log.exception("GET %s", self.path)
            self.error(HTTPStatus.INTERNAL_SERVER_ERROR, "internal error")

    def api_data(self, q):
        field = q.get("field", "")
        if not valid(field):
            return self.error(HTTPStatus.BAD_REQUEST, "bad field")
        flt = parse_filter(q.get("filter", ""))
        if flt is None:
            return self.error(HTTPStatus.BAD_REQUEST, "bad filter")
        now = int(time.time())
        try:
            end = int(q.get("end", now))
            start = int(q.get("start", end - 86400))
            points = int(q.get("points", 1000))
        except ValueError:
            return self.error(HTTPStatus.BAD_REQUEST, "bad number")
        end = min(end, now)
        start = max(start, end - MAX_RANGE)
        points = max(10, min(points, 5000))
        if end - start < 600:
            return self.error(HTTPStatus.BAD_REQUEST, "range too short")
        self.json(data(field, start, end, points, flt))


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        prog="mqtt-rrd-web",
        description="Web graphs over the RRD files written by mqtt-rrd. "
                    "Defaults come from the environment.")
    p.add_argument("--listen", default=LISTEN, help="(default: %(default)s)")
    p.add_argument("--port", type=int, default=PORT, help="(default: %(default)s)")
    p.add_argument("--rrd-dir", default=RRD_DIR, help="(default: %(default)s)")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p.parse_args(argv)


def main(argv=None):
    global LISTEN, PORT, RRD_DIR
    args = parse_args(argv)
    LISTEN, PORT, RRD_DIR = args.listen, args.port, args.rrd_dir
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s",
                        stream=sys.stdout)
    srv = ThreadingHTTPServer((LISTEN, PORT), Handler)
    srv.daemon_threads = True
    log.info("listening on %s:%d, data in %s", LISTEN, PORT, RRD_DIR)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
