"""A harness turn shows the person the question its hook is waiting on.

The hook Lambda writes the question to a table and blocks the harness; the
stream is silent meanwhile. The turn's stream reads the table once a second,
sends the card (`toolApprovalRequest`), and sends its outcome
(`toolApprovalResolved`) once the person — on this server task or another —
has answered. The outcome is stored on the tool call so a reopened thread still
says what happened.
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
from models.common import StreamRequest  # noqa: E402
from services import streaming_service as streaming_module  # noqa: E402
from services.streaming_service import StreamingService  # noqa: E402
from test_persisted_tool_call_status import StubThreadService  # noqa: E402

VALUES = {"messages": [{"id": "u1", "type": "human", "content": "빌드 폴더 지워줘"}]}
HARNESS_ARN = "arn:aws:bedrock-agentcore:us-east-1:1:harness/h-1"
SID = AgentCoreClient._session_id("t-1")
CARD = {"toolCallId": "tu-1", "toolName": "shell", "toolType": "builtin",
        "input": '{"command": "rm -rf build"}', "inputTruncated": False, "expiresAt": 2_000_000_000}


class Approvals:
    """ToolApprovalService as the stream uses it, scripted by the test."""

    configured = True

    def __init__(self, patterns=("@builtin",)):
        self._patterns = list(patterns)
        self.open = []          # what pending() returns
        self.outcomes = {}      # tool call id -> outcome
        self.calls = []
        self.fail_pending = False

    def patterns(self, harness_arn):
        self.calls.append(("patterns", harness_arn))
        return list(self._patterns)

    def listen(self, session_id, harness_arn, *, owner_sub, run_id, ttl_seconds=60):
        assert harness_arn == HARNESS_ARN
        self.calls.append(("listen", session_id))

    def stop_listening(self, session_id, *, run_id):
        self.calls.append(("stop_listening", session_id))

    def pending(self, session_id, harness_arn, verified_only=True, *, run_id):
        assert harness_arn == HARNESS_ARN
        # The stream decides what counts: it reads every open question and
        # verifies the ones whose tool call it has seen.
        assert verified_only is False
        self.calls.append(("pending", session_id))
        if self.fail_pending:
            raise RuntimeError("table unreachable")
        return [dict(c) for c in self.open]

    def verify(self, session_id, tool_call_id, owner_sub, *, run_id):
        self.calls.append(("verify", tool_call_id))
        return True

    def outcome(self, session_id, tool_call_id):
        return self.outcomes.get(tool_call_id)

    def deny_all_pending(self, session_id, *, run_id):
        self.calls.append(("deny_all_pending", session_id))

    def names(self):
        return [c[0] for c in self.calls]


class Harness(HarnessClient):
    """A harness stream: events, with pauses where its hook would be waiting.
    A callable in the script runs at that point (the person answering)."""

    def __init__(self, script):
        super().__init__(harness_arn=HARNESS_ARN)
        self.script = script

    def turn_limit_seconds(self):
        return None  # no GetHarness from a test

    async def execute_stream(self, thread_id, values, config=None, actor_id=None):
        for step in self.script:
            if callable(step):
                step()
                await asyncio.sleep(0.08)  # silence: several polls fit in here
            else:
                yield step


class Runtime:
    def __init__(self, script):
        self.script = script

    async def execute_stream(self, thread_id, values, config=None, actor_id=None):
        for step in self.script:
            if not callable(step):
                yield step


START = {"event": {"messageStart": {"id": "m1", "role": "assistant"}}}
TOOL = {"event": {"contentBlockStart": {"contentBlockIndex": 1, "start": {"toolUse": {"toolUseId": "tu-1", "name": "shell"}}}}}
TOOL_STOP = {"event": {"contentBlockStop": {"contentBlockIndex": 1}}}
RESULT = {"event": {"toolResult": {"toolUseId": "tu-1", "result": [{"text": "removed"}], "status": "success"}}}
TEXT = {"event": {"contentBlockDelta": {"delta": {"text": "지웠습니다."}}}}
STOP = {"event": {"messageStop": {"stopReason": "end_turn", "messageId": "m1"}}}


def turn(approvals, during_wait=None, after_wait=None):
    """A turn whose tool waits on the hook. `during_wait` runs when the hook
    starts waiting, `after_wait` when the person has answered."""
    def asked():
        approvals.open = [CARD]
        if during_wait:
            during_wait()

    def answered():
        approvals.open = []
        if after_wait:
            after_wait()

    return [START, TOOL, TOOL_STOP, asked, answered, RESULT, TEXT, STOP]


@pytest.fixture(autouse=True)
def fast_polls(monkeypatch):
    monkeypatch.setattr(streaming_module, "APPROVAL_POLL_SECONDS", 0.01)


def run(script, approvals, client_cls=Harness):
    threads = StubThreadService()
    client = client_cls(script)
    service = StreamingService(thread_service=threads, agentcore_client=client)
    service._get_agent_client = lambda config=None: client
    service.tool_approval_service = approvals
    frames = []

    async def scenario():
        response = await service.stream_thread_execution("t-1", StreamRequest(values=VALUES))
        async for chunk in response.body_iterator:
            text = chunk.decode() if isinstance(chunk, bytes) else chunk
            for line in text.splitlines():
                if line.startswith("data: "):
                    frames.append(json.loads(line[6:]))

    asyncio.run(scenario())
    return frames, threads.repository.messages


def of(frames, kind):
    return [f["event"][kind] for f in frames if isinstance(f.get("event"), dict) and kind in f["event"]]


def stored_call(messages):
    return [tc for m in messages for tc in (m.get("tool_calls") or [])][0]


def test_the_question_reaches_the_chat_once():
    approvals = Approvals()
    frames, _ = run(turn(approvals, after_wait=lambda: approvals.outcomes.update({"tu-1": "allowed"})), approvals)
    assert of(frames, "toolApprovalRequest") == [CARD]


def test_the_answer_reaches_the_chat_and_is_stored_on_the_tool_call():
    approvals = Approvals()
    frames, messages = run(turn(approvals, after_wait=lambda: approvals.outcomes.update({"tu-1": "allowed_for_thread"})), approvals)
    assert of(frames, "toolApprovalResolved") == [{"toolCallId": "tu-1", "decision": "allowed_for_thread"}]
    assert stored_call(messages)["approval"] == "allowed_for_thread"
    kinds = [next(iter(f["event"])) for f in frames if isinstance(f.get("event"), dict)]
    assert kinds.index("toolApprovalRequest") < kinds.index("toolApprovalResolved")
    assert frames[-1]["event"] == "end"


def test_a_refusal_is_stored_too():
    approvals = Approvals()
    _, messages = run(turn(approvals, after_wait=lambda: approvals.outcomes.update({"tu-1": "denied"})), approvals)
    assert stored_call(messages)["approval"] == "denied"


def test_an_answer_seen_only_as_the_stream_ends_is_still_reported():
    approvals = Approvals()

    def asked():
        approvals.open = [CARD]

    def answered_at_the_very_end():
        approvals.open = []
        approvals.outcomes["tu-1"] = "expired"

    frames, _ = run([START, TOOL, TOOL_STOP, asked, TEXT, STOP, answered_at_the_very_end], approvals)
    assert of(frames, "toolApprovalResolved") == [{"toolCallId": "tu-1", "decision": "expired"}]


def test_the_turn_says_it_is_listening_and_stops_saying_so():
    approvals = Approvals()
    run(turn(approvals), approvals)
    names = approvals.names()
    assert names[0] == "patterns" and approvals.calls[0] == ("patterns", HARNESS_ARN)
    assert ("listen", SID) in approvals.calls
    assert names.index("listen") < names.index("pending")
    assert names[-1] == "stop_listening"


def test_a_harness_with_nothing_marked_is_left_alone():
    approvals = Approvals(patterns=())
    frames, _ = run(turn(approvals), approvals)
    assert approvals.names() == ["patterns"]
    assert not of(frames, "toolApprovalRequest")


def test_a_runtime_agent_is_left_alone():
    approvals = Approvals()
    run(turn(approvals), approvals, client_cls=Runtime)
    assert approvals.calls == []


def test_where_confirmation_is_not_deployed_the_stream_is_unchanged():
    off = Approvals()
    off.configured = False
    with_service, _ = run(turn(off), off)
    assert off.calls == []
    threads_frames, _ = run([START, TOOL, TOOL_STOP, RESULT, TEXT, STOP], None)
    strip = lambda frames: [f for f in frames if f.get("event") != "thread_created"]  # noqa: E731
    assert [json.dumps(f, sort_keys=True) for f in strip(with_service)] == \
           [json.dumps(f, sort_keys=True) for f in strip(threads_frames)]


def test_a_table_that_cannot_be_read_does_not_end_the_turn():
    approvals = Approvals()
    approvals.fail_pending = True
    frames, messages = run(turn(approvals), approvals)
    assert frames[-1]["event"] == "end" and frames[-1]["data"] == {"status": "completed"}
    assert not of(frames, "error")
    assert [m for m in messages if m.get("type") == "ai"][-1]["content"] == "지웠습니다."
    assert approvals.names()[-1] == "stop_listening"


def test_patterns_that_cannot_be_read_do_not_end_the_turn_either():
    approvals = Approvals()
    approvals.patterns = lambda arn: (_ for _ in ()).throw(RuntimeError("table unreachable"))
    frames, _ = run(turn(approvals), approvals)
    assert frames[-1]["event"] == "end"


def test_a_stopped_turn_releases_the_waiting_hook_and_stores_the_refusal():
    approvals = Approvals()
    threads = StubThreadService()
    reached = asyncio.Event()

    class Waiting(Harness):
        async def execute_stream(self, thread_id, values, config=None, actor_id=None):
            for step in (START, TOOL, TOOL_STOP):
                yield step
            approvals.open = [CARD]
            reached.set()
            await asyncio.sleep(30)  # the hook waits for the person

    client = Waiting([])
    service = StreamingService(thread_service=threads, agentcore_client=client)
    service._get_agent_client = lambda config=None: client
    service.tool_approval_service = approvals

    async def scenario():
        response = await service.stream_thread_execution("t-1", StreamRequest(values=VALUES))
        iterator = response.body_iterator.__aiter__()
        seen_card = False
        while not seen_card:
            chunk = await iterator.__anext__()
            text = chunk.decode() if isinstance(chunk, bytes) else chunk
            seen_card = "toolApprovalRequest" in text
        await iterator.aclose()  # Stop

    asyncio.run(scenario())
    assert ("deny_all_pending", SID) in approvals.calls
    assert approvals.names()[-1] == "stop_listening"
    assert stored_call(threads.repository.messages)["approval"] == "denied"
    # A reopened thread must not show a tool that never ran as completed.
    assert stored_call(threads.repository.messages)["status"] == "interrupted"


class LimitedHarness(Harness):
    """A harness with a turn limit (GetHarness `timeoutSeconds`)."""

    limit = 600

    def turn_limit_seconds(self):
        return self.limit


def test_the_card_never_promises_more_time_than_the_turn_has(monkeypatch):
    """Measured on a probe harness: an answer that arrives after the turn limit
    runs nothing — the harness refuses the tool and ends with timeout_exceeded.
    So the card's deadline is the earlier of the hook's and the turn's."""
    import time as _time

    approvals = Approvals()
    before = int(_time.time())
    frames, _ = run(turn(approvals, after_wait=lambda: approvals.outcomes.update({"tu-1": "allowed"})),
                    approvals, client_cls=LimitedHarness)
    shown = of(frames, "toolApprovalRequest")[0]["expiresAt"]
    assert before + 590 <= shown <= int(_time.time()) + 600
    assert shown < CARD["expiresAt"]


