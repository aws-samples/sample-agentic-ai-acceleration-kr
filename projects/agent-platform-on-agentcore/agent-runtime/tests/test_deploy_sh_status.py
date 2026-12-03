"""deploy.sh check_status against what `agentcore status` prints.

starter-toolkit 0.3.x prints the endpoint as `Endpoint: DEFAULT (READY)` inside
a Rich panel (cli/runtime/commands.py); only older releases printed
`STATUS: READY`. Matching only the old form looped all 30 attempts and failed a
deploy whose runtime was READY, skipping the platform-version, cost-tag and
Registry steps after it. The function runs here for real in bash, with a fake
`agentcore` on PATH and `sleep` stubbed out.
"""
import os
import re
import subprocess

import pytest

DEPLOY_SH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "deploy.sh"
)


def _panel(endpoint_status):
    # The shape of the 0.3.14 panel once Rich drops its styles in a pipe.
    return (
        "╭──────────── Agent Status: strands_agent ────────────╮\n"
        "│ Ready - Agent deployed and endpoint available        │\n"
        "│                                                      │\n"
        "│ Agent Details:                                       │\n"
        "│ Agent Name: strands_agent                            │\n"
        f"│ Endpoint: DEFAULT ({endpoint_status})                  │\n"
        "│ Region: us-west-2 | Account: 123456789012            │\n"
        "╰──────────────────────────────────────────────────────╯\n"
    )


def _check_status(tmp_path, outputs):
    """Run check_status; each `agentcore status` call prints the next output."""
    src = open(DEPLOY_SH, encoding="utf-8").read()
    fn = re.search(r"^check_status\(\) \{\n.*?^\}\n", src, re.S | re.M).group(0)
    for i, out in enumerate(outputs):
        (tmp_path / f"out{i}").write_text(out)
    fake = tmp_path / "agentcore"
    fake.write_text(
        "#!/bin/sh\n"
        f'n=$(cat "{tmp_path}/n" 2>/dev/null || echo 0)\n'
        f'echo $((n + 1)) > "{tmp_path}/n"\n'
        f'f="{tmp_path}/out$n"; [ -f "$f" ] || f="{tmp_path}/out{len(outputs) - 1}"\n'
        'cat "$f"\n'
    )
    fake.chmod(0o755)
    script = (
        "print_status() { :; }; print_success() { :; }; print_warning() { :; }\n"
        "print_error() { echo \"ERROR: $*\"; }; sleep() { :; }\n"
        f"{fn}\ncheck_status\n"
    )
    proc = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=30,
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
    )
    calls = int((tmp_path / "n").read_text())
    return proc.returncode, calls


@pytest.mark.parametrize("output", [_panel("READY"), "STATUS: READY\n"], ids=["panel", "legacy"])
def test_ready_is_recognised_in_either_format(tmp_path, output):
    assert _check_status(tmp_path, [output]) == (0, 1)


def test_updating_waits_then_succeeds(tmp_path):
    assert _check_status(tmp_path, [_panel("UPDATING"), _panel("READY")]) == (0, 2)


@pytest.mark.parametrize("output", [_panel("CREATE_FAILED"), _panel("UPDATE_FAILED"),
                                    "STATUS: CREATE_FAILED\n"],
                         ids=["create-failed", "update-failed", "legacy"])
def test_failed_stops_at_once(tmp_path, output):
    assert _check_status(tmp_path, [output]) == (1, 1)
