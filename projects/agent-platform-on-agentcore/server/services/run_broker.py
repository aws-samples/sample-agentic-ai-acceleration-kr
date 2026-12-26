"""In-flight runs that outlive the HTTP response that started them.

Until this existed the SSE response iterated the turn's generator directly, so
whatever ended the response ended the turn: the generator closed, the runtime
stream behind it closed, and the runtime SDK cancelled the agent. Closing a tab
or clicking another thread discarded everything the agent had not yet said.

Here the generator is drained by a background task that runs to the end on its
own, and a response is one subscriber among any number. A subscriber that goes
away merely stops listening; the turn is still saved by the generator's own
`messageStop`/`end` handling. Cancelling the task is how a Stop click reaches the
generator now — its existing CancelledError path persists the partial turn and
writes `interrupted`.

A run has two phases. It is *reserved* first, before the pre-stream setup
(approval, target binding, thread creation — seconds, up to ~35s cold), so that
a second request on the thread is refused before it can write anything, and so
that a Stop pressed during setup has something to land on. It is *launched* once
the generator exists.

The run itself stays in this process: its generator, its frames, its
subscribers. With more than one server task, `claim` also takes a lease row
(services/run_leases.py) so a second request on another task is refused too,
and the routes hand a reattach or Stop to the task the row names, where the
run is local. The frames never need to leave the task that fills them.
"""
import asyncio
import logging
import time
import uuid
from typing import Any, AsyncIterator, Dict, Iterable, List, Optional, Set

from services.run_leases import RunFence, RunLeaseUnavailable, current_fence

logger = logging.getLogger(__name__)

HEARTBEAT_FRAME = ": keep-alive\n\n"

# Frames a subscriber may fall behind by before it is dropped. A listener that
# has stopped reading (a tab in the background with a stalled connection) must
# not pin a copy of the whole run in its queue; the run itself is unaffected.
SUBSCRIBER_QUEUE_LIMIT = 10_000

# Marks the end of a run in a subscriber's queue. A sentinel rather than None so
# an (impossible, but cheap to rule out) empty frame cannot be mistaken for it.
_DONE = object()


class RunAlreadyActive(Exception):
    """The thread already has a run in flight; a second would interleave with it."""


class ActiveRun:
    def __init__(self, thread_id: str, owner_sub: Optional[str]):
        self.thread_id = thread_id
        # Who reserved it. A Stop on a reservation must come from them: the
        # cancel route lets a not-yet-created thread id through ownership (the
        # row does not exist during a first turn's setup), so this is the check.
        self.owner_sub = owner_sub
        # Every non-heartbeat frame so far, for replay to a late subscriber.
        self.frames: List[str] = []
        # Ids of the messages the thread held when this run began, plus this
        # run's own question. A client reattaching mid-run keeps exactly these
        # from the stored record and lets the replay rebuild the rest.
        self.baseline_message_ids: List[str] = []
        self.done = False
        self.task: Optional[asyncio.Task] = None
        # Stop arrived while reserved; applied at launch.
        self.cancel_requested = False
        # The loop the task lives on. `cancel` may be called from a worker
        # thread (sync routes run in FastAPI's threadpool) and a Task is not
        # thread-safe, so the cancel is handed to this loop.
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self._subscribers: Set[asyncio.Queue] = set()
        self._overflowed: Set[asyncio.Queue] = set()
        # The lease row this run holds (services/run_leases.py), if it took one.
        self.run_id = uuid.uuid4().hex
        self.lease_held = False
        self.fence: Optional[RunFence] = None
        self.expiry: Optional[asyncio.TimerHandle] = None
        self.renewal: Optional[asyncio.Task] = None
        # The lease delete, once it is under way. Whoever starts the thread's
        # next run waits for it.
        self.lease_release: Optional[asyncio.Future] = None

    def publish(self, frame: str) -> None:
        # Append and enqueue with no await between: a subscriber registering at
        # any point sees each frame exactly once — in its snapshot or its queue.
        self.frames.append(frame)
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(frame)
            except asyncio.QueueFull:
                self._subscribers.discard(queue)
                self._overflowed.add(queue)
                logger.warning(
                    "Dropped a subscriber of thread %s: %d frames behind",
                    self.thread_id,
                    SUBSCRIBER_QUEUE_LIMIT,
                )

    def finish(self) -> None:
        self.done = True
        for queue in self._subscribers:
            if not queue.full():
                queue.put_nowait(_DONE)

    async def subscribe(self, heartbeat_interval: float) -> AsyncIterator[str]:
        """Replay what has happened, then follow the run live until it ends.

        Heartbeats are the subscriber's own: the generator's are dropped before
        buffering (a reattach would otherwise replay minutes of `: keep-alive`),
        and a subscriber that joins during a silent tool run still needs bytes on
        the wire before the Next proxy's 30s idle cut.
        """
        queue: asyncio.Queue = asyncio.Queue(maxsize=SUBSCRIBER_QUEUE_LIMIT)
        self._subscribers.add(queue)
        # Taken right after registering, before any await, so the two agree.
        snapshot = list(self.frames)
        finished = self.done
        try:
            for frame in snapshot:
                yield frame
            if finished:
                return
            while True:
                if self.done and queue.empty():
                    return
                if queue in self._overflowed:
                    # Fell too far behind and was cut off. Ending here rather
                    # than draining the backlog: the frames after the cut are
                    # gone, so a partial drain would only mislead.
                    return
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=heartbeat_interval)
                except asyncio.TimeoutError:
                    yield HEARTBEAT_FRAME
                    continue
                if item is _DONE:
                    return
                yield item
        finally:
            # A closed tab lands here as GeneratorExit. Only the listener leaves.
            self._subscribers.discard(queue)
            self._overflowed.discard(queue)


