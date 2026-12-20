"""Dashboard integration tests using local doubles for AgentCore and persistence."""
import asyncio
import importlib
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from api import agentcore_optimization, auth
from api.users import UserCtx


@pytest.fixture
def dashboard(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "jwt")
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "us-east-1_test")
    monkeypatch.setenv("COGNITO_APP_CLIENT_ID", "test-client")
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    server = importlib.import_module("api.server")
    monkeypatch.setattr(auth, "verify_jwt", lambda token: UserCtx(user_id="test", role=token))
    monkeypatch.setattr(server, "_optimization_state", {
        "stage": "recommending", "active_recommendation": {"recommendation_id": "active"},
    })
    persistence = Mock()
    monkeypatch.setattr(server, "get_persistence", lambda: persistence)
    client = TestClient(server.app, headers={"Authorization": "Bearer admin"})
    return server, client, persistence


@pytest.mark.parametrize("status,stage", [("COMPLETED", "recommended"), ("FAILED", "idle")])
def test_active_recommendation_requires_explicit_refresh(monkeypatch, dashboard, status, stage):
    server, client, persistence = dashboard
    def detail(recommendation_id):
        return {"recommendation_id": recommendation_id, "status": status}

    monkeypatch.setattr(agentcore_optimization, "get_recommendation", detail)
    for recommendation_id in ("previous", "active"):
        response = client.get(f"/optimization/recommendations/{recommendation_id}")
        assert response.json() == detail(recommendation_id)
        assert server._optimization_state["stage"] == "recommending"
        assert server._optimization_state["active_recommendation"] == {"recommendation_id": "active"}
    path = "/optimization/recommendations/active/refresh"
    assert client.post(path, headers={"Authorization": "Bearer member"}).status_code == 403
    persistence.persist_optimization_state.assert_not_called()
    assert client.post(path).json() == detail("active")
    assert server._optimization_state == {"stage": stage, "active_recommendation": detail("active")}
    assert client.post(path).status_code == 200
    persistence.persist_optimization_state.assert_called_once_with(server._optimization_state)


def test_late_refresh_preserves_replacement(monkeypatch, dashboard):
    server, client, persistence = dashboard

    def replace_run(recommendation_id):
        server._optimization_state.update(stage="recommending", active_recommendation={"recommendation_id": "new"})
        return {"recommendation_id": recommendation_id, "status": "COMPLETED"}

    monkeypatch.setattr(agentcore_optimization, "get_recommendation", replace_run)
    assert client.post("/optimization/recommendations/active/refresh").status_code == 409
    assert server._optimization_state["stage"] == "recommending"
    assert server._optimization_state["active_recommendation"] == {"recommendation_id": "new"}
    persistence.persist_optimization_state.assert_not_called()


def test_trace_stream_route_reaches_subscription(monkeypatch, dashboard):
    server, client, _ = dashboard
    events = asyncio.Queue()
    events.put_nowait({"type": "trace_end", "data": {"trace_id": "finished"}})

    async def next_event():
        if events.empty():
            raise asyncio.CancelledError
        return events.get_nowait()

    queue = Mock(get=next_event)
    subscribe = Mock(return_value=queue)
    unsubscribe = Mock()
    monkeypatch.setattr(server, "subscribe_span_events", subscribe)
    monkeypatch.setattr(server, "unsubscribe_span_events", unsubscribe)
    assert client.get("/traces/stream", headers={"Authorization": "Bearer member"}).status_code == 403
    subscribe.assert_not_called()
    response = client.get("/traces/stream")
    assert response.headers["content-type"].startswith("text/event-stream")
    assert 'event: trace_end\ndata: {"trace_id": "finished"}' in response.text
    unsubscribe.assert_called_once_with(queue)


@pytest.mark.parametrize("expires_at", [None, 100])
def test_idle_trace_stream_expires_and_unsubscribes(monkeypatch, dashboard, expires_at):
    server, client, _ = dashboard
    queue = asyncio.Queue()
    unsubscribe = Mock()
    # Exercise both the normal reconnect interval and an earlier token expiry.
    lifetime = 0.01 if expires_at is None else 60
    clock = Mock(wraps=server.time)
    clock.time.return_value = 99.99
    monkeypatch.setattr(server, "time", clock)
    monkeypatch.setattr(auth, "verify_jwt", lambda token: UserCtx(user_id="test", role="admin", expires_at=expires_at))
    monkeypatch.setattr(server, "_TRACE_STREAM_LIFETIME_SECONDS", lifetime)
    monkeypatch.setattr(server, "subscribe_span_events", lambda: queue)
    monkeypatch.setattr(server, "unsubscribe_span_events", unsubscribe)
    response = client.get("/traces/stream")
    assert response.status_code == 200
    assert response.text == ""
    unsubscribe.assert_called_once_with(queue)
