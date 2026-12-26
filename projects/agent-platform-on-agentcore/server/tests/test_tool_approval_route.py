"""The person in the chat answers "may this tool run?".

Only the conversation's owner may answer — an admin too is somebody else here:
allowing a tool is acting as that person, not administering the platform. The
answer is a row in a table, so the server task that receives it need not be
the one running the turn.
"""
import os
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core.auth as auth  # noqa: E402
import core.dependencies as deps  # noqa: E402
import routes.threads as thread_routes  # noqa: E402
from agents.agentcore_client import AgentCoreClient  # noqa: E402
from models.thread import Thread  # noqa: E402
from services.thread_service import ThreadForbidden, ThreadNotFound  # noqa: E402
from services.tool_approval_service import ToolApprovalService  # noqa: E402
from test_tool_approval_service import FakeApprovalRepository  # noqa: E402

OWNER = auth.AuthUser(sub="sub-owner", username="owner", groups=["user"])
OTHER = auth.AuthUser(sub="sub-other", username="other", groups=["user"])
ADMIN = auth.AuthUser(sub="sub-admin", username="admin", groups=["admin"])
THREAD = "0123456789abcdef0123456789abcdef-thread"  # already a valid session id
SID = AgentCoreClient._session_id(THREAD)
HOOK = "arn:aws:lambda:us-east-1:1:function:hook"
URL = f"/threads/{THREAD}/tool-approvals/tooluse_1"


class Threads:
    """ThreadService.require_owned over one thread owned by OWNER."""

    def require_owned(self, thread_id, owner_sub, is_admin=False):
        if thread_id != THREAD:
            raise ThreadNotFound(thread_id)
        if not is_admin and owner_sub != OWNER.sub:
            raise ThreadForbidden(thread_id)
        return Thread(thread_id=THREAD, created_at="x", updated_at="x", values={}, metadata={},
                      owner_sub=OWNER.sub)


class Ledger:
    def __init__(self):
        self.entries = []

    def record(self, actor, action, target, **fields):
        self.entries.append({"actor": actor.sub, "action": action, "target": target, **fields})
        return {"id": "a1"}


@pytest.fixture
def env(monkeypatch):
    repo = FakeApprovalRepository()
    repo.rows[(f"SESSION#{SID}", "CALL#tooluse_1")] = {
        "pk": f"SESSION#{SID}", "sk": "CALL#tooluse_1", "status": "PENDING", "tool_name": "shell",
        "tool_type": "builtin", "tool_input": '{"command": "rm -rf build --token=s3cret"}',
        "input_truncated": False, "created_at": 1, "deadline": 10**12, "expires_at": 10**12,
        "verified": True, "owner_sub": OWNER.sub, "run_id": "first",
    }
    ledger = Ledger()
    monkeypatch.setattr(thread_routes, "thread_service", Threads())
    monkeypatch.setattr(thread_routes, "tool_approval_service",
                        ToolApprovalService(repository=repo, lambda_arn=HOOK))
    monkeypatch.setattr(deps, "audit_service", ledger)
    app = FastAPI()
    app.include_router(thread_routes.router)
    who = {"user": OWNER}
    app.dependency_overrides[auth.current_user] = lambda: who["user"]
    return TestClient(app), repo, ledger, who


def status_of(repo):
    return repo.rows[(f"SESSION#{SID}", "CALL#tooluse_1")]["status"]


def test_the_owner_allows_once(env):
    client, repo, ledger, _ = env
    res = client.post(URL, json={"decision": "allow_once"})
    assert res.status_code == 200 and res.json() == {"outcome": "allowed"}
    assert status_of(repo) == "ALLOWED"
    assert ledger.entries == [{"actor": OWNER.sub, "action": "tool.approve", "target": f"thread/{THREAD}",
                               "after": {"tool": "shell", "scope": "once"}}]


def test_the_owner_allows_for_the_conversation(env):
    client, repo, ledger, _ = env
    res = client.post(URL, json={"decision": "allow_for_thread"})
    assert res.json() == {"outcome": "allowed_for_thread"}
    assert (f"SESSION#{SID}", "GRANT#shell") in repo.rows
    assert ledger.entries[0]["after"] == {"tool": "shell", "scope": "thread"}


def test_the_owner_refuses(env):
    client, repo, ledger, _ = env
    res = client.post(URL, json={"decision": "deny"})
    assert res.json() == {"outcome": "denied"}
    assert status_of(repo) == "DENIED"
    assert ledger.entries[0]["action"] == "tool.deny"
    assert ledger.entries[0]["after"] == {"tool": "shell"}


def test_the_tool_input_never_reaches_the_audit_record(env):
    client, _, ledger, _ = env
    client.post(URL, json={"decision": "allow_once"})
    assert "s3cret" not in repr(ledger.entries)


@pytest.mark.parametrize("someone_else", [OTHER, ADMIN])
def test_nobody_else_may_answer_not_even_an_admin(env, someone_else):
    client, repo, ledger, who = env
    who["user"] = someone_else
    res = client.post(URL, json={"decision": "allow_once"})
    assert res.status_code == 403
    assert status_of(repo) == "PENDING" and not ledger.entries


def test_a_second_answer_is_a_conflict(env):
    client, repo, ledger, _ = env
    client.post(URL, json={"decision": "deny"})
    res = client.post(URL, json={"decision": "allow_for_thread"})
    assert res.status_code == 409
    assert status_of(repo) == "DENIED" and len(ledger.entries) == 1


