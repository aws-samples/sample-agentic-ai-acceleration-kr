"""Runs across server tasks (services/run_leases.py).

With two tasks behind Cloud Map DNS the in-memory broker alone let a second
POST start a second run on a busy thread 4 times in 12, and a reattach or Stop
reach the run only when it happened to land on the right task (bst load test,
2026-10-18). Two brokers with different holders over one lease store stand in
for two tasks here; the store keeps the conditions RunRepository writes.
"""
import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core.auth as auth  # noqa: E402
import routes.threads as thread_routes  # noqa: E402
from models.thread import Thread  # noqa: E402
from services.run_broker import RunAlreadyActive, RunBroker  # noqa: E402
from services.run_leases import FORWARDED_HEADER, RunLeases, RunLeaseUnavailable  # noqa: E402

ALICE = auth.AuthUser(sub="user-1", username="alice", groups=[])


class Clock:
    def __init__(self):
        self.now = 1_000.0

    def __call__(self):
        return self.now


class FakeRunRepository:
    """RunRepository's conditions over a dict."""

    def __init__(self):
        self.rows = {}

    def acquire(self, thread_id, run_id, holder, owner_sub, now_ms, lease_ms):
        row = self.rows.get(thread_id)
        if row is not None and row["lease_until"] >= now_ms:
            return False
        self.rows[thread_id] = {"thread_id": thread_id, "run_id": run_id, "holder": holder,
                                "owner_sub": owner_sub, "lease_until": now_ms + lease_ms}
        return True

    def renew(self, thread_id, run_id, now_ms, lease_ms):
        row = self.rows.get(thread_id)
        if row is None or row["run_id"] != run_id or row["lease_until"] < now_ms:
            return None
        row["lease_until"] = now_ms + lease_ms
        return dict(row)

    def release(self, thread_id, run_id):
        row = self.rows.get(thread_id)
        if row is not None and row["run_id"] == run_id:
            del self.rows[thread_id]

    def get(self, thread_id):
        return self.rows.get(thread_id)

    def request_cancel(self, thread_id, run_id, owner_sub, now_ms):
        row = self.rows.get(thread_id)
        if row is None or row["run_id"] != run_id or row["lease_until"] < now_ms:
            return False
        if owner_sub and row.get("owner_sub") not in (None, owner_sub):
            return False
        row["cancel_requested"] = True
        return True


def two_tasks(clock=None):
    repo, clock = FakeRunRepository(), clock or Clock()
    a = RunBroker(leases=RunLeases(repo, 8000, lease_seconds=60, clock=clock, address=lambda p: f"10.0.0.1:{p}"))
    b = RunBroker(leases=RunLeases(repo, 8000, lease_seconds=60, clock=clock, address=lambda p: f"10.0.0.2:{p}"))
    return repo, clock, a, b


async def hang():
    yield "data: {}\n\n"
    await asyncio.sleep(3600)


def test_a_run_on_one_task_refuses_a_second_on_the_other():
    repo, _, a, b = two_tasks()

    async def scenario():
        await a.claim("t-1", owner_sub="user-1")
        with pytest.raises(RunAlreadyActive):
            await b.claim("t-1", owner_sub="user-1")
        return b.get("t-1")

    assert asyncio.run(scenario()) is None, "the refused claim must leave no local reservation"
    assert repo.rows["t-1"]["holder"] == "10.0.0.1:8000"


def test_the_other_task_learns_who_holds_the_run():
    _, _, a, b = two_tasks()

    async def scenario():
        await a.claim("t-1")
        return b.remote_holder("t-1"), a.remote_holder("t-1")

    assert asyncio.run(scenario()) == ("10.0.0.1:8000", None)


def test_the_lease_goes_when_the_run_ends():
    repo, _, a, b = two_tasks()

    async def scenario():
        run = await a.claim("t-1")
        a.launch(run, hang())
        await asyncio.sleep(0.01)
        a.cancel("t-1")
        await asyncio.sleep(0.05)  # done callback, then the executor's delete
        await b.claim("t-1")

    asyncio.run(scenario())
    assert repo.rows["t-1"]["holder"] == "10.0.0.2:8000"


