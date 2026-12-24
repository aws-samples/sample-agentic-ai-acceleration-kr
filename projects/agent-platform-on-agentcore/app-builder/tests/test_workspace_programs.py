"""app-setup and app-save against a real git and a local stand-in for S3.

    python3 -m pytest app-builder/tests
"""
import base64
import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# What the image sets system-wide (Dockerfile).
GIT = {"GIT_CONFIG_COUNT": "3",
       "GIT_CONFIG_KEY_0": "init.defaultBranch", "GIT_CONFIG_VALUE_0": "main",
       "GIT_CONFIG_KEY_1": "user.name", "GIT_CONFIG_VALUE_1": "t",
       "GIT_CONFIG_KEY_2": "user.email", "GIT_CONFIG_VALUE_2": "t@localhost"}


@pytest.fixture
def store():
    objects = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_PUT(self):
            objects[self.path] = self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.end_headers()

        def do_GET(self):
            found = objects.get(self.path)
            self.send_response(200 if found else 404)
            self.end_headers()
            self.wfile.write(found or b"")

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/app.bundle", objects
    server.shutdown()


def run(workspace, program, **args):
    encoded = base64.b64encode(json.dumps(args).encode()).decode()
    return subprocess.run(
        [sys.executable, str(ROOT / "bin" / program), encoded], capture_output=True, text=True, timeout=20,
        env={**os.environ, **GIT, "APP_WORKSPACE": str(workspace), "APP_SCAFFOLD": str(ROOT / "scaffold")})


def git(workspace, *args):
    return subprocess.run(["git", *args], cwd=workspace / "app", check=True, capture_output=True, text=True,
                          env={**os.environ, **GIT}).stdout


def answer(result):
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.splitlines()[-1])


def history(workspace):
    return git(workspace, "log", "--format=%s").splitlines()


def test_a_new_project_then_nothing_to_do(tmp_path):
    assert answer(run(tmp_path, "app-setup")) == {"state": "new"}
    assert (tmp_path / "app" / ".gitignore").exists()
    (tmp_path / "app" / "src" / "App.tsx").write_text("mine")
    assert answer(run(tmp_path, "app-setup")) == {"state": "ready"}
    assert (tmp_path / "app" / "src" / "App.tsx").read_text() == "mine"


def test_a_reset_workspace_comes_back_with_its_history(tmp_path, store):
    url, _ = store
    run(tmp_path, "app-setup")
    (tmp_path / "app" / "src" / "App.tsx").write_text("v1")
    assert answer(run(tmp_path, "app-save", url=url, message='매출 "표" 추가')) == {"saved": True}
    shutil.rmtree(tmp_path / "app")
    assert answer(run(tmp_path, "app-setup", url=url)) == {"state": "restored"}
    assert (tmp_path / "app" / "src" / "App.tsx").read_text() == "v1"
    assert history(tmp_path) == ['매출 "표" 추가', "Start"]
    assert answer(run(tmp_path, "app-setup", url=url)) == {"state": "ready"}


def test_an_unchanged_project_is_not_copied_again(tmp_path, store):
    url, objects = store
    run(tmp_path, "app-setup")
    assert answer(run(tmp_path, "app-save", url=url, message="a")) == {"saved": True}
    objects.clear()
    assert answer(run(tmp_path, "app-save", url=url, message="b")) == {"saved": False}
    assert objects == {}


def test_a_copy_that_did_not_arrive_is_tried_again(tmp_path, store):
    url, _ = store
    run(tmp_path, "app-setup")
    (tmp_path / "app" / "a.txt").write_text("a")
    assert run(tmp_path, "app-save", url="http://127.0.0.1:1/x", message="a").returncode != 0
    assert answer(run(tmp_path, "app-save", url=url, message="b")) == {"saved": True}


def test_commits_the_agent_made_on_a_branch_are_kept(tmp_path, store):
    url, _ = store
    run(tmp_path, "app-setup")
    git(tmp_path, "checkout", "-q", "-b", "try")
    (tmp_path / "app" / "a.txt").write_text("a")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "by the agent")
    assert answer(run(tmp_path, "app-save", url=url, message="x")) == {"saved": True}
    shutil.rmtree(tmp_path / "app")
    run(tmp_path, "app-setup", url=url)
    assert history(tmp_path)[0] == "by the agent"


def test_a_backup_that_cannot_be_read_leaves_no_half_made_project(tmp_path, store):
    url, _ = store
    assert run(tmp_path, "app-setup", url=url).returncode != 0
    assert not (tmp_path / "app").exists()