class RunBroker:
    def __init__(self, leases: Optional[Any] = None, heartbeat_seconds: float = 15) -> None:
        self._runs: Dict[str, ActiveRun] = {}
        # services/run_leases.RunLeases when the server may run as several tasks.
        self.leases = leases
        self.heartbeat_seconds = heartbeat_seconds

    def get(self, thread_id: str) -> Optional[ActiveRun]:
        return self._runs.get(thread_id)

    def reserve(self, thread_id: str, owner_sub: Optional[str] = None) -> ActiveRun:
        """Claim the thread for a run that is still being set up.

        Raises RunAlreadyActive if a run (reserved or launched) is already there.
        Must be followed by `launch` or `release`.
        """
        if thread_id in self._runs:
            raise RunAlreadyActive(thread_id)
        run = ActiveRun(thread_id, owner_sub)
        run.loop = asyncio.get_running_loop()
        self._runs[thread_id] = run
        return run

    async def claim(self, thread_id: str, owner_sub: Optional[str] = None) -> ActiveRun:
        """`reserve`, and across tasks too when leases are configured.

        A configured lease is required for every run across tasks.
        """
        run = self.reserve(thread_id, owner_sub)
        if self.leases is None:
            return run
        run.fence = RunFence(self.leases, thread_id, run.run_id)
        started = time.monotonic()
        acquire = asyncio.create_task(asyncio.to_thread(self.leases.acquire, thread_id, run.run_id, owner_sub))
        try:
            acquired = await asyncio.shield(acquire)
        except asyncio.CancelledError:
            # The worker may still acquire after its request has disconnected.
            self._finished(run)
            def release_after_acquire(task):
                if not task.cancelled():
                    task.exception()  # consume any transport failure
                self._release_lease_soon(run)
            acquire.add_done_callback(release_after_acquire)
            raise
        except Exception as exc:
            self._finished(run)
            self._release_lease_soon(run)  # also safe after an ambiguous write
            raise RunLeaseUnavailable("Run lease storage is unavailable. Retry the turn.") from exc
        if not acquired:
            self._finished(run)
            raise RunAlreadyActive(thread_id)
        run.lease_held = True
        if run.done:
            self._finished(run)
            raise RunLeaseUnavailable("The run was stopped during setup")
        self._arm_expiry(run, started)
        run.fence.check(thread_id)
        return run

    def remote_holder(self, thread_id: str) -> Optional[str]:
        """The other task whose run this thread is on, if any. Blocking (DynamoDB)."""
        if self.leases is None or thread_id in self._runs:
            return None
        remote = self.leases.remote_run(thread_id)
        return remote["holder"] if remote else None

    def launch(
        self,
        run: ActiveRun,
        source: AsyncIterator[str],
        baseline_message_ids: Iterable[str] = (),
    ) -> ActiveRun:
        if self.leases is not None and run.fence is None:
            raise RunLeaseUnavailable("Distributed runs must claim a lease before launch")
        if run.fence is not None:
            run.fence.check(run.thread_id)
        if run.done:
            raise RunLeaseUnavailable("The run was stopped during setup")
        assert run.task is None, "launch needs a fresh reservation"
        # Re-read here: the task lives on whatever loop launches it, which is the
        # reserving loop in the server but need not be elsewhere.
        run.loop = asyncio.get_running_loop()
        run.baseline_message_ids = list(baseline_message_ids)
        token = current_fence.set(run.fence)
        try:
            run.task = asyncio.create_task(self._pump(run, source), name=f"run-{run.thread_id}")
        finally:
            current_fence.reset(token)
        # Finishing lives on the task, not in `_pump`'s finally: a task cancelled
        # before its first step never enters the coroutine, so a finally there
        # never runs — and the thread would answer 409 until the process died.
        run.task.add_done_callback(lambda _task, run=run: self._finished(run))
        if run.cancel_requested:
            # A Stop arrived during setup. Scheduled rather than called: the
            # first step runs first, so the generator is inside its try when the
            # cancellation lands and its own handler saves the turn and writes
            # `interrupted`.
            run.loop.call_soon(run.task.cancel)
        return run

    def release(self, run: ActiveRun) -> None:
        """Give up a reservation whose setup failed; no run will follow."""
        assert run.task is None, "a launched run ends on its own"
        self._finished(run)

    def start(
        self, thread_id: str, source: AsyncIterator[str], owner_sub: Optional[str] = None
    ) -> ActiveRun:
        """reserve + launch for callers with nothing to set up in between."""
        if self.leases is not None:
            raise RunLeaseUnavailable("Distributed runs must claim a lease before launch")
        return self.launch(self.reserve(thread_id, owner_sub), source)

    def _finished(self, run: ActiveRun) -> None:
        repair = run.task is None or (run.fence is not None and run.fence.revoked.is_set())
        try:
            run.finish()
        finally:
            if run.fence is not None:
                run.fence.revoked.set()
            if run.expiry is not None:
                run.expiry.cancel()
            if self._runs.get(run.thread_id) is run:
                del self._runs[run.thread_id]
            if run.lease_held:
                run.lease_held = False
                run.lease_release = self._release_lease_soon(run, repair)

    def _arm_expiry(self, run: ActiveRun, started: float) -> None:
        # Count from before the I/O. A stuck renewal cannot extend the
        # last confirmed lease or keep a stalled model/tool call running.
        if run.expiry is not None:
            run.expiry.cancel()
        run.fence.deadline = started + self.leases.lease_ms / 1000
        remaining = run.fence.deadline - time.monotonic()
        if remaining <= 0:
            self._lose_lease(run)
        else:
            run.expiry = run.loop.call_later(remaining, self._lose_lease, run)

    def _lose_lease(self, run: ActiveRun) -> None:
        if self._runs.get(run.thread_id) is not run or run.done:
            return
        run.fence.revoked.set()
        if run.task is None:
            self.release(run)
        else:
            self._request_cancel(run)

    def _release_lease_soon(self, run: ActiveRun, repair: bool = False) -> Optional[asyncio.Future]:
        # Called from a task's done callback, on the loop: the delete is a
        # blocking boto3 call, so it goes to the executor. Off a loop (a test,
        # a sync caller) it simply runs.
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is None:
            self._release_lease(run.thread_id, run.run_id, repair)
            return None
        return loop.run_in_executor(None, self._release_lease, run.thread_id, run.run_id, repair)

    def _release_lease(self, thread_id: str, run_id: str, repair: bool = False) -> None:
        try:
            self.leases.release(thread_id, run_id)
            if repair:
                self.leases.interrupt_orphan(thread_id)
        except Exception:
            # Left to expire: the next claim takes it RUN_LEASE_SECONDS later.
            logger.warning("Could not finish lease cleanup for thread %s", thread_id, exc_info=True)

    async def heartbeat_forever(self) -> None:
        """Renew every lease this task holds; act on Stops flagged by other tasks."""
        while True:
            await asyncio.sleep(self.heartbeat_seconds)
            self._schedule_renewals()

    def _schedule_renewals(self) -> List[asyncio.Task]:
        pending = []
        for run in self._runs.values():
            if not run.lease_held or run.done or run.fence.revoked.is_set():
                continue
            if run.renewal is None or run.renewal.done():
                run.renewal = asyncio.create_task(self._renew(run))
            pending.append(run.renewal)
        return pending

    async def renew_leases(self) -> None:
        await asyncio.gather(*self._schedule_renewals())

    async def _renew(self, run: ActiveRun) -> None:
        started = time.monotonic()
        try:
            row = await asyncio.to_thread(self.leases.renew, run.thread_id, run.run_id)
        except Exception:
            logger.warning("Run lease for thread %s could not be renewed", run.thread_id, exc_info=True)
            self._lose_lease(run)
            return
        if self._runs.get(run.thread_id) is not run or run.fence.revoked.is_set():
            return
        if row is None:
            self._lose_lease(run)
        else:
            self._arm_expiry(run, started)
            if row.get("cancel_requested"):
                self.cancel(run.thread_id, run_id=run.run_id)

    async def _pump(self, run: ActiveRun, source: AsyncIterator[str]) -> None:
        try:
            async for frame in source:
                if frame == HEARTBEAT_FRAME:
                    continue
                run.publish(frame)
        except asyncio.CancelledError:
            # Stop, or server shutdown. The generator has already written
            # `interrupted` on its way out; nothing to add.
            logger.info("Run on thread %s was cancelled", run.thread_id)
        except RunLeaseUnavailable:
            if run.fence is not None:
                run.fence.revoked.set()
            logger.warning("Run on thread %s lost its lease", run.thread_id)
        except Exception:
            # The generator turns its own failures into `error` events, so this
            # is a bug in the plumbing, not a failed turn. Log it; the done
            # callback still ends the subscribers so nobody waits forever.
            logger.exception("Run on thread %s died outside the generator", run.thread_id)

    def cancel(self, thread_id: str, owner_sub: Optional[str] = None, *, run_id: Optional[str] = None) -> bool:
        """Stop the run on `thread_id`; True if there was one to stop.

        A run still reserved (setup in progress) is stopped the moment it
        launches. Only its reserver may do that — see ActiveRun.owner_sub.
        """
        run = self._runs.get(thread_id)
        if run is None or run.done or (run_id is not None and run.run_id != run_id):
            return False
        if run.task is None:
            if run.owner_sub is not None and owner_sub is not None and run.owner_sub != owner_sub:
                return False
            run.cancel_requested = True
            return True
        self._request_cancel(run)
        return True

    @staticmethod
    def _request_cancel(run: ActiveRun) -> None:
        assert run.task is not None and run.loop is not None
        try:
            on_loop = asyncio.get_running_loop() is run.loop
        except RuntimeError:
            on_loop = False
        if on_loop:
            run.task.cancel()
        else:
            run.loop.call_soon_threadsafe(run.task.cancel)

    async def shutdown(self) -> None:
        """Cancel every run and wait: a redeploy must not leave threads `busy`."""
        runs = list(self._runs.values())
        tasks = []
        for run in runs:
            if run.task is None:
                self.release(run)
            else:
                run.task.cancel()
                tasks.append(run.task)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        # The done callbacks handed the lease deletes to the executor; wait for
        # them here, while the process still lives to make them.
        if self.leases is not None:
            await asyncio.gather(
                *(asyncio.to_thread(self._release_lease, r.thread_id, r.run_id) for r in runs if r.run_id),
                return_exceptions=True,
            )
