"""A turn that read a knowledge base gets its answer checked against what it read.

Once, at the end of the turn, with the retrieve results as the source and the
turn's own question as the query. The note goes to the browser and is stored on
the message, the way the runtime's own verification notes are.
"""
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from models.common import StreamRequest  # noqa: E402
from services.streaming_service import StreamingService  # noqa: E402
from test_persisted_tool_call_status import ScriptedClient, StubThreadService  # noqa: E402

VALUES = {"messages": [{"id": "u1", "type": "human", "content": "국내 출장 일비는?"}]}


def tool_use(tool_use_id, name):
    return {"event": {"contentBlockStart": {"contentBlockIndex": 1, "start": {"toolUse": {"toolUseId": tool_use_id, "name": name}}}}}


def tool_result(tool_use_id, text, status="success"):
    return {"event": {"toolResult": {"toolUseId": tool_use_id, "result": [{"text": text}], "status": status}}}


def kb_turn(answer="하루 5만원입니다.", tool="kb-hr___Retrieve", status="success"):
    return [
        {"event": {"messageStart": {"id": "m1", "role": "assistant"}}},
        tool_use("tu-1", tool),
        {"event": {"contentBlockStop": {"contentBlockIndex": 1}}},
        {"event": {"messageStop": {"stopReason": "tool_use", "messageId": "m1"}}},
        tool_result("tu-1", "국내 출장 일비는 하루 5만원이다.", status),
        {"event": {"contentBlockDelta": {"delta": {"text": answer}}}},
        {"event": {"messageStop": {"stopReason": "end_turn", "messageId": "m1"}}},
    ]


class Grounding:
    configured = True

    def __init__(self, note=None):
        self.note = note or {"method": "grounding", "verdict": "WARN", "score": 0.1, "threshold": 0.7}
        self.calls = []

    def check(self, query, sources, answer):
        self.calls.append((query, list(sources), answer))
        return self.note


def run(events, grounding):
    threads = StubThreadService()
    client = ScriptedClient(events)
    service = StreamingService(thread_service=threads, agentcore_client=client)
    service._get_agent_client = lambda config=None: client
    service.grounding_service = grounding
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


def notes_in(frames):
    return [f["event"]["verification"] for f in frames if isinstance(f.get("event"), dict) and "verification" in f["event"]]


def test_the_answer_is_checked_once_against_what_was_retrieved():
    grounding = Grounding()
    run(kb_turn(), grounding)
    assert grounding.calls == [("국내 출장 일비는?", ["국내 출장 일비는 하루 5만원이다."], "하루 5만원입니다.")]


def test_the_note_reaches_the_browser_before_the_stream_ends():
    grounding = Grounding()
    frames, _ = run(kb_turn(), grounding)
    assert notes_in(frames) == [grounding.note]
    kinds = [f.get("event") for f in frames]
    assert kinds.index("end") > next(i for i, f in enumerate(frames) if isinstance(f.get("event"), dict) and "verification" in f["event"])


def test_the_note_is_stored_with_the_answer_for_a_reopened_thread():
    grounding = Grounding()
    _, messages = run(kb_turn(), grounding)
    answer = [m for m in messages if m.get("type") == "ai"][-1]
    assert answer["verifications"] == [grounding.note]


def test_a_turn_that_read_no_knowledge_base_is_not_checked():
    grounding = Grounding()
    frames, _ = run(kb_turn(tool="web___search"), grounding)
    assert grounding.calls == [] and notes_in(frames) == []


def test_a_retrieve_that_failed_is_not_a_source():
    grounding = Grounding()
    run(kb_turn(status="error"), grounding)
    assert grounding.calls == []


def test_no_note_when_the_check_has_nothing_to_say_or_is_not_configured():
    silent = Grounding()
    silent.note = None
    silent.check = lambda q, s, a: None
    frames, messages = run(kb_turn(), silent)
    assert notes_in(frames) == []
    assert all("verifications" not in m for m in messages)

    off = Grounding()
    off.configured = False
    run(kb_turn(), off)
    assert off.calls == []


def test_a_check_that_blows_up_does_not_fail_the_turn():
    broken = Grounding()

    def boom(q, s, a):
        raise RuntimeError("bedrock down")

    broken.check = boom
    frames, _ = run(kb_turn(), broken)
    assert frames[-1]["event"] == "end" and frames[-1]["data"] == {"status": "completed"}


def test_a_check_that_hangs_is_given_up_on_so_the_turn_can_end(monkeypatch):
    # The note is advisory; the thread stays busy until the stream ends, so a
    # slow Bedrock must not hold it.
    import time

    from services import streaming_service

    monkeypatch.setattr(streaming_service, "GROUNDING_TIMEOUT_SECONDS", 0.05)
    slow = Grounding()

    def hang(q, s, a):
        time.sleep(1.0)
        return slow.note

    slow.check = hang
    started = time.monotonic()
    frames, _ = run(kb_turn(), slow)
    ended_after = time.monotonic() - started
    assert frames[-1]["event"] == "end" and frames[-1]["data"] == {"status": "completed"}
    assert notes_in(frames) == []
    assert ended_after < 5
