"""Offline checks for the Runtime Instances probe agent (agent.py)."""
import http.client
import importlib.util
import json
import pathlib
import threading
from http.server import ThreadingHTTPServer

import pytest

AGENT = pathlib.Path(__file__).resolve().parents[1] / "agent.py"


@pytest.fixture()
def server():
    spec = importlib.util.spec_from_file_location("ri_agent", AGENT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), mod.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield mod, srv.server_address[1]
    srv.shutdown()


def post(port, body: bytes, chunked: bool):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    if chunked:
        c.putrequest("POST", "/invocations")
        c.putheader("Transfer-Encoding", "chunked")
        c.endheaders()
        for i in range(0, len(body), 7):
            part = body[i:i + 7]
            c.send(f"{len(part):x}\r\n".encode() + part + b"\r\n")
        c.send(b"0\r\n\r\n")
    else:
        c.request("POST", "/invocations", body=body, headers={"Content-Type": "application/json"})
    r = c.getresponse()
    return r.status, json.loads(r.read())


def test_ping(server):
    _, port = server
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("GET", "/ping")
    r = c.getresponse()
    assert r.status == 200 and json.loads(r.read())["status"] == "Healthy"


@pytest.mark.parametrize("chunked", [True, False])
def test_chunked_and_plain_bodies_reach_the_action(server, chunked):
    _, port = server
    status, body = post(port, json.dumps({"action": "status"}).encode(), chunked)
    assert status == 200
    assert body["result"] == {"emulator": "not started"}


def test_unknown_action_rejected_and_payload_never_executed(server, tmp_path):
    mod, port = server
    marker = tmp_path / "pwned"
    status, body = post(port, json.dumps({"action": f"touch {marker}", "cmd": f"touch {marker}"}).encode(), True)
    assert status == 400 and "allowed" in body
    assert not marker.exists()
    assert set(body["allowed"]) == set(mod.ACTIONS)


def test_boot_variant_is_whitelisted(server):
    mod, _ = server
    assert all(v.startswith("-gpu ") for v in mod.VARIANTS.values())
    assert "; " not in " ".join(mod.VARIANTS.values())


def test_bad_json_is_400(server):
    _, port = server
    status, body = post(port, b"{not json", True)
    assert status == 400
