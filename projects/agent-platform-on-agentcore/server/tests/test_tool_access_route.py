"""GET /api/tool-grants/access: which managed-gateway tools the caller may use on an agent, and why."""
import os
import sys

import pytest
from fastapi import FastAPI, Header
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import routes.tool_grants as routes  # noqa: E402
from core.auth import AuthUser, current_user  # noqa: E402
from models.team import TeamConfig  # noqa: E402
from models.tool_grant import ToolGrant  # noqa: E402
from services.agent_access import AgentTargetMismatch  # noqa: E402
from services.gateway_tool_catalog import CatalogUnavailable  # noqa: E402
from services.tool_attribute_service import ToolAttributes, ToolAttributesUnavailable  # noqa: E402
from services.turn_pass_service import TurnPassService  # noqa: E402

GATEWAY = "gw-main"
NOW = 1_000
USER = AuthUser(sub="u1", username="kim", groups=["team:dx"])
HR = AuthUser(sub="u2", username="lee", groups=["team:hr"])
ADMIN = AuthUser(sub="a1", username="root", groups=["admin"])
PEOPLE = {"u1": USER, "u2": HR, "a1": ADMIN}

PUBLIC, READ, WRITE, HR_ONLY = "t___public", "t___read", "t___write", "t___hr"


class Teams:
    def __init__(self, teams):
        self.teams = teams

    def list_for_authorization(self):
        return list(self.teams)


class Marks:
    def __init__(self, error=None):
        self.error = error

    def all(self, fresh=False):
        if self.error:
            raise self.error
        return {WRITE: ToolAttributes(write=True, team_only=False), HR_ONLY: ToolAttributes(write=False, team_only=True)}


class Grants:
    def __init__(self, rows=(), error=None):
        self.rows, self.error, self.reads = list(rows), error, 0

    def list_for(self, sub):
        self.reads += 1
        if self.error:
            raise self.error
        return [g for g in self.rows if g.sub == sub]


class Catalog:
    def __init__(self, tools):
        self.tools, self.down = list(tools), False

    def names(self, fresh=False):
        if self.down:
            raise CatalogUnavailable("down")
        return list(self.tools)


class Access:
    """The record resolution the chat does: visibility, then the agent behind the record."""

    def __init__(self, passes, catalog):
        self.passes, self.catalog = passes, catalog
        self.role, self.attached, self.hidden, self.lookups = "bap-harness-dx", [], set(), 0

    def bind(self, config, user):
        if config["registry_record_id"] in self.hidden:
            raise AgentTargetMismatch("not available")
        return dict(config, harness_arn="arn:harness/h-1")

    def principal(self, config):
        self.lookups += 1
        return {"kind": "harness", "id": "h-1", "record_id": config["registry_record_id"]}, self.role, list(self.attached)


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


class Env:
    def __init__(self, mode="log_only", policy_engine=False, marks_error=None, grants=(), platform_roles=("bap-platform",)):
        self.teams = [TeamConfig(name="dx", allowed_tools=[READ, WRITE]), TeamConfig(name="hr", allowed_tools=[HR_ONLY])]
        self.grants = Grants(grants)
        self.passes = TurnPassService(
            repository=object(), mode=mode, teams=Teams(self.teams), knowledge=None,
            platform_gateway_ids=[GATEWAY], revocations=None, clock=lambda: NOW, managed_gateway=GATEWAY,
            shared_actions=[PUBLIC], tool_attributes=Marks(marks_error), tool_grants=self.grants,
            policy_engine=policy_engine, platform_roles=list(platform_roles),
        )
        self.catalog = Catalog([PUBLIC, READ, WRITE, HR_ONLY])
        self.access = Access(self.passes, self.catalog)
        self.clock = Clock()
        routes._access_override = self.access
        routes._service_override = self.grants
        routes._configured_override = True
        routes._clock = self.clock
        routes._agents.clear()
        app = FastAPI()
        app.include_router(routes.router)
        app.dependency_overrides[current_user] = lambda x_sub=Header(): PEOPLE[x_sub]
        self.app = app

    def get(self, sub="u1", record="r1"):
        return TestClient(self.app, raise_server_exceptions=False, headers={"x-sub": sub}).get(
            "/api/tool-grants/access", params={"record_id": record})

    def tools(self, sub="u1", record="r1"):
        body = self.get(sub, record).json()
        return {t["tool"]: t for t in body["tools"]}


@pytest.fixture(autouse=True)
def reset():
    yield
    routes._access_override = routes._service_override = routes._configured_override = None
    routes._clock = __import__("time").monotonic
    routes._agents.clear()


def active(tool, sub="u1"):
    return ToolGrant(sub=sub, tool=tool, status="active", reason="needed for the close", expires_at=NOW + 3600)


def test_access_lists_every_managed_tool_with_a_count():
    body = Env().get().json()
    assert body["available"] is True and body["mode"] == "log_only"
    assert [t["tool"] for t in body["tools"]] == sorted([PUBLIC, READ, WRITE, HR_ONLY])
    assert body["total"] == 4 and body["allowed"] == 2  # public (shared) + read (team dx)
    by = {t["tool"]: t for t in body["tools"]}
    assert (by[PUBLIC]["basis"], by[READ]["basis"], by[READ]["team"]) == ("shared", "team", "dx")
    assert by[WRITE]["allowed"] is False and by[WRITE]["reason"] == "grant_required" and by[WRITE]["write"] is True


