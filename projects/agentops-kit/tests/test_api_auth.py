"""Offline regression tests for API authentication and route policy."""

import importlib
import sys
import time
from pathlib import Path
from unittest.mock import Mock

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI, HTTPException
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from jose import jwk

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from api import auth, users
from api.users import UserCtx, authorize_request, current_user


def _mini_app() -> FastAPI:
    app = FastAPI(dependencies=[Depends(authorize_request)])

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.post("/health")
    @app.put("/chat")
    @app.get("/users")
    @app.post("/optimization/deploy")
    @app.put("/registry/records/{rid}/approve")
    def admin_operation():
        return {"ok": True}

    @app.post("/chat")
    @app.post("/registry/search")
    @app.get("/users/{user_id}")
    def member_operation(ctx: UserCtx = Depends(current_user)):
        return {"user": ctx.user_id, "role": ctx.role}

    return app


@pytest.fixture
def identities(monkeypatch):
    tokens = {
        "member": UserCtx(user_id="u1", team_id="team-alpha", role="member"),
        "admin": UserCtx(user_id="u2", role="admin"),
    }
    monkeypatch.setattr(auth, "verify_jwt", tokens.__getitem__)
    return {name: {"Authorization": f"Bearer {name}"} for name in tokens}


@pytest.mark.parametrize("value", ["jwt", "cognito", "COGNITO"])
def test_auth_mode_aliases(monkeypatch, value):
    monkeypatch.setenv("AUTH_MODE", value)
    assert users.resolve_auth_mode() == "jwt"


def test_auth_mode_defaults_to_jwt(monkeypatch):
    monkeypatch.delenv("AUTH_MODE", raising=False)
    assert users.resolve_auth_mode() == "jwt"


@pytest.mark.parametrize("value", ["header", "none", "off", "disabled", ""])
def test_unsupported_auth_mode_refuses_startup(monkeypatch, value):
    monkeypatch.setenv("AUTH_MODE", value)
    with pytest.raises(RuntimeError, match="Unsupported AUTH_MODE"):
        users.validate_auth_config()


def test_jwt_mode_requires_cognito_config(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "cognito")
    monkeypatch.delenv("COGNITO_USER_POOL_ID", raising=False)
    monkeypatch.delenv("COGNITO_APP_CLIENT_ID", raising=False)
    with pytest.raises(RuntimeError, match="COGNITO_USER_POOL_ID, COGNITO_APP_CLIENT_ID"):
        users.validate_auth_config()


def test_identity_headers_are_ignored(identities):
    client = TestClient(_mini_app())
    headers = {
        "X-User-Id": "other",
        "X-Team-Id": "other",
        "X-User-Role": "admin",
        "X-Forwarded-For": "127.0.0.1",
    }
    assert client.get("/health").status_code == 200
    assert client.post("/health", headers=headers).status_code == 401
    assert client.post("/chat", headers=headers).status_code == 401
    headers.update(identities["member"])
    assert client.post("/chat", headers=headers).json() == {"user": "u1", "role": "member"}
    assert client.get("/users", headers=headers).status_code == 403


def test_invalid_token_is_unauthenticated():
    client = TestClient(_mini_app())
    assert client.get("/users", headers={"Authorization": "Bearer not-a-jwt"}).status_code == 401