def test_a_question_still_open_when_the_turn_runs_out_is_lapsed(monkeypatch):
    approvals = Approvals()
    approvals.expire_pending = lambda sid, **kw: approvals.calls.append(("expire_pending", sid))
    monkeypatch.setattr(LimitedHarness, "limit", 0)
    run(turn(approvals), approvals, client_cls=LimitedHarness)
    assert ("expire_pending", SID) in approvals.calls


def test_a_harness_whose_limit_cannot_be_read_keeps_the_hooks_deadline():
    class Unreadable(Harness):
        def turn_limit_seconds(self):
            return None

    approvals = Approvals()
    frames, _ = run(turn(approvals), approvals, client_cls=Unreadable)
    assert of(frames, "toolApprovalRequest")[0]["expiresAt"] == CARD["expiresAt"]


def test_a_slow_table_does_not_hold_back_the_turns_own_events(monkeypatch):
    # A throttled or unreachable table answers after seconds, not at once.
    import time as _time
    monkeypatch.setattr(streaming_module, "APPROVAL_FINAL_POLL_SECONDS", 0.05)

    class SlowWatch:
        def saw(self, tool_use_id):
            pass

        async def poll(self):
            await asyncio.sleep(0.5)
            return []

    async def source():
        for n in range(4):
            yield n

    async def scenario():
        started, seen = _time.monotonic(), []
        async for item in streaming_module._with_approvals(source(), SlowWatch()):
            seen.append((item, _time.monotonic() - started))
        return seen, _time.monotonic() - started

    seen, total = asyncio.run(scenario())
    assert [item for item, _ in seen] == [0, 1, 2, 3]
    assert max(at for _, at in seen) < 0.2
    assert total < 0.4  # the end of the turn does not wait for the table either


