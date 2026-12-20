"""Exercise ownership at the API and persistence boundaries with offline services."""

import importlib
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api import agentcore_runtime, auth, session
from api.cost_tracker import CostTracker
from api.persistence import PersistenceLayer
from api.users import UserCtx


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "jwt")
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "us-east-1_test")
    monkeypatch.setenv("COGNITO_APP_CLIENT_ID", "test")
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    server = importlib.import_module("api.server")
    identities = {
        "alice": UserCtx(user_id="alice", team_id="team-alpha"),
        "bob": UserCtx(user_id="bob", team_id="team-alpha"),
        "admin": UserCtx(user_id="operator", role="admin"),
    }
    monkeypatch.setattr(auth, "verify_jwt", identities.__getitem__)
    monkeypatch.setattr(session, "_store", session.SessionStore())
    monkeypatch.setattr(session, "SESSIONS_TABLE", "")
    monkeypatch.setattr(server, "_chat_history", [])
    monkeypatch.setattr(server, "get_persistence", Mock(return_value=Mock()))
    monkeypatch.setattr(server, "get_tracker", Mock(return_value=CostTracker()))
    monkeypatch.setattr(server, "enforce_budget", Mock())
    monkeypatch.setattr(server, "record_usage", Mock())
    monkeypatch.setattr(server, "record_genai_metrics", Mock())
    monkeypatch.setattr(server, "emit", Mock())
    monkeypatch.setattr(server, "invoke_runtime", Mock(return_value={"response": "Sample answer"}))
    runtime_client = Mock()
    runtime_client.invoke_agent_runtime.return_value = {"response": [b'{"response":"Sample answer"}']}
    monkeypatch.setattr(agentcore_runtime, "_get_client", lambda: runtime_client)
    monkeypatch.setattr(agentcore_runtime, "_get_runtime_arn", lambda: "test-runtime")
    return server


def client_for(app, identity):
    return TestClient(app.app, headers={"Authorization": f"Bearer {identity}"})


@pytest.mark.parametrize("endpoint", ["/chat", "/chat/stream"])
def test_chat_and_history_follow_the_verified_owner(app, endpoint):
    alice, bob, admin = (client_for(app, name) for name in ("alice", "bob", "admin"))
    result = alice.post(endpoint, json={"prompt": "Sales today?"})
    assert result.status_code == 200, result.text
    sid = result.headers["X-Session-Id"] if endpoint.endswith("/stream") else result.json()["session_id"]
    assert alice.post(endpoint, json={"prompt": "And yesterday?", "session_id": sid}).status_code == 200
    assert app.get_persistence().persist_chat.call_args.args[0]["owner_id"] == "alice"
    assert alice.get("/chat/history").json()["count"] == 2
    assert alice.get(f"/sessions/{sid}/turns").json()["turn_count"] == 2
    assert alice.get("/sessions").json()["count"] == 1
    assert admin.get(f"/sessions/{sid}/turns").json()["turn_count"] == 2
    assert bob.get("/chat/history").json()["count"] == 0
    assert bob.get("/sessions").json()["count"] == 0
    for prefix in ("/session", "/cost", "/circuit"):
        assert alice.get(f"{prefix}/{sid}").status_code == 200
        assert bob.get(f"{prefix}/{sid}").status_code == 404
    assert bob.get(f"/sessions/{sid}/turns").status_code == 404
    assert bob.post(endpoint, json={"prompt": "Hello", "session_id": sid}).status_code == 404
    assert bob.post(endpoint, json={"prompt": "Hello", "session_id": "unknown"}).status_code == 404
    assert alice.post(endpoint, json={"prompt": "Hello", "budget_usd": 1}).status_code == 403
    assert alice.post(endpoint, json={"prompt": "Hello", "enable_guardrails": False}).status_code == 403
    assert alice.post(endpoint, json={"prompt": "Hello", "enable_guardrails": True}).status_code == 200
    assert admin.post(endpoint, json={"prompt": "Hello", "enable_guardrails": False}).status_code == 200


def test_legacy_history_and_sessions_are_admin_read_only(app):
    alice, admin = (client_for(app, name) for name in ("alice", "admin"))
    legacy = PersistenceLayer._restore_session({"session_id": "legacy"})
    session.get_session_store()._sessions["legacy"] = legacy
    app._chat_history.append({"session_id": "legacy", "prompt": "old"})
    assert alice.get("/chat/history").json()["history"] == []
    assert alice.get("/sessions").json()["sessions"] == []
    assert admin.get("/chat/history").json()["count"] == 1
    assert admin.get("/sessions/legacy/turns").json()["turn_count"] == 1
    for client in (alice, admin):
        assert client.post("/chat", json={"prompt": "Hello", "session_id": "legacy"}).status_code == 404


def test_directory_and_budget_scope_precedes_data_lookup(app, monkeypatch):
    lookup = Mock(return_value={})
    for name in ("get_directory_entry", "get_user_usage", "get_team_usage", "get_budget_state"):
        monkeypatch.setattr(app, name, lookup)
    alice = client_for(app, "alice")
    for path in ("/users/bob", "/teams/team-beta", "/budgets/user/bob", "/budgets/team/team-beta"):
        assert alice.get(path).status_code == 404
    lookup.assert_not_called()
    for path in ("/users/alice", "/teams/team-alpha", "/budgets/user/alice", "/budgets/team/team-alpha"):
        assert alice.get(path).status_code == 200
    assert client_for(app, "admin").get("/users/bob").status_code == 200


def test_registry_search_only_returns_published_records_to_members(app, monkeypatch):
    monkeypatch.setenv("REGISTRY_ID", "test")
    registry = Mock()
    registry.search_registry_records.return_value = {"registryRecords": [
        {"name": "public tool", "status": "APPROVED"},
        {"name": "draft tool", "status": "DRAFT"},
        {"name": "unknown status"},
    ]}
    monkeypatch.setattr(app.boto3, "client", Mock(return_value=registry))
    monkeypatch.setattr(app, "_get_a2a_names", set)
    for identity, expected_count in (("alice", 1), ("admin", 3)):
        res = client_for(app, identity).post("/registry/search", json={"query": "tool"})
        assert res.status_code == 200
        assert res.json()["total"] == expected_count
        assert res.json()["records"][0]["name"] == "public tool"


def test_session_and_turn_persistence_preserve_owner_on_cold_read(monkeypatch):
    layer = object.__new__(PersistenceLayer)
    table = Mock()
    monkeypatch.setattr(layer, "_session_table", lambda: table)
    monkeypatch.setattr(layer, "_chat_table", lambda: table)
    monkeypatch.setattr(session, "SESSIONS_TABLE", "test")
    monkeypatch.setattr(session, "get_persistence", lambda: layer)
    created = session.SessionStore().create("alice")
    claim = table.put_item.call_args.kwargs
    assert claim["ConditionExpression"] == "attribute_not_exists(session_id)"
    assert claim["Item"]["owner_id"] == "alice"
    layer.persist_session_sync(created)
    saved = table.put_item.call_args.kwargs
    assert saved["ExpressionAttributeValues"][":owner"] == "alice"
    table.get_item.return_value = {"Item": saved["Item"]}
    assert session.SessionStore().get(created.session_id).owner_id == "alice"
    table.get_item.assert_called_with(Key={"session_id": created.session_id}, ConsistentRead=True)
    layer.persist_chat_sync({"session_id": created.session_id, "owner_id": "alice"})
    assert table.put_item.call_args.kwargs["Item"]["owner_id"] == "alice"
