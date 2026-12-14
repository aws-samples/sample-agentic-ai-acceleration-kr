"""A turn carries a pass for the person in the chat.

Before the agent is called the server writes who is talking
(services/turn_pass_service.py) and hands the agent the session's pass key; the
gate Lambda on every gateway checks each tool call against it. The pass is
renewed while the turn runs and removed when it ends, however it ends.
"""
import asyncio
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agents.agentcore_client import AgentCoreClient  # noqa: E402
from agents.harness_client import HarnessClient  # noqa: E402
from core.auth import AuthUser  # noqa: E402
from models.common import StreamRequest  # noqa: E402
from services import streaming_service as streaming_module  # noqa: E402
from services.streaming_service import StreamingService  # noqa: E402
from services.turn_pass_service import PassUnavailable  # noqa: E402
from test_persisted_tool_call_status import StubThreadService  # noqa: E402

VALUES = {"messages": [{"id": "u1", "type": "human", "content": "안녕"}]}
HARNESS_ARN = "arn:aws:bedrock-agentcore:us-east-1:1:harness/h-1"
RUNTIME_ARN = "arn:aws:bedrock-agentcore:us-east-1:1:runtime/r-1"
SID = AgentCoreClient._session_id("t-1")
USER = AuthUser(sub="u1", username="u1", groups=["team:dx"])

START = {"event": {"messageStart": {"id": "m1", "role": "assistant"}}}
TEXT = {"event": {"contentBlockDelta": {"delta": {"text": "네."}}}}
STOP = {"event": {"messageStop": {"stopReason": "end_turn", "messageId": "m1"}}}


class Passes:
    """TurnPassService as the stream uses it; every call lands in `log`."""

    def __init__(self, log, configured=True, enforcing=False, fail_issue=False, renewals=()):
        self.log, self.configured, self.enforcing = log, configured, enforcing
        self.fail_issue, self.renewals = fail_issue, list(renewals)

    def issue(self, **kwargs):
        self.log.append(("issue", kwargs))
        if self.fail_issue:
            raise PassUnavailable("table down")
        return "KEY"

    def renew(self, session_id, turn_id):
        self.log.append(("renew", session_id, turn_id))
        answer = self.renewals.pop(0) if self.renewals else True
        if isinstance(answer, Exception):
            raise answer
        return answer

    def revoke(self, session_id, turn_id):
        self.log.append(("revoke", session_id, turn_id))


class Harness(HarnessClient):
    def __init__(self, log, script=(START, TEXT, STOP), pause=0.0):
        super().__init__(harness_arn=HARNESS_ARN)
        self.log, self.script, self.pause = log, script, pause

    def turn_context(self, harness_arn, qualifier=None):
        return {"harness_id": "h-1", "role_name": "bap-harness-dx", "gateway_ids": ["gw-a"]}

    async def execute_stream(self, thread_id, values, config=None, actor_id=None, pass_key=None):
        self.log.append(("execute", pass_key))
        yield self.script[0]
        if self.pause:
            await asyncio.sleep(self.pause)
        for step in self.script[1:]:
            yield step


class Failing(Harness):
    async def execute_stream(self, thread_id, values, config=None, actor_id=None, pass_key=None):
        self.log.append(("execute", pass_key))
        yield START
        raise RuntimeError("model error")


class Runtime:
    """Not a HarnessClient: the runtime path."""

    def __init__(self, log):
        self.log = log

    async def execute_stream(self, thread_id, values, config=None, actor_id=None, pass_key=None):
        self.log.append(("execute", pass_key))
        for step in (START, TEXT, STOP):
            yield step


class OldClient:
    """A client written before passes existed."""

    def __init__(self, log):
        self.log = log

    async def execute_stream(self, thread_id, values, config=None, actor_id=None):
        self.log.append(("execute", None))
        for step in (START, TEXT, STOP):
            yield step


def run(client, passes, caller=USER, stop_after=None):
    threads = StubThreadService()
    service = StreamingService(thread_service=threads, agentcore_client=client)
    service._get_agent_client = lambda config=None: client
    if passes is not None:
        service.turn_pass_service = passes
    frames = []

    async def scenario():
        response = await service.stream_thread_execution(
            "t-1", StreamRequest(values=VALUES), owner_sub="u1", caller=caller)
        iterator = response.body_iterator.__aiter__()
        async for chunk in iterator:
            text = chunk.decode() if isinstance(chunk, bytes) else chunk
            for line in text.splitlines():
                if line.startswith("data: "):
                    frames.append(json.loads(line[6:]))
            if stop_after and stop_after in text:
                service.run_broker.cancel("t-1")
        await asyncio.sleep(0.05)  # let the cancelled run finish its handlers

    asyncio.run(scenario())
    return frames