def test_signed_cognito_token_requires_audience_issuer_expiry_and_subject(monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    issuer = "https://issuer.example/pool"
    monkeypatch.setattr(auth, "CLIENT_ID", "test-client")
    monkeypatch.setattr(auth, "ISSUER", issuer)
    public_key = jwk.construct(key.public_key(), "RS256").to_dict()
    public_key["kid"] = "test-key"
    monkeypatch.setattr(auth, "_get_jwks", lambda: {"keys": [public_key]})
    claims = {"sub": "u1", "iss": issuer, "aud": "test-client", "exp": int(time.time()) + 300, "token_use": "id"}

    def signed(claims):
        return auth.jwt.encode(claims, key, algorithm="RS256", headers={"kid": "test-key"})

    assert auth.verify_jwt(signed(claims)) == UserCtx(user_id="u1", expires_at=claims["exp"])
    for required in ("aud", "iss", "exp", "sub"):
        with pytest.raises(HTTPException) as error:
            auth.verify_jwt(signed({k: v for k, v in claims.items() if k != required}))
        assert error.value.status_code == 401, required


def test_route_policy_uses_matched_template_and_http_method(identities):
    client = TestClient(_mini_app(), root_path="/api")
    for method, path in [("GET", "/users/u1"), ("POST", "/chat"), ("POST", "/registry/search")]:
        response = client.request(method, "/api" + path, headers=identities["member"])
        assert response.json() == {"user": "u1", "role": "member"}

    for method, path in [
        ("POST", "/health"), ("PUT", "/chat"), ("GET", "/users"),
        ("PUT", "/registry/records/r1/approve"), ("POST", "/optimization/deploy"),
    ]:
        assert client.request(method, "/api" + path, headers=identities["member"]).status_code == 403
        assert client.request(method, "/api" + path, headers=identities["admin"]).status_code == 200


@pytest.mark.parametrize(("groups", "custom_role", "expected_team", "expected_role"), [
    (["team-alpha"], "admin", "team-alpha", "member"),
    (["team-alpha"], "team_admin", "team-alpha", "member"),
    (["team-alpha", "admin"], "member", "team-alpha", "admin"),
    (["admin"], "member", None, "admin"),
    (["default"], "member", None, "member"),
    (["default", "team-beta"], "member", "team-beta", "member"),
    ([], "admin", None, "member"),
])
def test_identity_comes_from_cognito_groups(monkeypatch, groups, custom_role, expected_team, expected_role):
    claims = {"sub": "u1", "token_use": "id", "cognito:groups": groups, "custom:role": custom_role}
    monkeypatch.setattr(auth, "_get_signing_key", lambda token: {})
    monkeypatch.setattr(auth.jwt, "decode", lambda *args, **kwargs: claims)
    assert auth.verify_jwt("test") == UserCtx(user_id="u1", team_id=expected_team, role=expected_role)


@pytest.mark.parametrize("claims", [
    {"sub": "u1", "token_use": "access"},
    {"sub": "u1", "token_use": "id", "cognito:groups": "admin"},
    {"sub": "", "token_use": "id"},
])
def test_invalid_identity_claims_fail_closed(monkeypatch, claims):
    monkeypatch.setattr(auth, "_get_signing_key", lambda token: {})
    monkeypatch.setattr(auth.jwt, "decode", lambda *args, **kwargs: claims)
    with pytest.raises(HTTPException) as error:
        auth.verify_jwt("test")
    assert error.value.status_code == 401


@pytest.mark.parametrize("team", [None, "team-alpha"])
def test_usage_and_budgets_follow_team_membership(monkeypatch, team):
    usage_table = Mock()
    budget_table = Mock()
    budget_state = Mock(return_value={"status": "ok"})
    monkeypatch.setattr(users, "_usage_table", lambda: usage_table)
    monkeypatch.setattr(users, "_budget_table", lambda: budget_table)
    monkeypatch.setattr(users, "get_budget_state", budget_state)
    ctx = UserCtx(user_id="u1", team_id=team)

    users.enforce_budget(ctx)
    users._write_usage_sync(users.UsageRecord(user_id="u1", team_id=team, timestamp="2026-01-01T12:00:00Z"))
    item = usage_table.put_item.call_args.kwargs["Item"]
    expected = [("user", "u1")]
    if team:
        assert item["team_id"] == team
        expected.append(("team", team))
    else:
        assert "team_id" not in item
    assert [call.args for call in budget_state.call_args_list] == expected
    assert [call.kwargs["Key"]["entity_id"] for call in budget_table.update_item.call_args_list] == [
        f"{kind}#{value}" for kind, value in expected
    ]


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "jwt")
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "us-east-1_test")
    monkeypatch.setenv("COGNITO_APP_CLIENT_ID", "test-client")
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    return importlib.import_module("api.server")


@pytest.mark.parametrize("table_name", ["_budget_table", "_directory_table"])
def test_unavailable_budget_data_stops_chat_and_budget_reads(server, identities, monkeypatch, table_name):
    table = Mock()
    table.get_item.return_value = {}
    monkeypatch.setattr(users, "_budget_table", lambda: table)
    monkeypatch.setattr(users, "_directory_table", lambda: table)
    monkeypatch.setattr(users, table_name, Mock(side_effect=RuntimeError("storage provider details")))
    runtime = Mock()
    monkeypatch.setattr(server, "invoke_runtime", runtime)

    client = TestClient(server.app)
    for method, path, body in [
        ("POST", "/chat", {"prompt": "test"}),
        ("POST", "/chat/stream", {"prompt": "test"}),
        ("GET", "/budgets/user/u1", None),
    ]:
        response = client.request(method, path, json=body, headers=identities["member"])
        assert response.status_code == 503, path
        assert response.json() == {"detail": "Budget data unavailable"}, path
    runtime.assert_not_called()


def test_server_routes_all_gated(server, identities):

    assert any(d.dependency is authorize_request for d in server.app.router.dependencies)
    api_routes = [r for r in server.app.routes if isinstance(r, APIRoute)]
    assert len(api_routes) > 60
    for route in api_routes:
        assert any(d.call is authorize_request for d in route.dependant.dependencies), route.path
    assert users.MEMBER_ROUTES <= {(method, r.path) for r in api_routes for method in r.methods}

    client = TestClient(server.app)
    for method, path in [
        ("GET", "/users"), ("GET", "/system-prompt"), ("GET", "/traces"),
        ("GET", "/cost"), ("GET", "/analytics/events"), ("GET", "/registry"),
        ("GET", "/observability/agent-timeline"), ("POST", "/optimization/deploy"),
        ("PUT", "/registry/records/r1/approve"), ("POST", "/budgets"),
        ("DELETE", "/evaluations/online/config/c1"),
    ]:
        assert client.request(method, path).status_code == 401, (method, path)
        assert client.request(method, path, headers=identities["member"]).status_code == 403, (method, path)
