"""
API 인증/인가 회귀 테스트 (CWE-306 재발 방지).

실행: AUTH_MODE 등은 테스트가 직접 설정한다.
    pytest tests/test_api_auth.py
"""

import importlib
import os
import sys
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from api import users  # noqa: E402
from api.users import UserCtx, authorize_request, current_user  # noqa: E402


def _mini_app() -> FastAPI:
    app = FastAPI(dependencies=[Depends(authorize_request)])

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.get("/users")
    def list_users_route():
        return {"users": []}

    @app.post("/chat")
    def chat(ctx: UserCtx = Depends(current_user)):
        return {"user": ctx.user_id, "role": ctx.role}

    @app.post("/optimization/deploy")
    def deploy():
        return {"deployed": True}

    @app.put("/registry/records/{rid}/approve")
    def approve(rid: str):
        return {"approved": rid}

    return app


# --- AUTH_MODE resolution (fail-closed) ---


@pytest.mark.parametrize("value,expected", [("jwt", "jwt"), ("cognito", "jwt"), ("COGNITO", "jwt"), ("header", "header")])
def test_auth_mode_aliases(monkeypatch, value, expected):
    monkeypatch.setenv("AUTH_MODE", value)
    assert users.resolve_auth_mode() == expected


def test_auth_mode_defaults_to_jwt(monkeypatch):
    monkeypatch.delenv("AUTH_MODE", raising=False)
    assert users.resolve_auth_mode() == "jwt"


@pytest.mark.parametrize("value", ["none", "off", "disabled", ""])
def test_unknown_auth_mode_refuses(monkeypatch, value):
    monkeypatch.setenv("AUTH_MODE", value)
    with pytest.raises(RuntimeError):
        users.resolve_auth_mode()


def test_jwt_mode_requires_cognito_config(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "cognito")
    monkeypatch.delenv("COGNITO_USER_POOL_ID", raising=False)
    monkeypatch.delenv("COGNITO_APP_CLIENT_ID", raising=False)
    with pytest.raises(RuntimeError):
        users.validate_auth_config()


# --- JWT mode (shipped .env.example uses AUTH_MODE=cognito/jwt) ---


@pytest.mark.parametrize("mode", ["jwt", "cognito"])
def test_jwt_mode_rejects_missing_token_and_spoofed_headers(monkeypatch, mode):
    monkeypatch.setenv("AUTH_MODE", mode)
    client = TestClient(_mini_app())
    spoof = {"X-User-Id": "admin", "X-User-Role": "admin"}

    assert client.get("/health").status_code == 200
    assert client.get("/users").status_code == 401
    assert client.post("/chat", headers=spoof).status_code == 401
    assert client.post("/optimization/deploy", json={"system_prompt": "x"}, headers=spoof).status_code == 401
    assert client.put("/registry/records/r1/approve", headers=spoof).status_code == 401


def test_jwt_mode_rejects_garbage_token(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "jwt")
    client = TestClient(_mini_app())
    r = client.get("/users", headers={"Authorization": "Bearer not-a-jwt"})
    assert r.status_code == 401


def test_jwt_mode_role_enforcement(monkeypatch):
    """검증된 토큰이라도 admin 그룹이 아니면 관리 API는 403."""
    monkeypatch.setenv("AUTH_MODE", "jwt")
    from api import auth

    member = UserCtx(user_id="u1", team_id="team-alpha", role="member")
    admin = UserCtx(user_id="u2", team_id="admin", role="admin")
    tokens = {"member-token": member, "admin-token": admin}
    monkeypatch.setattr(auth, "verify_jwt", lambda t: tokens[t])

    client = TestClient(_mini_app())
    m = {"Authorization": "Bearer member-token"}
    a = {"Authorization": "Bearer admin-token"}

    assert client.get("/users", headers=m).status_code == 200
    assert client.post("/chat", headers=m).json() == {"user": "u1", "role": "member"}
    assert client.post("/optimization/deploy", headers=m).status_code == 403
    assert client.put("/registry/records/r1/approve", headers=m).status_code == 403
    assert client.post("/optimization/deploy", headers=a).status_code == 200
    assert client.put("/registry/records/r1/approve", headers=a).status_code == 200


def test_custom_role_cannot_grant_admin(monkeypatch):
    """custom:role='admin'이어도 Cognito admin 그룹이 아니면 admin이 아니다."""
    from api import auth

    claims = {"sub": "u1", "token_use": "id", "cognito:groups": ["team-alpha"], "custom:role": "admin"}
    monkeypatch.setattr(auth, "_get_signing_key", lambda t: {})
    monkeypatch.setattr(auth.jwt, "decode", lambda *a, **k: claims)
    ctx = auth.verify_jwt("t")
    assert ctx.role == "member"
    assert ctx.team_id == "team-alpha"

    claims["cognito:groups"] = ["admin"]
    assert auth.verify_jwt("t").role == "admin"


# --- Header mode (local dev only) ---


def test_header_mode_requires_identity(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "header")
    client = TestClient(_mini_app())
    assert client.get("/users").status_code == 401
    assert client.get("/users", headers={"X-User-Id": "alice"}).status_code == 200
    assert client.post("/optimization/deploy", headers={"X-User-Id": "alice"}).status_code == 403


# --- Real server: every route is behind the global gate ---


def test_server_routes_all_gated(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "header")
    server = importlib.import_module("api.server")

    assert any(d.dependency is authorize_request for d in server.app.router.dependencies)
    api_routes = [r for r in server.app.routes if isinstance(r, APIRoute)]
    assert len(api_routes) > 60
    for r in api_routes:
        assert any(d.call is authorize_request for d in r.dependant.dependencies), r.path

    client = TestClient(server.app)
    for method, path in [
        ("get", "/users"),
        ("get", "/system-prompt"),
        ("post", "/optimization/deploy"),
        ("put", "/registry/records/r1/approve"),
        ("post", "/budgets"),
        ("delete", "/evaluations/online/config/c1"),
    ]:
        assert getattr(client, method)(path).status_code == 401, (method, path)
        if method != "get":
            r = getattr(client, method)(path, headers={"X-User-Id": "alice"})
            assert r.status_code == 403, (method, path)