def names(log):
    return [entry[0] for entry in log]


def errors(frames):
    return [f["data"]["error"] for f in frames if f.get("event") == "error"]


@pytest.fixture(autouse=True)
def runtime_role(monkeypatch):
    monkeypatch.setattr(streaming_module, "IDENTITY_GATE_RUNTIME_ROLE", "arn:aws:iam::1:role/bap-agent-runtime")


# --- the two agent clients ----------------------------------------------------

def test_the_runtime_payload_carries_the_pass_key_only_when_there_is_one():
    client = AgentCoreClient(agent_runtime_arn=RUNTIME_ARN, region_name="us-east-1")
    assert json.loads(client._prepare_payload(VALUES["messages"], pass_key="KEY"))["pass_key"] == "KEY"
    assert "pass_key" not in json.loads(client._prepare_payload(VALUES["messages"]))


class StubAgentCore:
    def invoke_harness(self, **params):
        self.params = params
        return {"stream": []}


def _invoke_harness(**kwargs):
    client = HarnessClient(harness_arn=HARNESS_ARN, region_name="us-east-1")
    client._tools_override = lambda *a, **k: None
    client._stored_model_override = lambda *a, **k: None
    stub = StubAgentCore()
    client.agentcore_client = stub

    async def drain():
        async for _ in client.execute_stream(thread_id="t-1", values=VALUES, config={}, actor_id="u1", **kwargs):
            pass

    asyncio.run(drain())
    return stub.params


def test_invoke_harness_carries_the_pass_key_as_baggage():
    assert _invoke_harness(pass_key="KEY")["baggage"] == "platform.pass=KEY"
    assert "baggage" not in _invoke_harness()


class StubControl:
    def __init__(self):
        self.reads = 0

    def get_harness_endpoint(self, harnessId, endpointName):
        self.endpoint_name = endpointName
        return {"endpoint": {"liveVersion": "2", "targetVersion": "3"}}

    def get_harness(self, harnessId, harnessVersion):
        assert harnessVersion == "2"
        self.reads += 1
        return {"harness": {
            "executionRoleArn": "arn:aws:iam::1:role/bap/teams/bap-harness-dx",
            "tools": [
                {"type": "agentcore_gateway", "name": "a",
                 "config": {"agentCoreGateway": {"gatewayArn": "arn:aws:bedrock-agentcore:us-east-1:1:gateway/gw-a"}}},
                {"type": "agentcore_gateway", "name": "b",
                 "config": {"agentCoreGateway": {"gatewayArn": "arn:aws:bedrock-agentcore:us-east-1:1:gateway/gw-b"}}},
                {"type": "agentcore_browser", "name": "browser"},
            ],
        }}


def test_turn_context_reads_the_role_name_and_attached_gateways():
    arn = "arn:aws:bedrock-agentcore:us-east-1:1:harness/h-ctx"
    client = HarnessClient(harness_arn=arn, region_name="us-east-1")
    client.control_client = StubControl()
    context = client.turn_context(arn, None)
    assert context == {"harness_id": "h-ctx", "role_name": "bap-harness-dx", "gateway_ids": ["gw-a", "gw-b"]}


def test_turn_context_reads_the_harness_fresh_every_turn():
    """A gateway attached a moment ago must be in the next turn's pass: a stale
    read gets its tools refused under enforce."""
    arn = "arn:aws:bedrock-agentcore:us-east-1:1:harness/h-fresh"
    client = HarnessClient(harness_arn=arn, region_name="us-east-1")
    client.control_client = StubControl()
    client.turn_context(arn, None)
    client.turn_context(arn, None)
    assert client.control_client.reads == 2


# --- the turn -----------------------------------------------------------------

def test_a_harness_turn_issues_a_pass_before_the_agent_is_called_and_revokes_it_after():
    log = []
    run(Harness(log), Passes(log))
    assert names(log) == ["issue", "execute", "revoke"]
    issued = log[0][1]
    assert issued["session_id"] == SID and issued["user"] is USER and issued["thread_id"] == "t-1"
    assert issued["agent"] == {"kind": "harness", "id": "h-1", "record_id": ""}
    assert issued["principal_role"] == "bap-harness-dx" and issued["attached_gateway_ids"] == ["gw-a"]
    assert log[1] == ("execute", "KEY")
    assert log[2] == ("revoke", SID, issued["turn_id"]) and issued["turn_id"]