def test_listing_matches_the_pass_for_the_same_person_and_agent():
    env = Env(grants=[active(WRITE)])
    tools = env.tools()
    rights = env.passes.rights(USER, [], principal_role=env.access.role)
    assert rights.grants[GATEWAY] == sorted(t for t, v in tools.items() if v["allowed"])
    assert tools[WRITE]["basis"] == "personal" and tools[WRITE]["expires_at"] == NOW + 3600


def test_team_tool_outside_the_agent_role_is_agent_role_and_not_requestable():
    env = Env(policy_engine=True)
    env.access.role = "bap-platform"  # a platform role: team-only tools are beyond it
    hr_view = env.tools("u2")
    assert hr_view[HR_ONLY]["allowed"] is False and hr_view[HR_ONLY]["reason"] == "agent_role"
    assert hr_view[HR_ONLY]["basis"] == "" and hr_view[HR_ONLY]["requestable"] is False
    dx_view = env.tools("u1")  # not their team's tool either way
    assert dx_view[HR_ONLY]["reason"] == "agent_role" and dx_view[HR_ONLY]["requestable"] is False


def test_policy_engine_without_platform_roles_is_unavailable():
    # The role ceiling is unknown, so the view must not claim every tool is beyond it.
    assert Env(policy_engine=True, platform_roles=()).get().json() == {"available": False}
    assert Env(policy_engine=False, platform_roles=()).get().json()["available"] is True


def test_requestable_only_for_denied_tools_a_person_could_ask_for():
    tools = Env().tools()
    assert tools[WRITE]["requestable"] is True and tools[HR_ONLY]["requestable"] is True
    assert tools[PUBLIC]["requestable"] is False and tools[READ]["requestable"] is False


def test_a_conditioned_tool_is_never_requestable():
    env = Env()
    env.passes.conditioned_teams = {READ: ["hr"]}  # dx people are not on its list
    tool = env.tools()[READ]
    assert tool["allowed"] is False and tool["reason"] == "team" and tool["requestable"] is False


def test_an_admin_is_allowed_everything_and_can_request_nothing():
    tools = Env().tools("a1")
    assert all(t["allowed"] and t["basis"] == "admin" and not t["requestable"] for t in tools.values())


def test_pending_request_shows_on_the_tool():
    pending = ToolGrant(sub="u1", tool=WRITE, status="requested", reason="needed for the close",
                        requested_at="2026-12-19T00:00:00Z")
    other = ToolGrant(sub="u2", tool=HR_ONLY, status="requested", reason="needed for the close", requested_at="x")
    tools = Env(grants=[pending, other]).tools()
    assert tools[WRITE]["request"] == {"status": "requested", "request_id": "", "version": 0, "requested_at": "2026-12-19T00:00:00Z"}
    assert tools[HR_ONLY]["request"] is None


def test_unreadable_grant_rows_leave_the_listing_without_requests():
    env = Env()
    env.grants.error = RuntimeError("table down")
    body = env.get().json()
    assert body["available"] is True and all(t["request"] is None for t in body["tools"])
    assert body["allowed"] == 2  # team rights only, never wider


def test_gate_off_or_catalog_down_is_unavailable():
    assert Env(mode="off").get().json() == {"available": False}
    env = Env()
    env.catalog.down = True
    assert env.get().json() == {"available": False}


def test_an_agent_that_does_not_reach_the_managed_gateway_is_unavailable(monkeypatch):
    env = Env()
    monkeypatch.setattr(env.passes, "platform_gateway_ids", [])
    assert env.get().json() == {"available": False}


def test_tool_marks_never_read_is_unavailable():
    assert Env(marks_error=ToolAttributesUnavailable("never read")).get().json() == {"available": False}


def test_record_the_caller_cannot_see_is_404():
    env = Env()
    env.access.hidden = {"secret"}
    assert env.get(record="secret").status_code == 404
    assert env.get(record="r1").status_code == 200


def test_the_agent_is_resolved_once_a_minute_but_decisions_are_not_cached():
    env = Env()
    env.tools()
    env.clock.now = 59
    env.tools()
    assert env.access.lookups == 1
    env.grants.rows.append(active(WRITE))
    assert env.tools()[WRITE]["allowed"] is True  # a new grant shows at once
    env.clock.now = 60
    env.tools()
    assert env.access.lookups == 2
    env.tools(record="r2")
    assert env.access.lookups == 3  # per record


def test_conditioned_team_role_shows_its_separate_cedar_permission():
    env = Env(policy_engine=True)
    env.teams[0].execution_role_arn = "arn:aws:iam::1:role/bap-harness-dx"
    env.passes.conditioned_teams = {HR_ONLY: ["dx"]}
    row = env.tools()[HR_ONLY]
    assert row["allowed"] and row["basis"] == "conditioned" and row["team"] == "dx"
