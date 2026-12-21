#!/usr/bin/env python3
"""Compose probe agent for AgentCore Runtime Instances.

Serves the Runtime HTTP contract (GET /ping, POST /invocations on 8080). It starts its own dockerd and drives the
docker compose stack baked into the image (/opt/lab: app/ and compose/). It accepts only the actions in ACTIONS, with
arguments checked against fixed sets, and never runs a command string taken from the payload.

dockerd listens on its unix socket only (never TCP) and keeps its data on the capacity-provider volume, because a
container engine cannot keep image layers on the agent container's own overlay root.
"""
from __future__ import annotations

import glob
import json
import os
import platform
import re
import shutil
import signal
import stat
import subprocess
import threading
import time
import traceback
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SRC = os.environ.get("LAB_SRC", "/opt/lab")
WORK = os.environ.get("LAB_WORK", "/mnt/work")
RUN = os.path.join(WORK, "orders-it")
DATA_ROOT = os.path.join(WORK, "docker")
SOCK = "/var/run/docker.sock"
SERVICES = ("kafka", "redis", "aws-emulator", "tests")
PROJECT = "orders-it"
# The one ECR repository prebuilt images may come from, set by lab.py on the runtime (registry host/repository name).
# Without it the agent accepts no registry_login, so a caller cannot point it at images from another account.
IMAGE_REPO = os.environ.get("LAB_IMAGE_REPO", "")
ECR_REPO = re.compile(r"(\d{12}\.dkr\.ecr\.[a-z0-9-]+\.amazonaws\.com)/([a-z0-9._/-]+)")
IMAGES: dict = {}  # EMU_IMAGE / TEST_RUNNER_IMAGE for compose, set by up {"prebuilt": {...}} after registry_login
MAX_BODY = 1 << 20  # every action's payload is a few hundred bytes; the ECR token is the largest field
ISOLATION: dict = {}  # result of the last isolation() call; up and test refuse to run unless it succeeded
JOBS: dict[str, dict] = {}
LOCK = threading.Lock()
LOGIN = threading.Lock()  # held for the whole of registry_login; up refuses to start while it is held
PROCS: dict[str, subprocess.Popen] = {}  # job name -> the command its current step runs, so down can stop it
CANCEL: set[str] = set()  # jobs down asked to stop; run_steps starts no further step for them
DOCKERD: dict = {}


def stop(p, grace=10):
    """SIGTERM to the process group, then SIGKILL to the whole group after `grace` seconds, even when the leader has
    already exited: a member that outlives it can keep the output pipes open. Skipped once the leader was reaped
    (returncode set), so a reused PID is never signalled."""
    if p.returncode is not None:
        return
    try:
        os.killpg(p.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    try:
        p.wait(grace)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def drain(p, timeout=10):
    """Output of a stopped process; gives up on pipes a stray process still holds open."""
    try:
        return p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        for f in (p.stdout, p.stderr):
            f.close()
        return b"", b""


def sh(args, timeout=120, cwd=None, env=None, limit=6000, job=None):
    """Runs a command; output is decoded with errors="replace". With `job`, the process is registered under that job so
    down can stop it, and it is not started at all if the job was already cancelled."""
    t = time.monotonic()
    try:
        if job:
            with LOCK:
                if job in CANCEL:
                    return {"rc": 130, "err": "cancelled by down", "sec": 0}
                p = PROCS[job] = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, env=env,
                                                  start_new_session=True)
        else:
            p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, env=env, start_new_session=True)
    except FileNotFoundError as e:
        return {"rc": 127, "err": str(e), "sec": 0}
    try:
        try:
            out, err = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            stop(p, grace=5)
            drain(p)
            return {"rc": 124, "err": "timeout", "sec": round(time.monotonic() - t, 2)}
    finally:
        if job:
            with LOCK:
                PROCS.pop(job, None)
    cancelled = False
    if job:  # engine() calls sh() while holding LOCK: take it only for job steps
        with LOCK:
            cancelled = job in CANCEL
    out, err = out.decode(errors="replace"), err.decode(errors="replace")
    if cancelled:
        return {"rc": 130, "out": out[-limit:], "err": (err + "\ncancelled by down")[-3000:], "sec": round(time.monotonic() - t, 2)}
    return {"rc": p.returncode, "out": out[-limit:], "err": err[-3000:], "sec": round(time.monotonic() - t, 2)}