def test_a_failed_setup_frees_the_lease():
    repo, _, a, _ = two_tasks()

    async def scenario():
        run = await a.claim("t-1")
        a.release(run)
        await asyncio.sleep(0.05)

    asyncio.run(scenario())
    assert "t-1" not in repo.rows


def test_a_killed_holder_frees_the_thread_after_the_lease():
    """No shutdown ran, so nothing deleted the row; it stops being renewed."""
    repo, clock, a, b = two_tasks()

    async def scenario():
        await a.claim("t-1")
        clock.now += 59
        with pytest.raises(RunAlreadyActive):
            await b.claim("t-1")
        clock.now += 2
        await b.claim("t-1")

    asyncio.run(scenario())
    assert repo.rows["t-1"]["holder"] == "10.0.0.2:8000"


def test_renewal_keeps_a_long_run_claimed():
    _, clock, a, b = two_tasks()

    async def scenario():
        run = await a.claim("t-1")
        a.launch(run, hang())
        for _ in range(5):
            clock.now += 30
            await a.renew_leases()
        with pytest.raises(RunAlreadyActive):
            await b.claim("t-1")
        a.cancel("t-1")
        await asyncio.sleep(0.05)

    asyncio.run(scenario())


def test_a_flagged_stop_reaches_the_holder_on_its_next_renewal():
    repo, _, a, b = two_tasks()

    async def scenario():
        run = await a.claim("t-1", owner_sub="user-1")
        a.launch(run, hang())
        await asyncio.sleep(0.01)
        assert b.leases.request_cancel("t-1", run.run_id, "user-1") is True
        await a.renew_leases()
        await asyncio.sleep(0.05)
        return a.get("t-1")

    assert asyncio.run(scenario()) is None


def test_only_the_runs_owner_can_flag_it():
    repo, _, a, b = two_tasks()

    async def scenario():
        run = await a.claim("t-1", owner_sub="user-1")
        return b.leases.request_cancel("t-1", run.run_id, "someone-else")

    assert asyncio.run(scenario()) is False
    assert "cancel_requested" not in repo.rows["t-1"]


def test_a_lease_store_outage_refuses_the_turn_and_frees_the_reservation():
    class Down(FakeRunRepository):
        def acquire(self, *args):
            raise RuntimeError("DynamoDB unavailable")

    broker = RunBroker(leases=RunLeases(Down(), 8000, address=lambda p: "10.0.0.1:8000"))

    async def scenario():
        with pytest.raises(RunLeaseUnavailable):
            await broker.claim("t-1")
        assert broker.get("t-1") is None

    asyncio.run(scenario())


def test_takeover_cancels_the_generator_and_revokes_worker_context():
    from services.run_leases import current_fence

    repo, clock, a, b = two_tasks()
    activated = asyncio.Event()
    cleanup = []

    async def work():
        try:
            activated.set()
            yield "hello"
            await asyncio.sleep(3600)
        finally:
            with pytest.raises(RunLeaseUnavailable):
                current_fence.get().check("t")
            cleanup.append(True)

    async def scenario():
        first = await a.claim("t")
        a.launch(first, work())
        await activated.wait()
        clock.now += 61
        second = await b.claim("t")
        await a.renew_leases()
        await first.task
        await asyncio.sleep(0.01)
        assert a.get("t") is None
        assert repo.rows["t"]["run_id"] == second.run_id
        assert cleanup == [True]

    asyncio.run(scenario())


def test_expired_setup_never_launches_even_when_renewal_is_stalled():
    broker = RunBroker(leases=RunLeases(FakeRunRepository(), 8000, lease_seconds=0.05,
                                         address=lambda p: f"127.0.0.1:{p}"))
    async def scenario():
        reservation = await broker.claim("t")
        await asyncio.sleep(0.08)
        with pytest.raises(RunLeaseUnavailable):
            broker.launch(reservation, hang())
        assert reservation.done and broker.get("t") is None

    asyncio.run(scenario())


# --- routes: what a task does with a request for another task's run -----------


class StubThreadService:
    def require_owned(self, thread_id, owner_sub, is_admin=False):
        return Thread(thread_id=thread_id, created_at="2026-10-18T00:00:00",
                      updated_at="2026-10-18T00:00:00", owner_sub=owner_sub)


