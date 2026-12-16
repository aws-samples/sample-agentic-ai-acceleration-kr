"""Unit tests for the compose probe agent: the action allowlist, argument checks and the Runtime HTTP contract.

No docker needed: every case here is refused or answered before the agent touches the engine.
"""
import http.client
import importlib.util
import json
import os
import pathlib
import threading
import time
from http.server import ThreadingHTTPServer

import pytest

spec = importlib.util.spec_from_file_location("compose_agent", pathlib.Path(__file__).resolve().parents[1] / "agent" / "agent.py")
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    agent.WORK = str(tmp_path_factory.mktemp("work"))
    agent.SOCK = str(pathlib.Path(agent.WORK) / "no-docker.sock")  # never an engine here
    srv = ThreadingHTTPServer(("127.0.0.1", 0), agent.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()


def call(port, body: bytes, chunked=False, path="/invocations"):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    if chunked:
        c.putrequest("POST", path)
        c.putheader("Transfer-Encoding", "chunked")
        c.endheaders()
        c.send(b"%x\r\n%s\r\n0\r\n\r\n" % (len(body), body))
    else:
        c.request("POST", path, body=body, headers={"Content-Type": "application/json"})
    r = c.getresponse()
    return r.status, json.loads(r.read())


def test_ping(server):
    c = http.client.HTTPConnection("127.0.0.1", server, timeout=5)
    c.request("GET", "/ping")
    r = c.getresponse()
    assert r.status == 200 and json.loads(r.read())["status"] == "Healthy"


@pytest.mark.parametrize("payload", [b'{"action": "rm -rf /"}', b'{"action": "sh", "cmd": "id"}', b"[1, 2]", b'"diag"', b"{}"])
def test_unknown_or_malformed_action_is_refused(server, payload):
    code, body = call(server, payload)
    assert code == 400 and body["error"] == "unknown action"
    assert set(body["allowed"]) == set(agent.ACTIONS)


def test_non_json_is_refused(server):
    assert call(server, b"not json")[0] == 400


@pytest.mark.parametrize("svc", ["x; id", "../etc", "", None, "kafka kafka"])
def test_logs_service_must_be_in_allowlist(server, svc):
    code, body = call(server, json.dumps({"action": "logs", "service": svc}).encode())
    assert code == 200 and "must be one of" in body["result"]["error"]


@pytest.mark.parametrize("name", ["build", "x", None, "up; id"])
def test_job_name_must_be_known(server, name):
    _, body = call(server, json.dumps({"action": "job", "job": name}).encode())
    assert body["result"]["error"] == "job must be up, test or down"


@pytest.mark.parametrize("action", ["up", "test", "ps"])
def test_engine_actions_refuse_without_engine(server, action):
    _, body = call(server, json.dumps({"action": action}).encode())
    assert "engine not running" in body["result"]["error"]


def test_chunked_body_is_read(server):
    code, body = call(server, b'{"action": "job", "job": "up"}', chunked=True)
    assert code == 200 and body["result"] == {"state": "none"}


def test_unknown_path_is_404(server):
    assert call(server, b"{}", path="/other")[0] == 404


def test_report_without_results_is_empty(server):
    _, body = call(server, b'{"action": "report"}')
    assert body["result"]["totals"]["tests"] == 0


REPO = "123456789012.dkr.ecr.ap-northeast-2.amazonaws.com/bkcompose"
REG = REPO.split("/")[0]


@pytest.mark.parametrize("payload", [
    {"registry": "evil.example.com", "token": "x"},
    {"registry": "999999999999.dkr.ecr.ap-northeast-2.amazonaws.com", "token": "x"},  # another account's registry
    {"registry": REG + ".evil.com", "token": "x"},
    {"registry": REG + "\n", "token": "x"},
    {"registry": REG, "token": ""},
    {"registry": REG},
])
def test_registry_login_accepts_only_the_lab_registry(server, monkeypatch, payload):
    monkeypatch.setattr(agent, "IMAGE_REPO", REPO)
    _, body = call(server, json.dumps({"action": "registry_login", **payload}).encode())
    assert body["result"]["error"].startswith(f"registry must be {REG}")


def test_registry_login_disabled_without_lab_image_repo(server, monkeypatch):
    monkeypatch.setattr(agent, "IMAGE_REPO", "")
    _, body = call(server, json.dumps({"action": "registry_login", "registry": REG, "token": "x"}).encode())
    assert "LAB_IMAGE_REPO is not set" in body["result"]["error"]


def test_prebuilt_images_must_come_from_the_lab_repository(monkeypatch):
    monkeypatch.setattr(agent, "IMAGE_REPO", REPO)
    monkeypatch.setitem(agent.IMAGES, "_registry", REG)
    assert agent.prebuilt_images({"prebuilt": {"emulator": f"{REPO}:aws-emulator-1"}}) == {"EMU_IMAGE": f"{REPO}:aws-emulator-1"}
    assert agent.prebuilt_images({"prebuilt": {"runner": f"{REPO}@sha256:{'a' * 64}"}}) == {"TEST_RUNNER_IMAGE": f"{REPO}@sha256:{'a' * 64}"}
    for bad in ("docker.io/library/redis:7", f"{REG}/other-repo:x", f"{REPO}-evil:x", f"{REPO}:x; id", f"{REPO}:x\n", REPO):
        with pytest.raises(ValueError):
            agent.prebuilt_images({"prebuilt": {"runner": bad}})


def test_prebuilt_needs_registry_login(monkeypatch):
    monkeypatch.setattr(agent, "IMAGE_REPO", REPO)
    monkeypatch.delitem(agent.IMAGES, "_registry", raising=False)
    with pytest.raises(ValueError, match="registry_login first"):
        agent.prebuilt_images({"prebuilt": {"emulator": f"{REPO}:x"}})


def test_metadata_targets_cover_imds_and_execution_role_endpoint():
    names = dict(agent.metadata_targets({agent.METADATA_ENV: "http://100.88.0.1:36197/"}))
    assert names["instance_imds"] == ["-d", "169.254.169.254/32"]
    assert names["execution_role_endpoint"] == ["-d", "100.88.0.1/32", "-p", "tcp", "--dport", "36197", "-m", "conntrack", "--ctstate", "NEW"]


@pytest.mark.parametrize("endpoint", ["", "http://metadata.local:80/", "http://100.88.0.1/", "http://1.2.3.4:80; id/", "http://1.2.3.4:80/\n"])
def test_metadata_targets_ignore_missing_or_odd_endpoint(endpoint):
    assert [n for n, _ in agent.metadata_targets({agent.METADATA_ENV: endpoint})] == ["instance_imds"]


def fake_iptables(monkeypatch, fail=()):
    """sh() stand-in: -C fails until the rule was inserted; inserts listed in `fail` fail."""
    rules, calls = set(), []
    def sh(args, timeout=0):
        calls.append(args)
        binary, op, rule = args[0], args[1], tuple(args[2:])
        if op == "-C":
            return {"rc": 0 if (binary, rule) in rules else 1}
        if any(f in rule for f in fail):
            return {"rc": 1, "err": "no chain"}
        rules.add((binary, rule))
        return {"rc": 0}
    monkeypatch.setattr(agent, "sh", sh)
    return calls


def test_isolation_inserts_and_verifies_every_rule(monkeypatch):
    monkeypatch.setenv(agent.METADATA_ENV, "http://100.88.0.1:36197/")
    monkeypatch.delenv("LAB_BLOCK_METADATA", raising=False)
    calls = fake_iptables(monkeypatch)
    out = agent.isolation()
    v4 = [c for c in calls if c[0] == "iptables" and c[1] == "-I"]
    assert out["ok"] and agent.isolated() and out["execution_role_endpoint"] == "found"
    assert len(v4) == 6  # two credential sources x two chains, plus the agent port from two bridge interfaces
    assert {c[2] for c in v4} == {"OUTPUT", "DOCKER-USER", "INPUT"}


def test_isolation_fails_closed_when_the_endpoint_cannot_be_parsed(monkeypatch):
    monkeypatch.setenv(agent.METADATA_ENV, "http://metadata.internal:1234/")
    monkeypatch.delenv("LAB_BLOCK_METADATA", raising=False)
    fake_iptables(monkeypatch)
    out = agent.isolation()
    assert out["execution_role_endpoint"] == "unparsed" and not out["ok"] and not agent.isolated()


def test_isolation_fails_closed_when_a_rule_cannot_be_inserted(monkeypatch):
    monkeypatch.setenv(agent.METADATA_ENV, "http://100.88.0.1:36197/")
    monkeypatch.delenv("LAB_BLOCK_METADATA", raising=False)
    fake_iptables(monkeypatch, fail=("DOCKER-USER",))
    assert not agent.isolation()["ok"]


def test_ipv6_rules_are_best_effort(monkeypatch):
    monkeypatch.delenv(agent.METADATA_ENV, raising=False)
    monkeypatch.delenv("LAB_BLOCK_METADATA", raising=False)
    fake_iptables(monkeypatch, fail=("fd00:ec2::254/128",))
    out = agent.isolation()
    assert out["ok"] and out["execution_role_endpoint"] == "not set (not on AgentCore)"


def test_up_and_test_refuse_without_isolation(server, monkeypatch):
    monkeypatch.setattr(agent, "engine_ready", lambda: True)
    monkeypatch.setitem(agent.ISOLATION, "ok", False)
    for action in ("up", "test"):
        _, body = call(server, json.dumps({"action": action}).encode())
        assert "isolation rules are not in place" in body["result"]["error"]


def test_stage_replaces_planted_symlinks(tmp_path, monkeypatch):
    src, run, outside = tmp_path / "src", tmp_path / "run", tmp_path / "outside.txt"
    (src / "app").mkdir(parents=True)
    (src / "app" / "build.gradle.kts").write_text("baked")
    (run / "app").mkdir(parents=True)
    (run / "app" / "build.gradle.kts").symlink_to(outside)  # planted by the test container
    monkeypatch.setattr(agent, "SRC", str(src))
    monkeypatch.setattr(agent, "RUN", str(run))
    monkeypatch.setattr(agent.os, "lchown", lambda *a: None)
    agent.stage()
    assert not outside.exists()
    assert (run / "app" / "build.gradle.kts").read_text() == "baked" and not (run / "app" / "build.gradle.kts").is_symlink()


def test_report_skips_links_and_fifos(tmp_path, monkeypatch):
    d = tmp_path / "app" / "build" / "test-results" / "test"
    d.mkdir(parents=True)
    (d / "TEST-ok.xml").write_text('<testsuite tests="1" failures="0" errors="0" skipped="0" time="0.1"><testcase classname="a.B" name="t" time="0.1"/></testsuite>')
    secret = tmp_path / "secret.xml"
    secret.write_text('<testsuite tests="99"/>')
    (d / "TEST-link.xml").symlink_to(secret)
    os.mkfifo(d / "TEST-fifo.xml")
    monkeypatch.setattr(agent, "RUN", str(tmp_path))
    assert agent.report({})["totals"]["tests"] == 1


@pytest.mark.parametrize("running,action", [("up", "up"), ("test", "up"), ("up", "test"), ("down", "up"), ("down", "test")])
def test_exclusive_jobs_refuse_before_touching_the_project(server, monkeypatch, running, action):
    staged = []
    monkeypatch.setattr(agent, "engine_ready", lambda: True)
    monkeypatch.setitem(agent.ISOLATION, "ok", True)
    monkeypatch.setattr(agent, "stage", lambda: staged.append(1))
    monkeypatch.setitem(agent.JOBS, running, {"state": "running", "t0": 0, "steps": []})
    _, body = call(server, json.dumps({"action": action}).encode())
    assert body["result"]["error"] == f"job {running} is already running" and not staged


def test_failed_stage_releases_the_job(server, monkeypatch):
    def boom():
        raise OSError("disk full")
    monkeypatch.setattr(agent, "engine_ready", lambda: True)
    monkeypatch.setitem(agent.ISOLATION, "ok", True)
    monkeypatch.setattr(agent, "stage", boom)
    monkeypatch.delitem(agent.JOBS, "up", raising=False)
    _, body = call(server, b'{"action": "up"}')
    assert "stage failed" in body["result"]["error"]
    assert agent.JOBS["up"]["state"] == "exited" and agent.JOBS["up"]["rc"] == -1


def test_body_over_the_limit_is_refused(server, monkeypatch):
    monkeypatch.setattr(agent, "MAX_BODY", 64)
    code, body = call(server, json.dumps({"action": "diag", "pad": "x" * 100}).encode())
    assert code == 413
    code, body = call(server, json.dumps({"action": "diag", "pad": "x" * 100}).encode(), chunked=True)
    assert code == 413
    assert call(server, b'{"action": "job", "job": "up"}')[0] == 200  # small requests still work


def test_registry_login_logs_out_the_previous_token(server, monkeypatch):
    calls = []
    monkeypatch.setattr(agent, "IMAGE_REPO", REPO)
    monkeypatch.setattr(agent, "engine_ready", lambda: True)
    monkeypatch.setitem(agent.IMAGES, "_registry", REG)
    monkeypatch.setattr(agent, "sh", lambda args, timeout=0: calls.append(args) or {"rc": 0})
    monkeypatch.setattr(agent.subprocess, "run", lambda *a, **k: type("P", (), {"returncode": 0, "stderr": ""})())
    _, body = call(server, json.dumps({"action": "registry_login", "registry": REG, "token": "t"}).encode())
    assert body["result"]["rc"] == 0 and ["docker", "logout", REG] in calls and agent.IMAGES["_registry"] == REG


def test_down_logs_out(monkeypatch):
    calls = []
    monkeypatch.setitem(agent.IMAGES, "_registry", REG)
    monkeypatch.setattr(agent, "sh", lambda args, timeout=0, **k: calls.append(args) or {"rc": 0, "out": "", "err": ""})
    monkeypatch.delitem(agent.JOBS, "down", raising=False)
    for n in agent.EXCLUSIVE_JOBS:
        monkeypatch.delitem(agent.JOBS, n, raising=False)
    assert agent.down({}) == {"started": "down"}
    for _ in range(50):
        if agent.JOBS["down"]["state"] == "exited":
            break
        time.sleep(0.05)
    assert ["docker", "logout", REG] in calls and "_registry" not in agent.IMAGES


@pytest.mark.parametrize("running", ["up", "test"])
def test_down_is_not_blocked_by_up_or_test(monkeypatch, running):
    monkeypatch.setattr(agent, "sh", lambda args, timeout=0, **k: {"rc": 0, "out": "", "err": ""})
    for n in agent.EXCLUSIVE_JOBS:
        monkeypatch.delitem(agent.JOBS, n, raising=False)
    monkeypatch.setitem(agent.JOBS, running, {"state": "running", "t0": 0, "steps": []})
    assert agent.down({}) == {"started": "down"}
    for _ in range(50):
        if agent.JOBS["down"]["state"] == "exited":
            break
        time.sleep(0.05)
    assert agent.reserve("down") is None  # a finished down does not block the next one


def test_second_down_waits_for_the_first(monkeypatch):
    monkeypatch.setitem(agent.JOBS, "down", {"state": "running", "t0": 0, "steps": []})
    assert agent.reserve("down") == "job down is already running"


def raw_request(port, head: bytes, body: bytes = b""):
    import socket
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.sendall(head + b"\r\n\r\n" + body)
    s.shutdown(socket.SHUT_WR)
    data = s.recv(4096)
    s.close()
    return int(data.split(b" ")[1])


@pytest.mark.parametrize("head,body", [
    (b"POST /invocations HTTP/1.1\r\nHost: x\r\nContent-Length: -1", b'{"action": "diag"}'),
    (b"POST /invocations HTTP/1.1\r\nHost: x\r\nContent-Length: abc", b""),
    (b"POST /invocations HTTP/1.1\r\nHost: x\r\nContent-Length: +5", b"{}{}{}"),
    (b"POST /invocations HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked", b"-5\r\nxxxxx\r\n0\r\n\r\n"),
    (b"POST /invocations HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked", b"zz\r\nxx\r\n0\r\n\r\n"),
])
def test_malformed_sizes_get_400(server, head, body):
    assert raw_request(server, head, body) == 400


def test_registry_login_refused_while_up_runs(server, monkeypatch):
    monkeypatch.setattr(agent, "IMAGE_REPO", REPO)
    monkeypatch.setattr(agent, "engine_ready", lambda: True)
    monkeypatch.setitem(agent.JOBS, "up", {"state": "running", "t0": 0, "steps": []})
    _, body = call(server, json.dumps({"action": "registry_login", "registry": REG, "token": "t"}).encode())
    assert "job up is running" in body["result"]["error"]