def test_a_runtime_turn_is_bound_to_the_runtime_role_and_the_platform_gateway():
    log = []
    run(Runtime(log), Passes(log))
    issued = log[0][1]
    assert issued["principal_role"] == "arn:aws:iam::1:role/bap-agent-runtime"
    assert issued["attached_gateway_ids"] == [] and issued["agent"]["kind"] == "runtime"
    assert log[1] == ("execute", "KEY")


def test_the_pass_is_revoked_when_the_turn_fails_and_when_it_is_stopped():
    log = []
    frames = run(Failing(log), Passes(log))
    assert errors(frames) and names(log)[-1] == "revoke"

    log = []
    run(Harness(log, pause=5), Passes(log), stop_after="messageStart")
    assert names(log) == ["issue", "execute", "revoke"]


def test_under_enforce_a_turn_does_not_start_without_a_pass():
    log = []
    frames = run(Harness(log), Passes(log, enforcing=True, fail_issue=True))
    assert names(log) == ["issue"]
    assert errors(frames) == ["사용자 확인 정보를 준비하지 못해 대화를 시작할 수 없습니다. 잠시 후 다시 시도해 주세요."]


def test_under_enforce_a_turn_without_a_known_person_does_not_start():
    log = []
    frames = run(Harness(log), Passes(log, enforcing=True), caller=None)
    assert log == [] and len(errors(frames)) == 1


def test_under_log_only_a_turn_runs_without_a_pass():
    log = []
    frames = run(Harness(log), Passes(log, fail_issue=True))
    assert names(log) == ["issue", "execute"] and log[1] == ("execute", None)
    assert not errors(frames)


def test_a_blocked_person_s_turn_is_cancelled(monkeypatch):
    monkeypatch.setattr(streaming_module, "PASS_RENEW_SECONDS", 0.02)
    log = []
    frames = run(Harness(log, pause=5), Passes(log, renewals=[False]))
    assert names(log) == ["issue", "execute", "renew", "revoke"]
    assert not any("contentBlockDelta" in json.dumps(f) for f in frames)


def test_one_failed_renewal_does_not_end_the_turn(monkeypatch):
    monkeypatch.setattr(streaming_module, "PASS_RENEW_SECONDS", 0.02)
    log = []
    frames = run(Harness(log, pause=0.15), Passes(log, renewals=[RuntimeError("table down")]))
    assert names(log).count("renew") >= 2 and names(log)[-1] == "revoke"
    assert any("contentBlockDelta" in json.dumps(f) for f in frames) and not errors(frames)


def test_without_the_feature_nothing_changes():
    log = []
    run(OldClient(log), None)
    assert log == [("execute", None)]
    log = []
    run(OldClient(log), Passes(log, configured=False))
    assert log == [("execute", None)]


# --- deferred minors ----------------------------------------------------------

def test_a_turn_stopped_while_its_pass_is_being_written_still_removes_it():
    from services.streaming_service import _PassWatch
    calls = []

    class Service:
        def revoke(self, session_id, turn_id):
            calls.append("revoke")

    def issue():
        watch.stop()            # Stop lands while the write is in flight
        calls.append("issued")
        return "KEY"

    watch = _PassWatch(Service(), session_id="s", turn_id="t", issue=issue, on_blocked=lambda: None)
    watch.start()
    assert calls[-1] == "revoke" and calls.index("issued") < len(calls) - 1


def test_ending_a_turn_does_not_hold_the_event_loop_on_a_slow_table():
    import threading
    import time as _time
    from services.streaming_service import _PassWatch
    done = threading.Event()

    class Service:
        def revoke(self, session_id, turn_id):
            _time.sleep(0.3)
            done.set()

    async def scenario():
        watch = _PassWatch(Service(), session_id="s", turn_id="t", issue=lambda: "KEY",
                           on_blocked=lambda: None)
        watch.start()
        began = _time.monotonic()
        watch.stop_soon()
        return _time.monotonic() - began

    assert asyncio.run(scenario()) < 0.1
    assert done.wait(2)


def test_turn_context_selects_the_client_endpoint_and_requires_a_live_version():
    client = HarnessClient(harness_arn=HARNESS_ARN, qualifier="Stable")
    client.control_client = StubControl()
    client.turn_context(HARNESS_ARN)
    assert client.control_client.endpoint_name == "Stable"
    client.control_client.get_harness_endpoint = lambda **kwargs: {"endpoint": {"targetVersion": "3"}}
    with pytest.raises(ValueError, match="no live version"):
        client.turn_context(HARNESS_ARN, "Candidate")