class Streaming:
    def __init__(self, broker):
        self.run_broker = broker


class _Url:
    def __init__(self, path):
        self.path = path


class FakeRequest:
    def __init__(self, path, headers=None):
        self.url = _Url(path)
        self.headers = headers or {"authorization": "Bearer tok"}


@pytest.fixture
def routes_on_b(monkeypatch):
    _, _, a, b = two_tasks()
    monkeypatch.setattr(thread_routes, "streaming_service", Streaming(b))
    monkeypatch.setattr(thread_routes, "thread_service", StubThreadService())
    return a, b


def test_a_reattach_on_the_other_task_is_relayed_from_the_holder(routes_on_b, monkeypatch):
    a, _ = routes_on_b
    opened = []

    async def fake_open(holder, path, authorization):
        opened.append((holder, path, authorization))

        async def frames():
            yield b"data: relayed\n\n"
        return frames()

    monkeypatch.setattr(thread_routes, "open_peer_stream", fake_open)

    async def scenario():
        await a.claim("t-1")
        response = await thread_routes.attach_thread_run(
            "t-1", FakeRequest("/threads/t-1/runs/stream"), ALICE
        )
        return [chunk async for chunk in response.body_iterator]

    assert asyncio.run(scenario()) == [b"data: relayed\n\n"]
    assert opened == [("10.0.0.1:8000", "/threads/t-1/runs/stream", "Bearer tok")]


def test_a_forwarded_reattach_is_never_forwarded_again(routes_on_b, monkeypatch):
    a, _ = routes_on_b
    monkeypatch.setattr(thread_routes, "open_peer_stream", lambda *a: pytest.fail("bounced"))

    async def scenario():
        await a.claim("t-1")
        await thread_routes.attach_thread_run(
            "t-1", FakeRequest("/threads/t-1/runs/stream", {FORWARDED_HEADER: "1"}), ALICE
        )

    with pytest.raises(thread_routes.HTTPException) as err:
        asyncio.run(scenario())
    assert err.value.status_code == 404


def test_a_stop_on_the_other_task_is_handed_to_the_holder(routes_on_b, monkeypatch):
    a, _ = routes_on_b
    sent = []
    monkeypatch.setattr(thread_routes, "forward_cancel", lambda h, p, auth, run_id: sent.append((h, p, run_id)) or True)

    async def scenario():
        await a.claim("t-1", owner_sub=ALICE.sub)

    asyncio.run(scenario())
    out = thread_routes.cancel_thread_run("t-1", FakeRequest("/threads/t-1/runs/cancel"), ALICE)
    assert out == {"cancelled": True}
    assert sent == [("10.0.0.1:8000", "/threads/t-1/runs/cancel", a.get("t-1").run_id)]


def test_an_unreachable_holder_gets_the_stop_on_its_lease(routes_on_b, monkeypatch):
    a, b = routes_on_b
    monkeypatch.setattr(thread_routes, "forward_cancel", lambda *args: None)

    async def scenario():
        await a.claim("t-1", owner_sub=ALICE.sub)

    asyncio.run(scenario())
    out = thread_routes.cancel_thread_run("t-1", FakeRequest("/threads/t-1/runs/cancel"), ALICE)
    assert out == {"cancelled": True}
    assert b.leases.repository.rows["t-1"]["cancel_requested"] is True


def test_lease_outage_is_retryable_at_both_stream_entry_points(monkeypatch):
    from models.common import StreamRequest

    class Down:
        async def stream_thread_execution(self, *args, **kwargs):
            raise RunLeaseUnavailable("Try again")

    monkeypatch.setattr(thread_routes, "streaming_service", Down())
    for route in (thread_routes.stream_thread_run, thread_routes.stream_thread_direct):
        with pytest.raises(thread_routes.HTTPException) as failure:
            asyncio.run(route("t", StreamRequest(values={}), ALICE))
        assert failure.value.status_code == 503 and failure.value.headers["Retry-After"]