def test_an_unknown_call_or_thread_is_not_found(env):
    client, _, _, _ = env
    assert client.post(f"/threads/{THREAD}/tool-approvals/nope", json={"decision": "deny"}).status_code == 404
    assert client.post("/threads/other/tool-approvals/tooluse_1", json={"decision": "deny"}).status_code == 404


def test_an_unknown_decision_is_rejected(env):
    client, repo, _, _ = env
    assert client.post(URL, json={"decision": "maybe"}).status_code == 422
    assert client.post(URL, json={}).status_code == 422
    assert status_of(repo) == "PENDING"


def test_where_confirmation_is_not_deployed_the_route_is_not_found(env, monkeypatch):
    client, _, _, _ = env
    monkeypatch.setattr(thread_routes, "tool_approval_service", ToolApprovalService())
    assert client.post(URL, json={"decision": "deny"}).status_code == 404


def test_it_needs_no_run_on_this_server_task(env):
    """The answer may land on a task that is not running the turn: the route
    touches the table only, never the run broker."""
    client, _, _, _ = env
    assert not hasattr(thread_routes.streaming_service, "_poisoned")
    thread_routes_streaming = thread_routes.streaming_service
    try:
        thread_routes.streaming_service = None  # any use would raise
        assert client.post(URL, json={"decision": "allow_once"}).status_code == 200
    finally:
        thread_routes.streaming_service = thread_routes_streaming


def test_stop_after_a_run_ended_leaves_later_questions_alone(env, monkeypatch):
    client, repo, _, _ = env
    monkeypatch.setattr(thread_routes, "_cancel_run", lambda *args: None)
    assert client.post(f"/threads/{THREAD}/runs/cancel").json() == {"cancelled": False}
    assert status_of(repo) == "PENDING"


def test_stop_from_another_task_only_refuses_questions_from_the_target_run(env, monkeypatch):
    client, repo, _, _ = env
    pk = f"SESSION#{SID}"
    repo.rows[(pk, "CALL#later")] = {**repo.rows[(pk, "CALL#tooluse_1")], "sk": "CALL#later", "run_id": "next"}
    monkeypatch.setattr(thread_routes, "_cancel_run", lambda *args: "first")
    assert client.post(f"/threads/{THREAD}/runs/cancel").json() == {"cancelled": True}
    assert status_of(repo) == "DENIED"
    assert repo.rows[(pk, "CALL#later")]["status"] == "PENDING"


def test_stop_by_an_admin_leaves_another_persons_question_open(env, monkeypatch):
    """An admin passes the thread check, but the card asks the owner: a Stop
    that cancelled nothing of the admin's must not answer it."""
    client, repo, _, who = env
    who["user"] = ADMIN
    monkeypatch.setattr(thread_routes, "_cancel_run", lambda thread_id, user, request: False)
    assert client.post(f"/threads/{THREAD}/runs/cancel").status_code == 200
    assert status_of(repo) == "PENDING"


def test_stop_on_a_thread_with_no_row_answers_nobodys_question(env, monkeypatch):
    """A first turn's thread row may not exist yet, so a Stop is let through on
    404 — that pass must not let any signed-in user deny the questions of a
    session they do not own."""
    client, repo, _, who = env
    who["user"] = OTHER
    unborn = "fedcba9876543210fedcba9876543210-thread"
    unborn_sid = AgentCoreClient._session_id(unborn)
    repo.rows[(f"SESSION#{unborn_sid}", "CALL#tooluse_9")] = {
        "pk": f"SESSION#{unborn_sid}", "sk": "CALL#tooluse_9", "status": "PENDING", "run_id": "first",
        "tool_name": "shell", "tool_type": "builtin", "tool_input": "{}", "input_truncated": False,
        "created_at": 1, "deadline": 10**12, "expires_at": 10**12,
    }
    monkeypatch.setattr(thread_routes, "_cancel_run", lambda thread_id, user, request: False)
    assert client.post(f"/threads/{unborn}/runs/cancel").status_code == 200
    assert repo.rows[(f"SESSION#{unborn_sid}", "CALL#tooluse_9")]["status"] == "PENDING"


def test_stop_that_cancelled_the_callers_own_first_turn_releases_its_question(env, monkeypatch):
    """Before the row exists the run's reservation is the proof of ownership."""
    client, repo, _, who = env
    unborn = "fedcba9876543210fedcba9876543210-thread"
    unborn_sid = AgentCoreClient._session_id(unborn)
    repo.rows[(f"SESSION#{unborn_sid}", "CALL#tooluse_9")] = {
        "pk": f"SESSION#{unborn_sid}", "sk": "CALL#tooluse_9", "status": "PENDING", "run_id": "first",
        "tool_name": "shell", "tool_type": "builtin", "tool_input": "{}", "input_truncated": False,
        "created_at": 1, "deadline": 10**12, "expires_at": 10**12,
    }
    monkeypatch.setattr(thread_routes, "_cancel_run", lambda thread_id, user, request: "first")
    assert client.post(f"/threads/{unborn}/runs/cancel").status_code == 200
    assert repo.rows[(f"SESSION#{unborn_sid}", "CALL#tooluse_9")]["status"] == "DENIED"


def test_an_answer_to_a_question_the_stream_never_announced_is_not_found(env):
    """A row someone wrote by invoking the hook Lambda directly: no card was
    shown for it, and an answer to it is 404 like any unknown call."""
    client, repo, ledger, _ = env
    repo.rows[(f"SESSION#{SID}", "CALL#tooluse_1")]["verified"] = False
    response = client.post(URL, json={"decision": "allow_once"})
    assert response.status_code == 404
    assert status_of(repo) == "PENDING"
