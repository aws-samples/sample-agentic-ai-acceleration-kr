"""
Requests sent while the agent is working: kept on the conversation, run in
order, and never lost, doubled or run on somebody else's say-so.
"""
import asyncio
import os
import sys
import time

import pytest
from fastapi import HTTPException

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core.auth as auth  # noqa: E402
import routes.threads as routes  # noqa: E402
import services.streaming_service as streaming  # noqa: E402
from models.common import StreamRequest  # noqa: E402
from models.thread import Thread  # noqa: E402
from repositories.thread_repository import ThreadRepository  # noqa: E402
from services import turn_queue  # noqa: E402
from services.thread_service import ThreadForbidden  # noqa: E402

ALICE = auth.AuthUser(sub="user-1", username="alice", groups=[])
NOW = "2026-12-24T00:00:00"


def question(mid, content="q"):
    return {"id": mid, "type": "human", "content": content}


class Repo:
    """One row, copied on the way in and out as DynamoDB does."""

    def __init__(self, thread):
        self.row = thread.model_copy(deep=True)

    def update(self, thread_id, thread):
        self.row = thread.model_copy(deep=True)
        return thread


class Threads:
    def __init__(self):
        self.repository = Repo(Thread(thread_id="t-1", created_at=NOW, updated_at=NOW,
                                      owner_sub="user-1", values={"messages": []}))

    def get_thread(self, thread_id):
        return self.repository.row.model_copy(deep=True)

    def get_or_create_thread(self, thread_id, **_):
        return self.get_thread(thread_id)

    def update_thread_status(self, thread_id, status):
        self.repository.row.status = status

    def require_owned(self, thread_id, owner_sub, is_admin=False):
        if owner_sub != "user-1" and not is_admin:
            raise ThreadForbidden("not yours")
        return self.get_thread(thread_id)

    @property
    def queued(self):
        return [q["message"]["id"] for q in self.repository.row.queued_turns]

    @property
    def asked(self):
        return [m["id"] for m in self.repository.row.values["messages"] if m["type"] == "human"]


class Agent:
    """Answers each question once `gate` opens. `fail` names questions that error."""

    def __init__(self, fail=()):
        self.gate, self.fail, self.seen = asyncio.Event(), set(fail), []

    async def execute_stream(self, thread_id, values, config=None, actor_id=None):
        ask = values["messages"][-1]["id"]
        self.seen.append(ask)
        yield {"event": {"messageStart": {"id": f"a-{ask}"}}}
        yield {"event": {"contentBlockDelta": {"delta": {"text": "ok"}}}}
        await self.gate.wait()
        if ask in self.fail:
            yield {"event": {"error": {"message": "boom"}}}
            return
        yield {"event": {"messageStop": {"stopReason": "end_turn"}}}


@pytest.fixture
def wired(monkeypatch):
    def build(**kwargs):
        threads, agent = Threads(), Agent(**kwargs)
        service = streaming.StreamingService(thread_service=threads, agentcore_client=agent)
        service._get_agent_client = lambda config=None: agent
        monkeypatch.setattr(routes, "thread_service", threads)
        monkeypatch.setattr(routes, "streaming_service", service)
        return threads, agent, service
    return build


async def start(service, mid="q1"):
    await service.stream_thread_execution(
        "t-1", StreamRequest(values={"messages": [question(mid)]}),
        actor_id=ALICE.sub, owner_sub=ALICE.sub, caller=ALICE)
    await asyncio.sleep(0.05)


def queue(mid, user=ALICE, content="q"):
    return routes.queue_turn("t-1", routes.QueueTurnRequest(message={"id": mid, "content": content}), user)


async def settle(service):
    for _ in range(100):
        await asyncio.sleep(0.02)
        if service.run_broker.get("t-1") is None and not streaming._background:
            return
    raise AssertionError("the thread never went quiet")


def test_waiting_requests_run_in_order_after_the_turn(wired):
    async def scenario():
        threads, agent, service = wired()
        await start(service)
        assert (await queue("q2"))["started"] is False
        answer = await queue("q3")
        assert [q["message"]["id"] for q in answer["queued_turns"]] == ["q2", "q3"]
        assert agent.seen == ["q1"], "a queued request must not run beside the turn"
        agent.gate.set()
        await settle(service)
        return threads, agent
    threads, agent = asyncio.run(scenario())
    assert agent.seen == ["q1", "q2", "q3"]
    assert threads.asked == ["q1", "q2", "q3"]
    assert threads.queued == []


def test_a_stop_holds_the_queue(wired):
    async def scenario():
        threads, agent, service = wired()
        await start(service)
        await queue("q2")
        service.run_broker.cancel("t-1")
        await settle(service)
        return threads, agent
    threads, agent = asyncio.run(scenario())
    assert (agent.seen, threads.queued) == (["q1"], ["q2"])


def test_a_failed_turn_holds_the_queue(wired):
    async def scenario():
        threads, agent, service = wired(fail=["q1"])
        await start(service)
        await queue("q2")
        agent.gate.set()
        await settle(service)
        return threads, agent
    threads, agent = asyncio.run(scenario())
    assert (agent.seen, threads.queued) == (["q1"], ["q2"])


