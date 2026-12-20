"""A turn that starts past a daily cost limit is refused before anything is written.

The caller's own limit is checked first, before the thread is claimed. The
team's needs the record's team, so it runs after the target is bound and before
the thread row is made. Either way the refusal is an exception raised ahead of
the StreamingResponse (the route turns it into a 429), no thread is created,
and the thread is left free for the next attempt.
"""
import asyncio
import copy
import os
import sys
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.auth import AuthUser  # noqa: E402
from models.common import StreamRequest  # noqa: E402
from services.budget_service import BudgetExceeded  # noqa: E402
from services.streaming_service import StreamingService  # noqa: E402

VALUES = {"messages": [{"id": "h-1", "type": "human", "content": "hello"}]}
RUNTIME_ARN = "arn:aws:bedrock-agentcore:us-east-1:1:runtime/x-1"
CONFIG = {"agent_runtime_arn": RUNTIME_ARN, "registry_record_id": "rec-1"}


class Registry:
    def __init__(self, team=None):
        self.team = team

    def get_record(self, record_id):
        return SimpleNamespace(status="APPROVED", agent_runtime_arn=RUNTIME_ARN, harness_arn=None,
                               qualifier=None, team=self.team)

    def chattable_record(self, record_id):
        return self.get_record(record_id)


class Threads:
    """No thread yet: the first turn of a new conversation."""

    def __init__(self):
        self.created = []

    def get_thread(self, thread_id):
        return SimpleNamespace(owner_sub="sub-1", values={})

    def get_or_create_thread(self, thread_id, **kwargs):
        self.created.append(thread_id)
        raise AssertionError("a refused turn must not create the thread")


class Budget:
    def __init__(self, user_over=False, team_over=False):
        self.user_over, self.team_over = user_over, team_over
        self.calls = []

    def check_user(self, sub, legacy_sub=""):
        self.calls.append(("user", sub))
        if self.user_over:
            raise BudgetExceeded("user", 5.0, 5_120_000, "Asia/Seoul")

    def check_team(self, team):
        self.calls.append(("team", team))
        if self.team_over and team:
            raise BudgetExceeded("team", 20.0, 20_500_000, "Asia/Seoul", team=team, team_label="재무팀")


class TeamNames:
    def __init__(self, *names):
        self._names = set(names)

    def names(self):
        return set(self._names)

    def allowed_models_for(self, team_names):
        return None

    @property
    def enabled(self):
        return bool(self._names)


def service(budget, team_names=("finance", "hr")):
    threads = Threads()
    svc = StreamingService(thread_service=threads, agentcore_client=object(), registry_service=Registry())
    svc.budget_service = budget
    svc.team_service = TeamNames(*team_names)
    return svc, threads


def start(svc, caller):
    return asyncio.run(svc.stream_thread_execution(
        "t-1", StreamRequest(values=VALUES, config=CONFIG), owner_sub=caller.sub, caller=caller,
    ))


def member(*teams):
    return AuthUser(sub="sub-1", username="bob", groups=[f"team:{t}" for t in teams])


def test_a_user_over_their_limit_is_refused_before_the_thread_is_claimed_or_made():
    budget = Budget(user_over=True)
    svc, threads = service(budget)
    with pytest.raises(BudgetExceeded) as caught:
        start(svc, member("finance"))
    assert caught.value.scope == "user"
    assert budget.calls == [("user", "sub-1")]          # the team was never asked
    assert threads.created == []
    assert svc.run_broker.get("t-1") is None


def test_a_team_over_its_limit_is_refused_and_the_thread_is_left_free():
    budget = Budget(team_over=True)
    svc, threads = service(budget)
    with pytest.raises(BudgetExceeded) as caught:
        start(svc, member("finance"))
    assert caught.value.scope == "team"
    assert budget.calls == [("user", "sub-1"), ("team", "finance")]
    assert threads.created == []
    assert svc.run_broker.get("t-1") is None            # the reservation was released


