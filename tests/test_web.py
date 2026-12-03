import json
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer

import pytest
import rrdtool

from mqtt_rrd import web


def make_rrd(path, value, hours=3):
    path.parent.mkdir(parents=True, exist_ok=True)
    now = int(time.time()) // 60 * 60
    start = now - hours * 3600
    rrdtool.create(str(path), "--step", "60", "--start", str(start - 60),
                   "DS:value:GAUGE:180:U:U", "RRA:AVERAGE:0.5:1:525600",
                   "RRA:AVERAGE:0.5:60:43800", "RRA:MIN:0.5:60:43800",
                   "RRA:MAX:0.5:60:43800")
    for t in range(start, now + 1, 60):
        rrdtool.update(str(path), f"{t}:{value}")


@pytest.fixture
def rrd_dir(tmp_path, monkeypatch):
    make_rrd(tmp_path / "bojler" / "temperature.rrd", 50)           # flat layout (malina)
    make_rrd(tmp_path / "malina" / "loznice" / "temperature.rrd", 21)  # <site>/<device> (gyarab)
    make_rrd(tmp_path / "malina" / "loznice" / "humidity.rrd", 40)
    monkeypatch.setattr(web, "RRD_DIR", str(tmp_path))
    return tmp_path


def test_device_dirs(rrd_dir):
    assert web.device_dirs() == ["bojler", "malina/loznice"]


def test_sensors(rrd_dir):
    got = {(s["device"], s["field"]): s["value"] for s in web.sensors()}
    assert got == {("bojler", "temperature"): 50, ("malina/loznice", "humidity"): 40,
                   ("malina/loznice", "temperature"): 21}


def test_data(rrd_dir):
    now = int(time.time())
    d = web.data("temperature", now - 7200, now, 100)
    assert [s["device"] for s in d["series"]] == ["bojler", "malina/loznice"]
    assert not d["hourly"]
    assert 21 in d["series"][1]["avg"]


@pytest.fixture
def server(rrd_dir):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def get(url):
    with urllib.request.urlopen(url) as r:
        return r.status, r.headers["Content-Type"], r.read()


def test_http(server):
    status, ctype, body = get(server + "/")
    assert status == 200 and ctype.startswith("text/html") and b"uPlot" in body
    status, ctype, body = get(server + "/static/uPlot.iife.min.js")
    assert status == 200 and len(body) > 10000
    status, _, body = get(server + "/api/sensors")
    assert len(json.loads(body)["sensors"]) == 3
    with pytest.raises(urllib.error.HTTPError) as e:
        get(server + "/api/data?field=../x")
    assert e.value.code == 400


def test_matches():
    assert web.matches("malina/net-eth0", "malina/net")
    assert web.matches("malina/net-eth0", "malina")
    assert web.matches("malina/system", "malina/system")
    assert not web.matches("malinax/system", "malina")
    assert not web.matches("malina/network", "malina/net")
    assert web.parse_filter("/malina/system/") == "malina/system"
    assert web.parse_filter("../etc") is None and web.parse_filter("a:b") is None


def test_sensors_filtered(rrd_dir):
    make_rrd(rrd_dir / "malina" / "net-eth0" / "rx_mbps.rrd", 1)
    make_rrd(rrd_dir / "gyarab" / "system" / "load.rrd", 0.5)
    devs = lambda f: sorted({s["device"] for s in web.sensors(f)})
    assert devs("malina") == ["malina/loznice", "malina/net-eth0"]
    assert devs("malina/net") == ["malina/net-eth0"]
    assert devs("gyarab/system") == ["gyarab/system"]
    now = int(time.time())
    d = web.data("temperature", now - 7200, now, 100, "malina")
    assert [s["device"] for s in d["series"]] == ["malina/loznice"]


def test_subpages(server):
    for path, base, flt in (("/", None, None), ("/malina", "./", "malina"),
                            ("/malina/", "../", "malina"),
                            ("/malina/loznice", "../", "malina/loznice"),
                            ("/malina/loznice/", "../../", "malina/loznice")):
        status, ctype, body = get(server + path)
        html = body.decode()
        assert status == 200 and ctype.startswith("text/html")
        if base:
            assert f'<base href="{base}">' in html
            assert f'<meta name="mqtt-rrd-filter" content="{flt}">' in html
    _, _, body = get(server + "/api/sensors?filter=malina")
    assert {s["device"] for s in json.loads(body)["sensors"]} == {"malina/loznice"}
    for bad in ("/api/sensors?filter=..", "/api/data?field=temperature&filter=a:b"):
        with pytest.raises(urllib.error.HTTPError) as e:
            get(server + bad)
        assert e.value.code == 400
    for missing in ("/api/nope", "/a/b/c/d/e", "/x%3Ay"):
        with pytest.raises(urllib.error.HTTPError) as e:
            get(server + missing)
        assert e.value.code == 404