def test_sending_a_held_request_directly_takes_it_off_the_queue(wired):
    async def scenario():
        threads, agent, service = wired()
        agent.gate.set()
        turn_queue.add(threads, "t-1", {"id": "q2", "content": "q"}, {})
        await start(service, "q2")
        await settle(service)
        return threads, agent
    threads, agent = asyncio.run(scenario())
    assert (agent.seen, threads.asked, threads.queued) == (["q2"], ["q2"], [])


def test_a_request_that_misses_the_end_of_the_turn_starts_itself(wired):
    async def scenario():
        threads, agent, service = wired()
        agent.gate.set()
        answer = await queue("q2")
        await settle(service)
        return threads, agent, answer
    threads, agent, answer = asyncio.run(scenario())
    assert answer["started"] is True
    assert (agent.seen, threads.queued) == (["q2"], [])


def test_the_next_turn_waits_for_the_lease_to_be_given_back(wired):
    """Claimed while the row still names the finished run, it would be refused
    and the request would sit there with nothing left to start it."""
    class Leases:
        lease_ms = 60_000
        held = None

        def acquire(self, thread_id, run_id, owner):
            if self.held:
                return False
            self.held = run_id
            return True

        def release(self, thread_id, run_id):
            time.sleep(0.15)
            self.held = None

        def remote_run(self, thread_id):
            return None

    async def scenario():
        threads, agent, service = wired()
        service.run_broker.leases = Leases()
        await start(service)
        await queue("q2")
        agent.gate.set()
        await settle(service)
        return agent
    assert asyncio.run(scenario()).seen == ["q1", "q2"]


def test_a_person_blocked_meanwhile_gets_no_further_turn(wired, monkeypatch):
    async def scenario():
        threads, agent, service = wired()
        await start(service)
        await queue("q2")
        monkeypatch.setattr(streaming, "still_signed_in", lambda user: False)
        agent.gate.set()
        await settle(service)
        return threads, agent
    threads, agent = asyncio.run(scenario())
    assert (agent.seen, threads.queued) == (["q1"], ["q2"])


def test_a_refused_start_keeps_the_request(wired):
    class Spent:
        def check_user(self, *_):
            raise streaming.BudgetExceeded("limit") if hasattr(streaming, "BudgetExceeded") else RuntimeError("limit")

    async def scenario():
        threads, agent, service = wired()
        await start(service)
        await queue("q2")
        service.budget_service = Spent()
        agent.gate.set()
        await settle(service)
        return threads, agent
    threads, agent = asyncio.run(scenario())
    assert (agent.seen, threads.queued) == (["q1"], ["q2"])


def test_only_the_owner_may_queue_or_withdraw(wired):
    admin = auth.AuthUser(sub="root", username="root", role="admin")
    threads, _, _ = wired()
    turn_queue.add(threads, "t-1", {"id": "q2", "content": "q"}, {})
    with pytest.raises(HTTPException) as refused:
        asyncio.run(queue("q3", user=admin))
    assert refused.value.status_code == 403
    with pytest.raises(HTTPException) as refused:
        routes.drop_queued_turn("t-1", "q2", admin)
    assert refused.value.status_code == 403
    assert routes.drop_queued_turn("t-1", "q2", ALICE) == {"queued_turns": []}


def test_the_queue_is_bounded_and_a_retry_adds_nothing():
    threads = Threads()
    for n in range(turn_queue.MAX_QUEUED_TURNS):
        turn_queue.add(threads, "t-1", {"id": f"q{n}", "content": "q"}, {})
    turn_queue.add(threads, "t-1", {"id": "q0", "content": "q"}, {})
    assert len(threads.queued) == turn_queue.MAX_QUEUED_TURNS
    with pytest.raises(turn_queue.QueueRefused):
        turn_queue.add(threads, "t-1", {"id": "one-more", "content": "q"}, {})
    with pytest.raises(turn_queue.QueueRefused):
        turn_queue.add(Threads(), "t-1", {"id": "long", "content": "가" * 20_000}, {})


def test_the_queue_survives_the_table_and_patch_cannot_write_it():
    thread = Thread(thread_id="t-1", created_at=NOW, updated_at=NOW,
                    queued_turns=[{"message": question("q2"), "config": {}}])
    item = ThreadRepository._item(ThreadRepository.__new__(ThreadRepository), thread)
    assert ThreadRepository._to_thread(item).queued_turns == thread.queued_turns
    assert "queued_turns" not in routes.ThreadStateUpdate.model_fields


def test_an_expired_or_revoked_sign_in_no_longer_counts(monkeypatch):
    class Blocked:
        def revoked(self, sub, issued_at, fail_closed=False):
            return sub == "user-1"

    monkeypatch.setattr(auth, "_revocations", lambda: None)
    assert auth.still_signed_in(ALICE)
    assert not auth.still_signed_in(ALICE.model_copy(update={"token_expires_at": int(time.time()) - 1}))
    monkeypatch.setattr(auth, "_revocations", lambda: Blocked())
    assert not auth.still_signed_in(ALICE)