def read(path, limit=4000):
    try:
        with open(path, errors="replace") as f:
            return f.read(limit)
    except OSError as e:
        return f"<{type(e).__name__}>"


def compose_env():
    arch = {"x86_64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}.get(platform.machine(), "x86_64")
    return {**os.environ, "EMU_RPM_ARCH": arch, "APP_DIR": os.path.join(RUN, "app"), "DOCKER_HOST": f"unix://{SOCK}",
            **{k: v for k, v in IMAGES.items() if not k.startswith("_")}}


def compose(*args):
    return ["docker", "compose", "-p", PROJECT, "-f", os.path.join(RUN, "compose", "docker-compose.yml"), *args]


# ---------------------------------------------------------------- actions


def diag(_req):
    status = {k: v.strip() for k, v in (line.split(":", 1) for line in read("/proc/self/status", 20000).splitlines() if ":" in line)}
    cap_eff = int(status.get("CapEff", "0"), 16)
    st = os.statvfs(WORK) if os.path.isdir(WORK) else None
    return {
        "hostname": platform.node(), "kernel": platform.release(), "machine": platform.machine(), "uid": os.getuid(),
        "cap_eff": status.get("CapEff"), "cap_sys_admin": bool(cap_eff & (1 << 21)), "all_caps": cap_eff >= 0x1ffffffffff,
        "seccomp": status.get("Seccomp"), "no_new_privs": status.get("NoNewPrivs"),
        "uid_map": read("/proc/self/uid_map").split(), "cgroup": read("/proc/self/cgroup").strip(),
        "cgroup2_controllers": read("/sys/fs/cgroup/cgroup.controllers").strip(),
        "nproc": os.cpu_count(), "mem_total": next((ln for ln in read("/proc/meminfo").splitlines() if ln.startswith("MemTotal")), None),
        "work_volume": {"path": WORK, "free_gib": round(st.f_bavail * st.f_frsize / 2**30, 1) if st else None,
                        "mount": next((ln for ln in read("/proc/mounts", 20000).splitlines() if f" {WORK} " in ln), None)},
        "devices": sorted(os.listdir("/dev"))[:60],
        "versions": {"docker": sh(["docker", "--version"])["out"].strip(), "compose": sh(["docker", "compose", "version"])["out"].strip(),
                     "dockerd": sh(["dockerd", "--version"])["out"].strip()},
        "dockerd_running": engine_ready(),
    }


def engine_ready():
    return os.path.exists(SOCK) and sh(["docker", "info", "--format", "{{.ServerVersion}}"], timeout=10)["rc"] == 0


def engine(_req):
    """Start dockerd (idempotent) and wait for it. Returns its storage and cgroup setup, or the log tail on failure."""
    with LOCK:
        if not engine_ready() and not (DOCKERD.get("proc") and DOCKERD["proc"].poll() is None):
            os.makedirs(DATA_ROOT, exist_ok=True)
            log = open(os.path.join(WORK, "dockerd.log"), "ab")
            # dockerd-entrypoint.sh sets up cgroup v2 nesting. Giving it an explicit command and --host keeps it from
            # adding its default tcp://0.0.0.0:2375 listener.
            DOCKERD["proc"] = subprocess.Popen(
                ["dockerd-entrypoint.sh", "dockerd", f"--host=unix://{SOCK}", f"--data-root={DATA_ROOT}"],
                stdout=log, stderr=subprocess.STDOUT, env={**os.environ, "DOCKER_TLS_CERTDIR": ""}, start_new_session=True)
            DOCKERD["started"] = time.monotonic()
    t = time.monotonic()
    while time.monotonic() - t < 90:
        if engine_ready():
            info = json.loads(sh(["docker", "info", "--format", "{{json .}}"], limit=200000)["out"] or "{}")
            return {"ready": True, "wait_sec": round(time.monotonic() - DOCKERD.get("started", t), 2),
                    **{k: info.get(k) for k in ("ServerVersion", "Driver", "CgroupDriver", "CgroupVersion", "DockerRootDir",
                                                "SecurityOptions", "NCPU", "MemTotal", "KernelVersion", "Warnings")},
                    "listeners": listeners(), "isolation": isolation()}
        if DOCKERD.get("proc") and DOCKERD["proc"].poll() is not None:
            break
        time.sleep(0.5)
    return {"ready": False, "exit": DOCKERD.get("proc") and DOCKERD["proc"].poll(), "log_tail": read(os.path.join(WORK, "dockerd.log"), 200000)[-3000:]}


CHAINS = ("OUTPUT", "DOCKER-USER")  # this namespace (agent, host-network containers); containers dockerd forwards
METADATA_ENV = "AWS_EC2_METADATA_SERVICE_ENDPOINT"


def metadata_targets(env=None):
    """(name, iptables match) for every credential source a test container could reach.

    - The instance metadata service: the capacity-provider instance role (IMDSv2; the hop limit stops only bridged
      containers).
    - The agent runtime's own metadata endpoint, AWS_EC2_METADATA_SERVICE_ENDPOINT (a port on the default gateway): the
      execution role. The hop limit does not apply to it. Only new connections to that one port are rejected, because
      the gateway itself is the default route and the source of AgentCore's own requests to this agent."""
    env = os.environ if env is None else env
    out = [("instance_imds", ["-d", "169.254.169.254/32"])]
    m = re.fullmatch(r"https?://(\d{1,3}(?:\.\d{1,3}){3}):(\d{1,5})/?", env.get(METADATA_ENV, ""))
    if m:
        out.append(("execution_role_endpoint", ["-d", f"{m[1]}/32", "-p", "tcp", "--dport", m[2], "-m", "conntrack", "--ctstate", "NEW"]))
    return out


def ensure_rule(binary, rule):
    """Inserts the rule unless present, then checks that it is there (catches a failed insert or another backend)."""
    if sh([binary, "-C", *rule], timeout=10)["rc"] == 0:
        return "present"
    r = sh([binary, "-I", *rule], timeout=10)
    if r["rc"] != 0:
        return f"failed: {r.get('err', '')[-200:]}"
    return "added" if sh([binary, "-C", *rule], timeout=10)["rc"] == 0 else "failed: rule not found after insert"


def isolation():
    """Firewall rules that keep the code under test away from credentials and from this agent.

    - Reject the credential sources from metadata_targets() for this agent and every container it starts. This agent
      needs no AWS credentials of its own (ECR pulls use a token passed in registry_login).
    - Reject connections from container networks to this agent's port 8080, so the code under test cannot call
      actions such as down or registry_login itself.
    - IPv6 instance metadata (fd00:ec2::254), best effort: it is reachable only if the instance enables it.

    Fails closed: if AgentCore set AWS_EC2_METADATA_SERVICE_ENDPOINT but it cannot be parsed, or any IPv4 rule is
    missing afterwards, `ok` is false and up and test refuse to run. LAB_BLOCK_METADATA=0 skips all of it."""
    if os.environ.get("LAB_BLOCK_METADATA", "1") == "0":
        out = {"ok": True, "skipped": "LAB_BLOCK_METADATA=0"}
    else:
        targets = metadata_targets()
        out = {f"{name}/{chain}": ensure_rule("iptables", [chain, *match, "-j", "REJECT"]) for name, match in targets for chain in CHAINS}
        for iface in ("docker0", "br-+"):
            out[f"agent_port/{iface}"] = ensure_rule("iptables", ["INPUT", "-i", iface, "-p", "tcp", "--dport", "8080", "-j", "REJECT"])
        endpoint_set = bool(os.environ.get(METADATA_ENV))
        found = any(n == "execution_role_endpoint" for n, _ in targets)
        out["execution_role_endpoint"] = "found" if found else ("unparsed" if endpoint_set else "not set (not on AgentCore)")
        out["ipv6_instance_imds"] = {chain: ensure_rule("ip6tables", [chain, "-d", "fd00:ec2::254/128", "-j", "REJECT"]) for chain in CHAINS}
        out["ok"] = all(v in ("added", "present") for k, v in out.items() if "/" in k) and (found or not endpoint_set)
    with LOCK:
        ISOLATION.clear()
        ISOLATION.update(out)
    return out


def isolated():
    with LOCK:
        return bool(ISOLATION.get("ok"))


def listeners():
    """TCP sockets in LISTEN state in this network namespace (proc net tcp), to show dockerd added none."""
    out = []
    for f in ("/proc/net/tcp", "/proc/net/tcp6"):
        for ln in read(f, 200000).splitlines()[1:]:
            p = ln.split()
            if len(p) > 3 and p[3] == "0A":
                out.append(int(p[1].rsplit(":", 1)[1], 16))
    return sorted(set(out))


def stage():
    """Copy the baked project onto the volume (the test runner writes build/ there) and give it to uid 1000.

    The previous copy is removed first: the test container can write to it, and copying over it as root would follow
    any symbolic links it planted. shutil.rmtree does not follow links."""
    if os.path.lexists(RUN):
        if os.path.islink(RUN):
            os.unlink(RUN)
        else:
            shutil.rmtree(RUN)
    shutil.copytree(SRC, RUN, symlinks=True)
    for root, dirs, files in os.walk(RUN):
        for n in dirs + files:
            os.lchown(os.path.join(root, n), 1000, 1000)
    os.lchown(RUN, 1000, 1000)


EXCLUSIVE_JOBS = ("up", "test", "down")  # they share the project copy and the compose project: one at a time


def reserve(name):
    """Claims the job slot before the caller touches anything; returns an error message if another job is running.

    down only waits for another down: it can always run to clean up, and it first cancels a running up or test
    (cancel_jobs). up also waits for a registry_login in progress, so the token that login stores is the one up uses
    and logs out."""
    with LOCK:
        others = (name,) if name == "down" else EXCLUSIVE_JOBS
        busy = [n for n in others if JOBS.get(n, {}).get("state") == "running"]
        if busy:
            return f"job {busy[0]} is already running"
        if name == "up" and LOGIN.locked():
            return "registry_login is running"
        JOBS[name] = {"state": "running", "t0": time.monotonic(), "steps": []}
    return None


def release(name, error):
    """Ends a reserved job that failed before its steps started."""
    with LOCK:
        JOBS[name].update(state="exited", rc=-1, sec=round(time.monotonic() - JOBS[name]["t0"], 2),
                          steps=[{"step": "prepare", "rc": -1, "sec": 0, "tail": error[-1500:]}])
        CANCEL.discard(name)


def cancel_jobs(names, wait=60):
    """Stops running jobs: no further step starts, and the command of the current step is terminated. Waits until they
    have exited, so nothing they would still do can run after the caller's next step."""
    with LOCK:
        running = [n for n in names if JOBS.get(n, {}).get("state") == "running"]
        CANCEL.update(running)
        procs = [PROCS[n] for n in running if n in PROCS]
    for p in procs:
        threading.Thread(target=stop, args=(p,), daemon=True).start()
    t = time.monotonic()
    while time.monotonic() - t < wait:
        with LOCK:
            left = [n for n in running if JOBS[n].get("state") == "running"]
        if not left:
            return {"rc": 0, "out": f"cancelled: {', '.join(running) or 'nothing running'}", "sec": round(time.monotonic() - t, 2)}
        time.sleep(0.2)
    # Removing the stack is still the right next step; the job starts no further step either way.
    return {"rc": 0, "err": f"still running after {wait} s: {', '.join(left)}", "sec": round(time.monotonic() - t, 2)}


def run_steps(name, steps, after=None):
    """Runs the steps of a reserved job in a thread, stopping at the first failure or when down cancels the job.

    A step is (label, command or callable returning sh()'s result shape, timeout). An exception in a step is recorded
    as that step failing; `after` runs in any case, and the job always ends in state "exited"."""
    def record(label, r):
        with LOCK:
            JOBS[name]["steps"].append({"step": label, **{k: r.get(k) for k in ("rc", "sec")},
                                        "tail": (r.get("out", "") + r.get("err", ""))[-1500:]})

    def go():
        try:
            env = compose_env()
            for label, args, timeout in steps:
                with LOCK:
                    cancelled = name in CANCEL
                if cancelled:
                    record(label, {"rc": 130, "sec": 0, "err": "cancelled by down"})
                    break
                try:
                    r = args() if callable(args) else sh(args, timeout=timeout, env=env, job=name)
                except Exception as e:  # noqa: BLE001
                    r = {"rc": -1, "sec": 0, "err": f"{type(e).__name__}: {e}"}
                record(label, r)
                if r["rc"] != 0:
                    break
        except Exception as e:  # noqa: BLE001
            record("internal", {"rc": -1, "sec": 0, "err": f"{type(e).__name__}: {e}"})
        finally:
            try:
                if after:
                    after()
            except Exception as e:  # noqa: BLE001
                record("after", {"rc": -1, "sec": 0, "err": f"{type(e).__name__}: {e}"})
            with LOCK:
                j = JOBS[name]
                j["state"] = "exited"
                j["rc"] = next((s["rc"] for s in reversed(j["steps"]) if s["rc"] != 0), 0)
                j["sec"] = round(time.monotonic() - j["t0"], 2)
                CANCEL.discard(name)

    threading.Thread(target=go, daemon=True).start()
    return {"started": name}


def image_repo():
    """(registry host, repository) from LAB_IMAGE_REPO, or None when it is unset or not an ECR repository."""
    m = ECR_REPO.fullmatch(IMAGE_REPO)
    return (m[1], m[2]) if m else None


def registry_login(req):
    """docker login to the lab's own ECR registry with a short-lived token the caller minted from a pull-only role.

    The token is never logged or returned. docker keeps it in the agent's /root/.docker/config.json until the next
    `up` or `down` ends (whether it succeeds or fails), or the next registry_login, which all log out. One login at a
    time, and none while up runs."""
    repo = image_repo()
    if not repo:
        return {"error": "LAB_IMAGE_REPO is not set on this runtime; prebuilt images are disabled"}
    reg, token = req.get("registry"), req.get("token")
    if reg != repo[0] or not isinstance(token, str) or not 0 < len(token) < 10000:
        return {"error": f"registry must be {repo[0]} and token an ECR authorization token"}
    if not engine_ready():
        return {"error": "engine not running; call engine first"}
    if not LOGIN.acquire(blocking=False):
        return {"error": "registry_login is already running"}
    try:
        with LOCK:
            if JOBS.get("up", {}).get("state") == "running":
                return {"error": "job up is running; log in before up, not during it"}
        logout()  # never keep two tokens; down and the end of up also log out
        t = time.monotonic()
        try:
            p = subprocess.run(["docker", "login", "-u", "AWS", "--password-stdin", reg], input=token, capture_output=True,
                               text=True, errors="replace", timeout=60)
        except subprocess.TimeoutExpired:
            sh(["docker", "logout", reg], timeout=30)  # a late success must not leave the token behind
            return {"rc": 124, "sec": round(time.monotonic() - t, 2), "err": "timeout"}
        with LOCK:
            if p.returncode == 0:
                IMAGES["_registry"] = reg
        return {"rc": p.returncode, "sec": round(time.monotonic() - t, 2), "err": p.stderr[-300:] if p.returncode else ""}
    finally:
        LOGIN.release()


def prebuilt_images(req):
    """Validates {"prebuilt": {"emulator": uri, "runner": uri}}: both must be in LAB_IMAGE_REPO, after registry_login."""
    pb = req.get("prebuilt")
    if pb is None:
        return {}
    repo = image_repo()
    if not repo or IMAGES.get("_registry") != repo[0]:
        raise ValueError("prebuilt images need registry_login first")
    allowed = re.compile(rf"{re.escape(repo[0])}/{re.escape(repo[1])}(:[A-Za-z0-9._-]{{1,128}}|@sha256:[0-9a-f]{{64}})")
    out = {}
    for key, env in (("emulator", "EMU_IMAGE"), ("runner", "TEST_RUNNER_IMAGE")):
        uri = (pb or {}).get(key)
        if uri is not None:
            if not isinstance(uri, str) or not allowed.fullmatch(uri):
                raise ValueError(f"prebuilt.{key} must be an image in {repo[0]}/{repo[1]}")
            out[env] = uri
    return out


def logout():
    with LOCK:
        reg = IMAGES.pop("_registry", None)
    if reg:
        sh(["docker", "logout", reg], timeout=30)


def up(req):
    if not engine_ready():
        return {"error": "engine not running; call engine first"}
    if not isolated():
        return {"error": "isolation rules are not in place; see engine's isolation result"}
    try:
        chosen = prebuilt_images(req)
    except ValueError as e:
        return {"error": str(e)}
    if err := reserve("up"):
        return {"error": err}
    try:
        with LOCK:
            for k in ("EMU_IMAGE", "TEST_RUNNER_IMAGE"):
                IMAGES.pop(k, None)
            IMAGES.update({k: v for k, v in chosen.items()})
        stage()
    except Exception as e:  # noqa: BLE001
        logout()
        release("up", f"{type(e).__name__}: {e}")
        return {"error": f"stage failed: {type(e).__name__}: {e}"}
    if chosen:
        # Everything is pulled (compose pulls services in parallel), nothing is built, then one up --wait.
        return run_steps("up", [
            ("pull", compose("--profile", "test", "pull", "kafka", "redis", "aws-emulator", "tests"), 900),
            ("up_wait", compose("up", "-d", "--wait", "--no-build", "kafka", "redis", "aws-emulator"), 600),
            ("emulator_version", compose("exec", "-T", "aws-emulator", "aws-emulator", "-v"), 60),
        ], after=logout)
    return run_steps("up", [
        ("pull", compose("--profile", "test", "pull", "--ignore-buildable", "kafka", "redis", "tests"), 900),
        ("build_emulator", compose("build", "aws-emulator"), 900),
        ("up_wait", compose("up", "-d", "--wait", "kafka", "redis", "aws-emulator"), 600),
        ("emulator_version", compose("exec", "-T", "aws-emulator", "aws-emulator", "-v"), 60),
    ], after=logout)


def test(_req):
    if not engine_ready():
        return {"error": "engine not running; call engine first"}
    if not isolated():
        return {"error": "isolation rules are not in place; see engine's isolation result"}
    if err := reserve("test"):
        return {"error": err}
    shutil.rmtree(os.path.join(RUN, "app", "build", "test-results"), ignore_errors=True)  # refuses symbolic links
    return run_steps("test", [("gradle_test", compose("--profile", "test", "run", "--rm", "tests"), 1800)])


def down(_req):
    """Cancels a running up or test (waits for it to stop), then removes the stack."""
    if err := reserve("down"):
        return {"error": err}
    return run_steps("down", [("cancel", lambda: cancel_jobs(("up", "test")), 0),
                              ("down", compose("--profile", "test", "down", "-v", "--remove-orphans"), 300)], after=logout)


def job(req):
    name = req.get("job")
    if name not in ("up", "test", "down"):
        return {"error": "job must be up, test or down"}
    with LOCK:
        j = dict(JOBS.get(name) or {"state": "none"})
    if j.get("state") == "running":
        j["elapsed"] = round(time.monotonic() - j["t0"], 1)
    j.pop("t0", None)
    return j


def report(_req):
    """JUnit results the Gradle test task wrote. A file that cannot be read or parsed (a run cut short can leave one
    truncated) is listed in `unreadable` and does not hide the others."""
    tests, totals = [], {"tests": 0, "failures": 0, "errors": 0, "skipped": 0, "time": 0.0}
    stdout, unreadable = [], []
    for f in sorted(glob.glob(os.path.join(RUN, "app", "build", "test-results", "test", "*.xml"))):
        name = os.path.basename(f)
        try:
            # The test container writes this directory: read only regular files, never through a link or a FIFO.
            fd = os.open(f, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as fh:
                st = os.fstat(fh.fileno())
                if not stat.S_ISREG(st.st_mode) or st.st_size > 10 << 20:
                    unreadable.append({"file": name, "reason": "not a regular file or larger than 10 MB"})
                    continue
                s = ET.fromstring(fh.read())
            suite_totals = {k: int(s.get(k, 0)) for k in ("tests", "failures", "errors", "skipped")}
            suite_time = float(s.get("time", 0))
            suite_tests = []
            for tc in s.findall("testcase"):
                fail = tc.find("failure") if tc.find("failure") is not None else tc.find("error")
                suite_tests.append({"class": tc.get("classname", "").rsplit(".", 1)[-1], "name": tc.get("name"), "sec": float(tc.get("time", 0)),
                                    "result": "skipped" if tc.find("skipped") is not None else ("failed" if fail is not None else "passed"),
                                    **({"message": (fail.get("message") or "")[:500]} if fail is not None else {})})
        except (OSError, ET.ParseError, ValueError) as e:
            unreadable.append({"file": name, "reason": f"{type(e).__name__}: {str(e)[:200]}"})
            continue
        for k, v in suite_totals.items():
            totals[k] += v
        totals["time"] = round(totals["time"] + suite_time, 3)
        tests += suite_tests
        out = s.find("system-out")
        if out is not None and out.text:
            stdout += [ln for ln in out.text.splitlines() if ln.startswith("concurrent:")]
    return {"totals": totals, "tests": tests, "stdout": stdout, "unreadable": unreadable}


def ps(_req):
    if not engine_ready():
        return {"error": "engine not running"}
    r = sh(compose("ps", "-a", "--format", "json"), env=compose_env(), limit=50000)
    rows = [json.loads(ln) for ln in r["out"].splitlines() if ln.strip().startswith("{")]
    stats = sh(["docker", "stats", "--no-stream", "--format", "{{json .}}"], timeout=30, limit=50000)
    return {"containers": [{k: x.get(k) for k in ("Service", "State", "Health", "Image")} for x in rows],
            "stats": [{k: s.get(k) for k in ("Name", "CPUPerc", "MemUsage")} for s in map(json.loads, filter(None, stats["out"].splitlines()))],
            "images": sh(["docker", "images", "--format", "{{.Repository}}:{{.Tag}} {{.Size}}"])["out"].splitlines(),
            "df": sh(["docker", "system", "df"])["out"], "listeners": listeners()}


def logs(req):
    svc = req.get("service")
    if svc not in SERVICES:
        return {"error": f"service must be one of {list(SERVICES)}"}
    return {"service": svc, "log": sh(compose("logs", "--no-color", "--tail", "80", svc), env=compose_env())["out"][-5000:]}


def engine_log(_req):
    return {"log_tail": read(os.path.join(WORK, "dockerd.log"), 400000)[-4000:]}


ACTIONS = {"diag": diag, "engine": engine, "registry_login": registry_login, "up": up, "test": test, "down": down, "job": job, "report": report, "ps": ps,
           "logs": logs, "engine_log": engine_log}


class BodyError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def parse_size(raw, base):
    """A non-negative size from a header or chunk line; BodyError(400) otherwise (int() alone accepts "-1")."""
    text = raw.decode("ascii", "replace") if isinstance(raw, bytes) else raw
    digits = "0123456789abcdefABCDEF" if base == 16 else "0123456789"
    if not text or len(text) > 16 or any(c not in digits for c in text):
        raise BodyError(400)
    return int(text, base)


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        body = json.dumps(obj, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        """Request body. Raises BodyError(413) above MAX_BODY and BodyError(400) for a malformed size.
        AgentCore sends /invocations chunked, without Content-Length."""
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            raw = b""
            while True:
                size = parse_size(self.rfile.readline(64).split(b";")[0].strip() or b"0", 16)
                if size == 0:
                    self.rfile.readline(64)
                    return raw
                if len(raw) + size > MAX_BODY:
                    raise BodyError(413)
                raw += self.rfile.read(size)
                self.rfile.readline(64)
        length = parse_size(self.headers.get("Content-Length") or "0", 10)
        if length > MAX_BODY:
            raise BodyError(413)
        return self.rfile.read(length)

    def do_GET(self):
        if self.path == "/ping":
            return self._send(200, {"status": "Healthy", "time_of_last_update": int(time.time())})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/invocations":
            return self._send(404, {"error": "not found"})
        try:
            body = self._body()
        except BodyError as e:
            self.close_connection = True
            msg = f"request body larger than {MAX_BODY} bytes" if e.code == 413 else "malformed Content-Length or chunk size"
            return self._send(e.code, {"error": msg})
        try:
            req = json.loads(body or b"{}")
        except ValueError:
            return self._send(400, {"error": "payload is not JSON"})
        if not isinstance(req, dict) or req.get("action") not in ACTIONS:
            return self._send(400, {"error": "unknown action", "allowed": sorted(ACTIONS)})
        t = time.monotonic()
        try:
            out = ACTIONS[req["action"]](req)
        except Exception as e:  # noqa: BLE001
            out = {"error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-1200:]}
        self._send(200, {"action": req["action"], "sec": round(time.monotonic() - t, 3), "result": out})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
