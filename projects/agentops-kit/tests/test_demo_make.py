"""Keep the demo bearer token out of make output and curl arguments."""

import os
from pathlib import Path
import subprocess


PROJECT = Path(__file__).resolve().parents[1]
TARGETS = ["demo-optimize", "demo-ab-status", "demo-deploy", "demo-reset"]
TOKEN = "test.token.sentinel"


def test_demo_targets_pass_token_on_stdin(tmp_path, monkeypatch):
    # demo-optimize also exercises the recursive make invocation of demo-recommend.
    curl = tmp_path / "curl"
    curl.write_text(f'''#!/usr/bin/env python3
import os, sys
assert "API_TOKEN" not in os.environ
assert {TOKEN!r} not in " ".join(sys.argv)
assert sys.argv[1] == "--disable"
assert sys.argv[sys.argv.index("--header") + 1] == "@-"
assert sys.stdin.read() == "Authorization: Bearer {TOKEN}\\n"
print('"authenticated"')
''')
    curl.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("API_TOKEN", TOKEN)

    for flags in (["-n"], []):
        result = subprocess.run(["make", *flags, *TARGETS], cwd=PROJECT, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=True)
        assert TOKEN not in result.stdout
        if not flags:
            assert result.stdout.count('"authenticated"') == len(TARGETS)


def test_command_line_assignment_rejected_without_echo():
    result = subprocess.run(["make", "-n", "demo-optimize", f"API_TOKEN={TOKEN}"],
                            cwd=PROJECT, text=True, capture_output=True)
    assert result.returncode != 0
    assert "Export API_TOKEN" in result.stderr
    assert TOKEN not in result.stdout + result.stderr
