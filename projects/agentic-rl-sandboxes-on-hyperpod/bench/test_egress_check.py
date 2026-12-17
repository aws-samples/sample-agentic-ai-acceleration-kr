import io
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from bench import egress_check


class EgressCheckTest(unittest.IsolatedAsyncioTestCase):
    async def test_training_gate(self):
        # Each tuple contains the sandbox command exit code and curl's HTTP status and TCP connect time.
        dns_blocked = (6, "000 0.000000")
        connect_timeout = (28, "000 0.000000")
        s3_denied = (0, "403 0.001234")
        data = (0, "/home/user/input/sample.csv")
        cases = [
            ("isolated E2B", [dns_blocked] * 3 + [data], 0),
            ("isolated AgentCore", [connect_timeout, (7, "000 0.000000"), s3_denied, data], 0),
            ("sandbox command timeout", [(124, "")] * 3 + [data], 1),
            ("missing curl output", [(28, ""), dns_blocked, s3_denied, data], 1),
            ("missing curl", [(127, ""), dns_blocked, s3_denied, data], 1),
            ("HTTPS connected", [(0, "200 0.001234"), dns_blocked, s3_denied, data], 1),
            ("PyPI denied after connecting", [dns_blocked, s3_denied, s3_denied, data], 1),
            ("timeout after TCP connect", [(28, "000 0.001234"), dns_blocked, s3_denied, data], 1),
            ("public S3 object readable", [dns_blocked, dns_blocked, (0, "206 0.001234"), data], 1),
            ("missing data directory", [dns_blocked, dns_blocked, s3_denied, (1, "")], 1),
            ("empty data directory", [dns_blocked, dns_blocked, s3_denied, (0, "")], 1),
        ]
        for name, results, expected in cases:
            with self.subTest(name=name), patch.object(egress_check, "TimedBashEnv") as factory:
                env = factory.return_value
                env._start = AsyncMock()
                env._stop = AsyncMock()
                env._broken = None
                env._env.exec = AsyncMock(side_effect=[
                    SimpleNamespace(return_code=rc, stdout=out, stderr="diagnostic") for rc, out in results
                ])
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(await egress_check.main("agentcore"), expected)
                env._stop.assert_awaited_once()
