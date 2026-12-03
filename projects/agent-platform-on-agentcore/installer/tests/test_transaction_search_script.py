"""enable_transaction_search.sh against a fake `aws` on PATH.

The dashboard re-runs a step's action on Enter even when the row is 완료, and
Transaction Search is account-wide: a second run must not rewrite the sampling
rule someone else set.
"""
import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "enable_transaction_search.sh"

FAKE_AWS = """#!/bin/sh
echo "$@" >> "$CALLS"
case "$*" in
  *get-trace-segment-destination*--query*) echo "$DESTINATION";;
  *get-caller-identity*) echo 123456789012;;
esac
"""


def _run(tmp_path, destination):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    aws = bin_dir / "aws"
    aws.write_text(FAKE_AWS)
    aws.chmod(0o755)
    calls = tmp_path / "calls.log"
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}",
           "CALLS": str(calls), "DESTINATION": destination}
    proc = subprocess.run(["sh", str(SCRIPT), "us-west-2"], env=env,
                          capture_output=True, text=True, timeout=30)
    return proc, calls.read_text().splitlines()


def test_an_enabled_account_is_left_untouched(tmp_path):
    proc, calls = _run(tmp_path, "CloudWatchLogs")
    assert proc.returncode == 0
    assert "이미 켜져 있습니다" in proc.stdout
    assert not [c for c in calls if c.split()[1] in
                {"put-resource-policy", "update-trace-segment-destination",
                 "update-indexing-rule"}]


def test_a_missing_region_is_refused_before_any_call(tmp_path):
    proc = subprocess.run(["sh", str(SCRIPT)], capture_output=True, text=True, timeout=30)
    assert proc.returncode != 0
    assert "usage" in proc.stderr
