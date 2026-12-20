"""Personal tool grants over HTTP: a person's request, an admin's decision, and the audit trail."""
import os
import sys

import pytest
from fastapi import FastAPI, Header
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import routes.org as org  # noqa: E402
import routes.tool_grants as tool_grant_routes  # noqa: E402
from core.auth import AuthUser, current_user  # noqa: E402
from services.audit_service import AuditService  # noqa: E402
from services.gateway_tool_catalog import GatewayToolCatalog  # noqa: E402
from services.org_directory_service import OrgUser  # noqa: E402
from services.team_service import TeamService  # noqa: E402
from services.tool_grant_service import ToolGrantService  # noqa: E402
from team_table_stub import Table, seed  # noqa: E402

TOOL = "ticket___create"
REASON = "분기 정산 티켓 생성 필요"
USER = AuthUser(sub="u1", username="kim", email="kim@example.com", groups=["user"])
ADMIN = AuthUser(sub="a1", username="root", email="root@example.com", groups=["admin"])


class Directory:
    def __init__(self):
        self.users = {"u1": OrgUser(sub="u1", username="kim", name="김철수", email="kim@example.com",
                                    provider="cognito", role="user")}

    def list_users(self, refresh=False):
        return list(self.users.values())

    def get_user(self, sub):
        return self.users.get(sub)


class Harness:
    def __init__(self):
        self.table = Table()
        seed(self.table, {"finance": "arn:aws:iam::1:role/f"})
        self.tools = [TOOL, "ticket___close"]
        catalog = GatewayToolCatalog(fetch=lambda: list(self.tools))
        self.service = ToolGrantService(self.table, catalog, shared_actions=[], conditioned_actions=[])
        tool_grant_routes._service_override = self.service
        tool_grant_routes._configured_override = True
        tool_grant_routes._audit_override = AuditService(self.table)
        org._teams_override = TeamService(self.table)
        org._audit_override = AuditService(self.table)
        org._directory_override = Directory()
        org._known_tools_override = lambda: list(self.tools)
        app = FastAPI()
        app.include_router(tool_grant_routes.router)
        app.include_router(org.router)
        self.app = app

    def as_(self, user):
        """One app, several callers: the user is picked per request by a header."""
        people = {"u1": USER, "a1": ADMIN}
        self.app.dependency_overrides[current_user] = lambda x_sub=Header(): people[x_sub]
        return TestClient(self.app, raise_server_exceptions=False, headers={"x-sub": user.sub})

    def actions(self):
        return [e["action"] for e in self.table.audit]


@pytest.fixture
def h():
    harness = Harness()
    yield harness
    tool_grant_routes._service_override = tool_grant_routes._configured_override = None
    tool_grant_routes._audit_override = None
    for name in ("_teams_override", "_audit_override", "_directory_override", "_known_tools_override"):
        setattr(org, name, None)


@pytest.fixture
def user_client(h):
    return h.as_(USER)


@pytest.fixture
def admin_client(h):
    return h.as_(ADMIN)


def revision(row):
    return {key: row[key] for key in ("request_id", "version")}


def _request(client, tool=TOOL, reason=REASON, days=7, **extra):
    return client.post("/api/tool-grants/requests", json={"tool": tool, "reason": reason, "days": days, **extra})


def test_user_requests_and_sees_it_pending(user_client, h):
    created = _request(user_client, thread_id="th1")
    assert created.status_code == 201
    assert created.json()["status"] == "requested" and created.json()["tool"] == TOOL
    grants = user_client.get("/api/tool-grants/mine").json()["grants"]
    assert [(g["tool"], g["status"], g["thread_id"]) for g in grants] == [(TOOL, "requested", "th1")]
    entry = h.table.audit[0]
    assert entry["action"] == "tool_grant.request" and entry["target"] == f"u1:{TOOL}"
    assert entry["actor_sub"] == "u1" and entry["after"] == {"days": 7, "reason": REASON}


def test_mine_lists_only_the_callers_rows(user_client, h):
    _request(user_client)
    h.service.grant(ADMIN, "u2", TOOL, REASON, 3)
    assert [g["sub"] for g in user_client.get("/api/tool-grants/mine").json()["grants"]] == ["u1"]


def test_duplicate_request_is_409(user_client, h):
    assert _request(user_client).status_code == 201
    again = _request(user_client)
    assert again.status_code == 409
    assert h.actions() == ["tool_grant.request"]  # the refused call left no entry


