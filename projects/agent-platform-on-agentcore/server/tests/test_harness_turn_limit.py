"""The harness's own turn limit, as the chat needs it for a confirmation card:
an answer after the limit runs nothing, so the card must not offer more time."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agents import harness_client  # noqa: E402
from agents.harness_client import HarnessClient  # noqa: E402

ARN = "arn:aws:bedrock-agentcore:us-east-1:1:harness/limit-1"


class Control:
    def __init__(self, harness=None, fail=False):
        self.harness, self.fail = harness or {}, fail

    def get_harness(self, harnessId):
        if self.fail:
            raise RuntimeError("no access")
        return {"harness": self.harness}


def client(control):
    harness_client._HARNESS_READS.pop(ARN, None)
    c = HarnessClient(harness_arn=ARN)
    c.control_client = control
    return c


def test_the_limit_is_read_from_the_harness():
    assert client(Control({"timeoutSeconds": 1800})).turn_limit_seconds() == 1800


def test_no_limit_or_an_unreadable_harness_is_none():
    assert client(Control({})).turn_limit_seconds() is None
    assert client(Control(fail=True)).turn_limit_seconds() is None