def test_a_failed_turn_releases_the_hook_without_blocking_the_server():
    import threading
    approvals = Approvals()
    released_on = []
    approvals.deny_all_pending = lambda sid, **kw: released_on.append(threading.current_thread())

    class Failing(Harness):
        async def execute_stream(self, thread_id, values, config=None, actor_id=None):
            for step in (START, TOOL, TOOL_STOP):
                yield step
            raise RuntimeError("runtime 500")

    run([], approvals, client_cls=Failing)
    assert released_on and released_on[0] is not threading.main_thread()


# --- only a question about a tool call this stream carried is shown ---------------

FORGED = {**CARD, "toolCallId": "forged"}


def test_a_question_the_stream_never_announced_is_not_shown():
    """Whoever holds a harness role can invoke the hook with this session's id.
    The row it writes has a tool call id the harness never streamed."""
    approvals = Approvals()

    def forge():
        approvals.open = [FORGED]

    frames, _ = run([START, forge, TEXT, STOP], approvals)
    assert of(frames, "toolApprovalRequest") == []
    assert ("verify", "forged") not in approvals.calls


def test_a_question_is_shown_once_its_tool_use_appears_in_the_stream():
    approvals = Approvals()
    frames, _ = run(turn(approvals), approvals)
    assert [c["toolCallId"] for c in of(frames, "toolApprovalRequest")] == ["tu-1"]
    assert approvals.calls.count(("verify", "tu-1")) == 1


def test_a_question_that_lands_before_its_tool_use_is_shown_after_it():
    approvals = Approvals()

    def early():
        approvals.open = [CARD]

    def answered():
        approvals.open = []

    frames, _ = run([START, early, TOOL, TOOL_STOP, lambda: None, answered, RESULT, TEXT, STOP], approvals)
    assert [c["toolCallId"] for c in of(frames, "toolApprovalRequest")] == ["tu-1"]


def test_a_question_that_could_not_be_verified_is_not_shown():
    approvals = Approvals()
    approvals.verify = lambda session_id, tool_call_id: False  # answered or gone meanwhile
    frames, _ = run(turn(approvals), approvals)
    assert of(frames, "toolApprovalRequest") == []