def test_invalid_request_is_400_and_unaudited(user_client, h):
    assert _request(user_client, reason="짧음").status_code == 400
    assert _request(user_client, tool="nope").status_code == 400
    assert h.table.audit == []


def test_cancelling_a_pending_request_is_204_and_unaudited(user_client, h):
    seen = revision(_request(user_client).json())
    assert user_client.delete(f"/api/tool-grants/requests/{TOOL}", params=seen).status_code == 204
    assert user_client.get("/api/tool-grants/mine").json()["grants"] == []
    assert h.actions() == ["tool_grant.request"]


def test_cancelling_what_is_not_pending_maps_404_and_409(user_client, h):
    assert user_client.delete(f"/api/tool-grants/requests/{TOOL}", params={"request_id": "gone", "version": 1}).status_code == 409
    h.service.grant(ADMIN, "u1", TOOL, REASON, 3)
    assert user_client.delete(f"/api/tool-grants/requests/{TOOL}", params={"request_id": "gone", "version": 1}).status_code == 409


def test_user_routes_are_501_without_the_table(h):
    tool_grant_routes._service_override = None
    tool_grant_routes._configured_override = False
    client = h.as_(USER)
    assert client.get("/api/tool-grants/mine").status_code == 501
    assert _request(client).status_code == 501


def test_user_cannot_reach_admin_endpoints(user_client):
    assert user_client.get("/api/org/grants").status_code == 403
    assert user_client.post(f"/api/org/grants/u1/{TOOL}/approve", json={"days": 3}).status_code == 403
    assert user_client.post(f"/api/org/grants/u1/{TOOL}/reject", json={}).status_code == 403
    assert user_client.post(f"/api/org/grants/u1/{TOOL}/revoke", json={}).status_code == 403
    assert user_client.put(f"/api/org/grants/u1/{TOOL}", json={"reason": REASON, "days": 3}).status_code == 403


def test_admin_approves_and_it_is_audited(user_client, admin_client, h):
    seen = revision(_request(user_client).json())
    done = admin_client.post(f"/api/org/grants/u1/{TOOL}/approve", json={**seen, "days": 14, "note": "확인함"})
    assert done.status_code == 200
    body = done.json()
    assert body["status"] == "active" and body["decided_by"] == "a1" and body["expires_at"] > 0
    entry = h.table.audit[-1]
    assert entry["action"] == "tool_grant.approve" and entry["target"] == f"u1:{TOOL}"
    assert entry["actor_sub"] == "a1"
    assert entry["after"] == {"days": 14, "note": "확인함", "expires_at": body["expires_at"]}


def test_reject_and_revoke_are_audited_with_their_note(user_client, admin_client, h):
    seen = revision(_request(user_client).json())
    assert admin_client.post(f"/api/org/grants/u1/{TOOL}/reject", json={**seen, "note": "불필요"}).json()["status"] == "rejected"
    reject = h.table.audit[-1]
    assert reject["action"] == "tool_grant.reject" and reject["after"] == {"note": "불필요"}
    active = h.service.grant(ADMIN, "u1", TOOL, REASON, 3)
    assert admin_client.post(f"/api/org/grants/u1/{TOOL}/revoke", json=revision(active.model_dump())).json()["status"] == "revoked"
    revoke = h.table.audit[-1]
    assert revoke["action"] == "tool_grant.revoke" and revoke["target"] == f"u1:{TOOL}"


def test_decision_errors_map_to_404_and_409(admin_client, h):
    assert admin_client.post(f"/api/org/grants/u1/{TOOL}/approve", json={"days": 3, "request_id": "gone", "version": 1}).status_code == 409
    h.service.grant(ADMIN, "u1", TOOL, REASON, 3)
    assert admin_client.post(f"/api/org/grants/u1/{TOOL}/approve", json={"days": 3, "request_id": "gone", "version": 1}).status_code == 409
    assert h.table.audit == []  # the refused approval left no entry


def test_approving_beyond_the_cap_is_400(user_client, admin_client):
    seen = revision(_request(user_client).json())
    assert admin_client.post(f"/api/org/grants/u1/{TOOL}/approve", json={**seen, "days": 9999}).status_code == 400