def test_the_team_checked_is_the_callers_first_declared_team():
    budget = Budget(team_over=True)
    svc, _ = service(budget, team_names=("hr",))
    with pytest.raises(BudgetExceeded):
        start(svc, member("ghost", "hr"))               # `ghost` has no team row
    assert budget.calls[-1] == ("team", "hr")


@pytest.mark.parametrize("caller", [
    AuthUser(sub="sub-1", username="root", groups=["admin"]),
    AuthUser(sub="sub-1", username="solo", groups=[]),
])
def test_an_admin_or_teamless_caller_gets_the_user_check_and_no_team(caller):
    budget = Budget(user_over=True)
    svc, _ = service(budget)
    with pytest.raises(BudgetExceeded):
        start(svc, caller)
    assert budget.calls == [("user", "sub-1")]

    budget = Budget(team_over=True)                      # would refuse any team it was asked about
    svc, threads = service(budget)
    with pytest.raises(AssertionError, match="must not create"):
        start(svc, caller)                               # got past both checks, to thread creation
    assert budget.calls == [("user", "sub-1"), ("team", None)]


def test_without_a_budget_service_the_turn_proceeds_as_before():
    threads = Threads()
    svc = StreamingService(thread_service=threads, agentcore_client=object(), registry_service=Registry())
    with pytest.raises(AssertionError, match="must not create"):
        start(svc, member("finance"))
    assert threads.created == ["t-1"]


def test_the_route_answers_429_with_the_message(monkeypatch):
    from routes import threads as route

    class Refusing:
        async def stream_thread_execution(self, *args, **kwargs):
            raise BudgetExceeded("user", 5.0, 5_120_000, "Asia/Seoul")

    monkeypatch.setattr(route, "streaming_service", Refusing())
    with pytest.raises(HTTPException) as caught:
        asyncio.run(route._stream("t-1", StreamRequest(values=VALUES, config=CONFIG), member("finance")))
    assert caught.value.status_code == 429
    assert caught.value.detail.startswith("오늘 사용 한도($5.00)를 넘었습니다.")


def test_the_turns_team_is_worked_out_once_per_turn():
    # Each answer is a read of the team rows; the limit check and the ledger
    # attribution must share one, not ask twice.
    from test_stream_turn_identity import RecordingUsage, StubRegistry, StubThreadService, TwoModelCallsClient

    class CountingTeams(TeamNames):
        calls = 0

        def names(self):
            CountingTeams.calls += 1
            return super().names()

    class FreshThreads(StubThreadService):
        """Its own copy of the messages: the stub's are a module-level list the
        run appends to, which would leak into that module's own tests."""

        def __init__(self):
            super().__init__()
            self.thread.values = copy.deepcopy(VALUES)

    client = TwoModelCallsClient()
    usage = RecordingUsage()
    svc = StreamingService(thread_service=FreshThreads(), agentcore_client=client,
                           usage_service=usage, registry_service=StubRegistry())
    svc._get_agent_client = lambda config=None: client
    svc.team_service = CountingTeams("finance")
    budget = Budget()
    svc.budget_service = budget
    caller = member("finance")

    async def scenario():
        response = await svc.stream_thread_execution(
            "t-1", StreamRequest(values=VALUES, config=CONFIG), owner_sub=caller.sub, caller=caller)
        async for _ in response.body_iterator:
            pass

    asyncio.run(scenario())
    assert budget.calls == [("user", "sub-1"), ("team", "finance")]
    assert usage.calls and usage.calls[0]["team"] == "finance"     # charged to the team that was checked
    assert CountingTeams.calls == 1


def test_a_missing_thread_is_refused_before_budget_and_run_setup():
    from services.thread_service import ThreadNotFound

    budget = Budget()
    svc, threads = service(budget)
    threads.get_thread = lambda _id: None
    with pytest.raises(ThreadNotFound):
        start(svc, member("finance"))
    assert budget.calls == [] and svc.run_broker.get("t-1") is None
