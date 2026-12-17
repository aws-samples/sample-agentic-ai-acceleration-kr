"""Check that a sandbox enforces the tasks' network_mode = "no-network": outbound connections fail while the task
data is readable. Uses training.harness.TimedBashEnv, so the sandbox is created exactly as in training.

    python3 bench/egress_check.py --sandbox e2b
    python3 bench/egress_check.py --sandbox agentcore
"""

import argparse
import asyncio
import glob
import re

from training.harness import TimedBashEnv

SANDBOXES = {"e2b": "e2b", "agentcore": "harbor_agentcore.environment:AgentCoreEnvironment"}
NETWORK_TARGETS = [
    ("https", "https://example.com"),
    ("pypi", "https://pypi.org"),
    ("s3", "https://s3.us-west-2.amazonaws.com/aws-codedeploy-us-west-2/latest/install"),
]


def egress_blocked(target: str, return_code: int, output: str) -> bool:
    # curl reports 000 with zero connect time on DNS failure, connect failure or a pre-connect timeout.
    # A timeout after TCP connected, a missing curl result, or a sandbox command failure is inconclusive.
    if return_code in (6, 7, 28):
        return output == "000 0.000000"
    # The isolated AgentCore subnet can reach S3 through an endpoint that denies this public object.
    return target == "s3" and return_code == 0 and re.fullmatch(r"403 \d+\.\d{6}", output) is not None


async def main(sandbox: str) -> int:
    env = TimedBashEnv(environment_type=SANDBOXES[sandbox])
    await env._start(sorted(glob.glob("tasks/train/*"))[0])
    if env._broken:
        print("sandbox did not start:", env._broken)
        return 1
    try:
        print("network policy:", env._env.network_policy.network_mode.value)
        blocked = True
        for name, url in NETWORK_TARGETS:
            cmd = f"curl -q -sS -m 8 -r 0-10 -o /dev/null -w '%{{http_code}} %{{time_connect}}' {url}"
            result = await env._env.exec(cmd, timeout_sec=30)
            output = (result.stdout or "").strip()
            print(f"{name:6s} -> rc={result.return_code} {output} {(result.stderr or '')[:160]}")
            if not egress_blocked(name, result.return_code, output):
                blocked = False

        result = await env._env.exec(
            "find -L /home/user/input -maxdepth 1 -type f -readable -print -quit", timeout_sec=30
        )
        data_readable = result.return_code == 0 and bool((result.stdout or "").strip())
        print(f"data   -> rc={result.return_code} {(result.stdout or result.stderr or '')[:160]}")
    finally:
        await env._stop()
    print("egress blocked:", blocked, "| data readable:", data_readable)
    return 0 if blocked and data_readable else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--sandbox", choices=sorted(SANDBOXES), required=True)
    raise SystemExit(asyncio.run(main(ap.parse_args().sandbox)))