def test_admin_direct_grant_is_audited(admin_client, h):
    done = admin_client.put(f"/api/org/grants/u1/{TOOL}", json={"reason": REASON, "days": 5})
    assert done.status_code == 200 and done.json()["status"] == "active"
    entry = h.table.audit[-1]
    assert entry["action"] == "tool_grant.grant" and entry["target"] == f"u1:{TOOL}"
    assert entry["after"] == {"reason": REASON, "days": 5, "expires_at": done.json()["expires_at"]}


def test_admin_grant_to_self_is_400(admin_client, h):
    refused = admin_client.put(f"/api/org/grants/a1/{TOOL}", json={"reason": REASON, "days": 5})
    assert refused.status_code == 400
    assert h.table.audit == []


def test_list_joins_the_person_and_orders_by_the_filter(user_client, admin_client, h):
    _request(user_client)
    h.service.grant(ADMIN, "u2", "ticket___close", REASON, 3)
    everyone = admin_client.get("/api/org/grants").json()
    by_sub = {g["sub"]: g for g in everyone["grants"]}
    assert by_sub["u1"]["name"] == "김철수" and by_sub["u1"]["email"] == "kim@example.com"
    assert by_sub["u2"]["name"] == "" and by_sub["u2"]["email"] == ""  # not in the directory
    assert [g["sub"] for g in admin_client.get("/api/org/grants?status=active").json()["grants"]] == ["u2"]


def test_pending_count_counts_only_requested(user_client, admin_client, h):
    _request(user_client)
    h.service.grant(ADMIN, "u2", TOOL, REASON, 3)
    h.service.grant(ADMIN, "u3", TOOL, REASON, 3)
    assert admin_client.get("/api/org/grants").json()["pending"] == 1
    filtered = admin_client.get("/api/org/grants?status=active").json()
    assert len(filtered["grants"]) == 2 and filtered["pending"] == 1  # the filter does not change it


def test_grant_for_a_tool_gone_from_the_gateway_is_listed_as_stale(admin_client, h):
    h.service.grant(ADMIN, "u1", TOOL, REASON, 3)
    h.service.grant(ADMIN, "u1", "ticket___close", REASON, 3)
    h.tools.remove("ticket___close")
    rows = {g["tool"]: g for g in admin_client.get("/api/org/grants").json()["grants"]}
    assert rows[TOOL]["stale"] is False and rows["ticket___close"]["stale"] is True


def test_the_list_survives_a_gateway_read_failure_without_marking_rows_stale(user_client, admin_client, h):
    _request(user_client)
    h.service.grant(ADMIN, "u2", "ticket___close", REASON, 3)

    def boom():
        raise RuntimeError("gateway down")
    org._known_tools_override = boom
    resp = admin_client.get("/api/org/grants")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["grants"]) == 2 and all(g["stale"] is False for g in body["grants"])
    assert body["pending"] == 1


def test_the_list_reads_the_cached_gateway_catalog(admin_client, h, monkeypatch):
    calls = []

    class Catalog:
        def names(self, fresh=False):
            calls.append(fresh)
            return [TOOL]
    monkeypatch.setattr(org, "_known_tools_override", None)
    monkeypatch.setattr(org, "gateway_tool_catalog", Catalog())
    h.service.grant(ADMIN, "u1", "ticket___close", REASON, 3)
    rows = admin_client.get("/api/org/grants").json()["grants"]
    assert calls == [False] and rows[0]["stale"] is True


def test_stale_form_cannot_decide_or_cancel_a_replacement(user_client, admin_client, h):
    first = revision(_request(user_client).json())
    path = f"/api/tool-grants/requests/{TOOL}"
    assert user_client.delete(path, params=first).status_code == 204
    second = revision(_request(user_client).json())
    assert second["request_id"] != first["request_id"]
    for action in ("approve", "reject", "revoke"):
        assert admin_client.post(f"/api/org/grants/u1/{TOOL}/{action}", json={**first, "days": 2}).status_code == 409
    assert user_client.delete(path, params=first).status_code == 409
    assert h.actions() == ["tool_grant.request", "tool_grant.request"]
    assert revision(user_client.get("/api/tool-grants/mine").json()["grants"][0]) == second


def test_decision_requires_revision_from_the_list(user_client, admin_client):
    _request(user_client)
    assert admin_client.post(f"/api/org/grants/u1/{TOOL}/approve", json={"days": 3}).status_code == 422