def test_heartbeat_retries_a_concurrent_fenced_commit():
    from botocore.exceptions import ClientError

    repo = FakeRunRepository()
    leases = RunLeases(repo, 8000, address=lambda _: "here")
    assert leases.acquire("thread", "run", "alice")
    renew = repo.renew
    attempts = []

    def conflict_once(*args):
        attempts.append(True)
        if len(attempts) == 1:
            raise ClientError({"Error": {"Code": "TransactionConflictException"}}, "UpdateItem")
        return renew(*args)

    repo.renew = conflict_once
    assert leases.renew("thread", "run")["run_id"] == "run"
    assert len(attempts) == 2


def test_retried_claim_recognizes_its_own_committed_lease():
    from repositories.run_repository import RunRepository
    from botocore.exceptions import ClientError

    class Table:
        row = None

        def put_item(self, Item, **kwargs):
            if self.row is None:
                self.row = Item
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem")

        def get_item(self, Key, ConsistentRead):
            return {"Item": self.row}

    repo = RunRepository.__new__(RunRepository)
    repo.table = Table()
    assert repo.acquire("t", "first", "holder", "user", 1_000, 60_000)
    assert not repo.acquire("t", "second", "other", "user", 1_000, 60_000)


def test_stalled_renewal_cannot_stop_other_leases_renewing_repeatedly():
    import threading
    repo, _, broker, _ = two_tasks()
    broker.heartbeat_seconds = 0.01
    stalled = threading.Event()
    release = threading.Event()
    healthy = threading.Event()
    counts = {"stalled": 0, "healthy": 0}
    renew = repo.renew

    def slow(thread_id, *args):
        counts[thread_id] += 1
        if thread_id == "stalled":
            stalled.set()
            assert release.wait(3)
        elif counts["healthy"] >= 3:
            healthy.set()
        return renew(thread_id, *args)

    repo.renew = slow
    async def scenario():
        await broker.claim("stalled")
        await broker.claim("healthy")
        heartbeat = asyncio.create_task(broker.heartbeat_forever())
        try:
            assert await asyncio.to_thread(stalled.wait, 2)
            assert await asyncio.to_thread(healthy.wait, 2)
            assert counts["stalled"] == 1
        finally:
            release.set()
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
            await broker.shutdown()
    asyncio.run(scenario())


@pytest.mark.parametrize("peer_replies", [False, None])
def test_delayed_peer_stop_and_fallback_never_cancel_the_successor(monkeypatch, peer_replies):
    from services.run_leases import RUN_ID_HEADER
    repo, clock, first, receiver = two_tasks()
    monkeypatch.setattr(thread_routes, "thread_service", StubThreadService())
    monkeypatch.setattr(thread_routes, "streaming_service", Streaming(receiver))
    path = "/threads/t/runs/cancel"

    async def scenario():
        old = await first.claim("t", ALICE.sub)
        def handoff(holder, path, auth, run_id):
            assert old.run_id == run_id
            first.release(old)
            successor = first.reserve("t", ALICE.sub)
            repo.rows["t"]["run_id"] = successor.run_id
            request = FakeRequest(path, {FORWARDED_HEADER: "1", RUN_ID_HEADER: old.run_id})
            monkeypatch.setattr(thread_routes, "streaming_service", Streaming(first))
            assert thread_routes.cancel_thread_run("t", request, ALICE) == {"cancelled": False}
            assert not successor.cancel_requested
            return peer_replies
        monkeypatch.setattr(thread_routes, "forward_cancel", handoff)
        assert thread_routes.cancel_thread_run("t", FakeRequest(path), ALICE) == {"cancelled": False}
        assert not repo.rows["t"].get("cancel_requested")
    asyncio.run(scenario())


def test_lease_loss_releases_and_repairs_orphan_without_a_successor():
    repo, _, broker, _ = two_tasks()
    broker.leases.threads_table = "threads"
    repaired = []

    def repair(thread_id, table, now):
        assert thread_id not in repo.rows
        repaired.append((thread_id, table))
        return True
    repo.interrupt_orphan = repair
    repo.renew = lambda *args: None

    async def scenario():
        run = await broker.claim("t")
        broker.launch(run, hang())
        await broker.renew_leases()
        await run.task
        for _ in range(100):
            if repaired:
                break
            await asyncio.sleep(0.01)
    asyncio.run(scenario())
    assert repaired == [("t", "threads")]
