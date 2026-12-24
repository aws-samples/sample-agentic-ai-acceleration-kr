"""
A turn is saved while it runs, not only when it ends.

Every ending the process can see (finish, failure, Stop, a redeploy) already
stores the partial answer. A task that is killed outright runs none of those
handlers, and a harness sends its one `messageStop` at the very end of a tool
loop that can take many minutes — so the whole turn was lost with the task.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import services.streaming_service as streaming  # noqa: E402
from models.common import StreamRequest  # noqa: E402
from tests.test_interrupted_turn_is_persisted import VALUES, service_with, stored_messages  # noqa: E402


def text(value):
    return {"event": {"contentBlockDelta": {"delta": {"text": value}}}}


PRELUDE = [
    {"event": {"messageStart": {"id": "m-1"}}},
    text("Building"),
    {"event": {"contentBlockStart": {"start": {"toolUse": {"toolUseId": "tu-1", "name": "shell"}}}}},
    {"event": {"contentBlockDelta": {"delta": {"toolUse": {"input": '{"command": "npm run build"}'}}}}},
    {"event": {"contentBlockStop": {}}},
]


class Client:
    """Plays its events, then goes silent like a harness inside a long tool call."""

    def __init__(self, events, hang=True):
        self.events, self.hang = events, hang

    async def execute_stream(self, thread_id, values, config=None, actor_id=None):
        for event in self.events:
            yield event
        if self.hang:
            await asyncio.sleep(3600)


def snapshot_mid_turn(monkeypatch, events, *, interval=0.0, heartbeat=0.02, fail=False, seconds=0.2):
    """The stored messages while the turn is still running, and the write count.

    Read before anything is cancelled: that is all a killed task leaves."""
    monkeypatch.setattr(streaming, "CHECKPOINT_INTERVAL_SECONDS", interval)
    monkeypatch.setattr(streaming, "HEARTBEAT_INTERVAL_SECONDS", heartbeat)
    service, threads = service_with(Client(events))
    if fail:
        def broken(thread_id, thread):
            raise RuntimeError("table unavailable")

    async def scenario():
        response = await service.stream_thread_execution("t-1", StreamRequest(values=VALUES))
        frames = []

        async def read():
            async for frame in response.body_iterator:
                frames.append(frame)

        if fail:
            threads.repository.update = broken
        reader = asyncio.create_task(read())
        await asyncio.sleep(seconds)
        found = [dict(m) for m in stored_messages(threads)]
        writes = threads.repository.writes
        run = service.run_broker.get("t-1")
        alive = run is not None and not run.done
        await service.run_broker.shutdown()
        await reader
        return found, writes, alive, frames

    return asyncio.run(scenario())


def test_a_running_turn_is_already_in_the_store(monkeypatch):
    found, _, alive, _ = snapshot_mid_turn(monkeypatch, PRELUDE)
    assert alive
    ai = [m for m in found if m.get("type") == "ai"]
    assert len(ai) == 1, "one turn is one message, however often it is saved"
    assert ai[0]["content"] == "Building"
    assert ai[0]["tool_calls"][0]["args"] == {"command": "npm run build"}


def test_a_call_still_running_is_not_stored_as_completed(monkeypatch):
    """If the task dies now, a reopened thread must not claim the build finished."""
    found, _, _, _ = snapshot_mid_turn(monkeypatch, PRELUDE)
    call = [m for m in found if m.get("type") == "ai"][0]["tool_calls"][0]
    assert call["status"] == "interrupted"


def test_a_call_with_its_result_is_stored_as_completed(monkeypatch):
    done = {"event": {"toolResult": {"toolUseId": "tu-1", "result": "ok", "status": "success"}}}
    found, _, _, _ = snapshot_mid_turn(monkeypatch, [*PRELUDE, done])
    call = [m for m in found if m.get("type") == "ai"][0]["tool_calls"][0]
    assert (call["status"], call["result"]) == ("completed", "ok")


def test_silence_does_not_rewrite_an_unchanged_turn(monkeypatch):
    """Each save rewrites the whole conversation row, so it needs a reason."""
    _, early, _, _ = snapshot_mid_turn(monkeypatch, PRELUDE, seconds=0.15)
    _, late, _, _ = snapshot_mid_turn(monkeypatch, PRELUDE, seconds=0.6)
    assert late == early


def test_saves_wait_for_the_interval(monkeypatch):
    found, _, alive, _ = snapshot_mid_turn(monkeypatch, PRELUDE, interval=60)
    assert alive
    assert [m for m in found if m.get("type") == "ai"] == []


def test_a_failed_save_does_not_end_the_turn(monkeypatch):
    _, _, alive, frames = snapshot_mid_turn(monkeypatch, PRELUDE, fail=True)
    assert alive
    assert not any('"error"' in frame for frame in frames)


def test_the_finished_turn_replaces_its_checkpoint(monkeypatch):
    monkeypatch.setattr(streaming, "CHECKPOINT_INTERVAL_SECONDS", 0.0)
    events = [*PRELUDE,
              {"event": {"toolResult": {"toolUseId": "tu-1", "result": "ok", "status": "success"}}},
              text(" done"), {"event": {"messageStop": {"stopReason": "end_turn"}}}]
    service, threads = service_with(Client(events, hang=False))

    async def scenario():
        response = await service.stream_thread_execution("t-1", StreamRequest(values=VALUES))
        async for _ in response.body_iterator:
            pass

    asyncio.run(scenario())
    ai = [m for m in stored_messages(threads) if m.get("type") == "ai"]
    assert [m["content"] for m in ai] == ["Building done"]
    assert ai[0]["tool_calls"][0]["status"] == "completed"
