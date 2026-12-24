"""Drift, audit and the tool list the team dialog picks from."""
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import routes.org as org  # noqa: E402
from core.auth import AuthUser  # noqa: E402
from models.team import TeamCreate  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from services.audit_service import AuditService  # noqa: E402
from services.team_provisioner import ProvisionError  # noqa: E402
from services.tool_attribute_service import ToolAttributeService  # noqa: E402
from services.team_service import TeamService  # noqa: E402

ADMIN = AuthUser(sub="s-a", username="alice", groups=["admin"])


class Table:
    def __init__(self):
        self.rows, self.audit = {}, []

    def list_teams(self):
        return [dict(r) for r in self.rows.values()]

    def get_team(self, name):
        return dict(self.rows[name]) if name in self.rows else None

    def put_team(self, item):
        self.rows[item["name"]] = dict(item)

    def delete_team(self, name):
        self.rows.pop(name, None)

    def append_audit(self, e):
        self.audit.append(e)

    def list_audit(self, month, s, e):
        return [x for x in self.audit if x["at"][:7] == month]


class Provisioner:
    enabled = True
    policies_enabled = True

    def __init__(self):
        self.probed = []
        self.forbid_synced = []
        self.fail_forbid = False
        self.forbid_live = None  # what the live policy forbids; None = no policy
        self.forbid_read_fails = False

    def sync_platform_forbid(self, actions):
        if self.fail_forbid:
            raise ProvisionError("cedar_policy", "boom")
        self.forbid_synced.append(list(actions))
        self.forbid_live = list(actions) or None

    def platform_forbid_actions(self):
        if self.forbid_read_fails:
            raise ProvisionError("cedar_policy", "read failed")
        return self.forbid_live

    def role_exists(self, team):
        self.probed.append(team.name)
        return team.name != "broken"

    def policies_exist(self, team):
        return {k: True for k in team.policy_ids}


from team_table_stub import Table as AttrRepo


class Directory:
    has_pool = True

    def team_groups(self):
        return ["finance", "hr", "zzz"]


def setup_function():
    table = Table()
    org._teams_override = TeamService(table)
    org._provisioner_override = Provisioner()
    org._directory_override = Directory()
    # Stamp entries at the real now: the route reads "the last 30 days" from the real clock,
    # so a fixed date drops out of that window as time passes.
    org._audit_override = AuditService(table, clock=lambda: datetime.now(timezone.utc).isoformat())
    org._known_tools_override = lambda: ["bap-platform-tools___fetch_url", "bap-web-search___WebSearch"]
    org._table = table
    org._attr_repo = AttrRepo()
    org._tool_attributes_override = ToolAttributeService(org._attr_repo)


def teardown_function():
    for name in ("_teams_override", "_provisioner_override", "_directory_override", "_audit_override", "_known_tools_override",
                 "_tool_attributes_override"):
        setattr(org, name, None)


def test_drift_probes_only_ready_platform_teams():
    svc = org._teams_override
    svc.create(TeamCreate(name="hr"), by="a")
    svc.set_status("hr", "ready")
    svc.create(TeamCreate(name="broken"), by="a")
    svc.set_status("broken", "ready")
    svc.create(TeamCreate(name="pending"), by="a")
    # "finance" and "zzz" are groups in the Directory fixture without a row.
    out = org.drift(user=ADMIN)
    kinds = sorted((i["kind"], i["team"]) for i in out["items"])
    # broken has missing_role and missing_group; finance/zzz are unregistered groups
    assert kinds == [("missing_group", "broken"), ("missing_role", "broken"), ("unregistered_group", "finance"), ("unregistered_group", "zzz")]
    assert sorted(org._provisioner_override.probed) == ["broken", "hr"]
    assert out["checked_at"]


def test_audit_defaults_to_last_30_days_and_filters():
    org._audit_override.record(ADMIN, "team.create", "hr")
    out = org.audit(from_="", to="", actor="", target="", user=ADMIN)
    assert [e["action"] for e in out["entries"]] == ["team.create"]
    assert org.audit(from_="", to="", actor="nobody", target="", user=ADMIN)["entries"] == []
    assert out["from"] < out["to"]


def test_tools_lists_known_and_marks_shared(monkeypatch):
    monkeypatch.setattr(org, "TEAM_SHARED_ACTIONS", ["bap-web-search___WebSearch"])
    out = org.tools(user=ADMIN)
    assert out["tools"] == ["bap-platform-tools___fetch_url", "bap-web-search___WebSearch"]
    assert out["shared"] == ["bap-web-search___WebSearch"]


def test_tools_lists_conditioned_actions(monkeypatch):
    monkeypatch.setattr(org, "TEAM_SHARED_ACTIONS", ["bap-web-search___WebSearch"])
    monkeypatch.setattr(org, "TEAM_CONDITIONED_ACTIONS", [])
    out = org.tools(user=ADMIN)
    assert out["conditioned"] == []


def test_drift_without_a_pool_skips_group_comparison():
    # I7: an Entra-only stack has no `team:` groups; every ready team used to show missing_group.
    class NoPool(Directory):
        has_pool = False

        def team_groups(self):
            raise AssertionError("must not be called without a pool")

    svc = org._teams_override
    svc.create(TeamCreate(name="hr"), by="a")
    svc.set_status("hr", "ready")
    org._directory_override = NoPool()
    kinds = sorted(i["kind"] for i in org.drift(user=ADMIN)["items"])
    assert "missing_group" not in kinds and "unregistered_group" not in kinds


def test_drift_reports_a_stale_provisioning_row():
    svc = org._teams_override
    svc.create(TeamCreate(name="hr"), by="a")
    org._table.rows["hr"]["updated_at"] = "2026-01-01T00:00:00+00:00"
    items = [i for i in org.drift(user=ADMIN)["items"] if i["team"] == "hr"]
    assert [(i["kind"], i["actions"]) for i in items] == [("stale_provisioning", ["retry"])]


def test_catalog_includes_non_inline_targets_and_tools_hidden_by_role(monkeypatch):
    from types import SimpleNamespace

    class Control:
        def list_gateway_targets(self, **kwargs):
            return {"items": [{"name": name, "targetId": name} for name in ("local", "remote")]}

        def get_gateway_target(self, gatewayIdentifier, targetId):
            mcp = {"mcpServer": {}} if targetId == "remote" else {
                "lambda": {"toolSchema": {"inlinePayload": [{"name": "private"}]}}}
            return {"targetConfiguration": {"mcp": mcp}}

    def catalog(url, timeout):
        assert url == "https://gw.gateway.bedrock-agentcore.us-west-2.amazonaws.com/mcp"
        assert timeout > 0
        return [SimpleNamespace(name="remote___read"), SimpleNamespace(name="remote___search")]

    monkeypatch.setattr(org, "_known_tools_override", None)
    monkeypatch.setattr(org, "_harness_control", Control)
    monkeypatch.setattr(org, "MCP_GATEWAY_ARN", "arn:aws:bedrock-agentcore:us-west-2:1:gateway/gw")
    monkeypatch.setattr(org, "TEAM_SHARED_ACTIONS", ["remote___read"])
    monkeypatch.setattr(org, "list_tools", catalog)
    assert org.known_gateway_tools() == ["local___private", "remote___read", "remote___search"]


# ── tool attributes ────────────────────────────────────────────────────────
FETCH = "bap-platform-tools___fetch_url"
SEARCH = "bap-web-search___WebSearch"


def put_tool(tool, write=False, team_only=False):
    return org.put_tool(tool, org.ToolAttributesBody(write=write, team_only=team_only), user=ADMIN)


def test_put_tool_marks_team_only_and_syncs_policy():
    out = put_tool(FETCH, team_only=True)
    assert out["team_only"] == [FETCH] and out["write"] == []
    assert org._provisioner_override.forbid_synced == [[FETCH]]
    assert org.tools(user=ADMIN)["team_only"] == [FETCH]


def test_put_tool_resyncs_the_policy_even_when_nothing_changed():
    put_tool(FETCH, team_only=True)
    org._provisioner_override.forbid_live = []  # someone emptied the policy by hand
    put_tool(FETCH, team_only=True)
    assert org._provisioner_override.forbid_synced == [[FETCH], [FETCH]]


def test_write_only_marks_do_not_add_to_the_policy():
    out = put_tool(FETCH, write=True)
    assert out["write"] == [FETCH] and out["team_only"] == []
    assert org._provisioner_override.forbid_synced == [[]]


def test_failed_policy_write_leaves_a_durable_restriction_for_retry():
    org._provisioner_override.fail_forbid = True
    try:
        put_tool(FETCH, team_only=True)
        raise AssertionError("expected 502")
    except HTTPException as exc:
        assert exc.status_code == 502
    assert org.tools(user=ADMIN)["team_only"] == [FETCH]
    org._provisioner_override.fail_forbid = False
    ToolAttributeService(org._attr_repo).reconcile(org._provisioner_override)
    assert org._provisioner_override.forbid_live == [FETCH]
    assert org._table.audit == []


def test_shared_tool_cannot_be_marked(monkeypatch):
    monkeypatch.setattr(org, "TEAM_SHARED_ACTIONS", [SEARCH])
    for kw in ({"write": True}, {"team_only": True}):
        try:
            put_tool(SEARCH, **kw)
            raise AssertionError("expected 400")
        except HTTPException as exc:
            assert exc.status_code == 400
    assert org._provisioner_override.forbid_synced == []


def test_unknown_tool_is_refused_but_can_be_cleared():
    for kw in ({"write": True}, {"team_only": True}):
        try:
            put_tool("t___gone", **kw)
            raise AssertionError("expected 400")
        except HTTPException as exc:
            assert exc.status_code == 400 and "게이트웨이에 없는 툴" in exc.detail
    org._attr_repo.items[("TOOL", "t___gone")] = {"write": True, "team_only": False}
    org._tool_attributes_override.all(fresh=True)
    out = put_tool("t___gone")
    assert out["stale"] == [] and ("TOOL", "t___gone") not in org._attr_repo.items


def test_hidden_attribute_row_is_kept_in_the_policy():
    org._attr_repo.items[("TOOL", "t___gone")] = {"write": False, "team_only": True}
    assert org.tools(user=ADMIN)["stale"] == ["t___gone"]
    out = put_tool(FETCH, team_only=True)
    assert org._provisioner_override.forbid_synced == [[FETCH, "t___gone"]]
    assert out["stale"] == ["t___gone"] and out["team_only"] == [FETCH]


def test_tools_lists_the_teams_that_use_each_tool():
    svc = org._teams_override
    svc.create(TeamCreate(name="hr", allowed_tools=[FETCH]), by="a")
    svc.create(TeamCreate(name="fin", allowed_tools=[FETCH, SEARCH]), by="a")
    assert org.tools(user=ADMIN)["teams_using"] == {FETCH: ["fin", "hr"], SEARCH: ["fin"]}


def test_put_writes_an_audit_entry():
    put_tool(FETCH, write=True, team_only=True)
    [entry] = org._table.audit
    assert entry["action"] == "tool.attributes" and entry["target"] == FETCH
    assert entry["before"] in (None, {"write": False, "team_only": False})
    assert entry["after"] == {"write": True, "team_only": True}


def test_non_admin_gets_403():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import core.auth as auth

    app = FastAPI()
    app.include_router(org.router)
    app.dependency_overrides[auth.current_user] = lambda: AuthUser(sub="u", username="bob", groups=["user"])
    r = TestClient(app).put(f"/api/org/tools/{FETCH}", json={"write": False, "team_only": True})
    assert r.status_code == 403
    assert org._provisioner_override.forbid_synced == []


def test_drift_reports_a_forbid_policy_that_differs():
    org._attr_repo.items[("TOOL", FETCH)] = {"write": False, "team_only": True}
    org._provisioner_override.forbid_live = None
    items = [i for i in org.drift(user=ADMIN)["items"] if i["kind"] == "platform_forbid"]
    assert len(items) == 1 and items[0]["actions"] == ["reapply"]
    org._provisioner_override.forbid_live = [FETCH]
    assert not [i for i in org.drift(user=ADMIN)["items"] if i["kind"] == "platform_forbid"]


def test_drift_reads_the_marks_fresh_not_from_the_cache():
    org._provisioner_override.forbid_live = [FETCH]
    org._tool_attributes_override.all()  # this task cached "nothing is team-only"
    org._attr_repo.items[("TOOL", FETCH)] = {"write": False, "team_only": True}  # another task saved the mark
    assert not [i for i in org.drift(user=ADMIN)["items"] if i["kind"] == "platform_forbid"]


def test_drift_counts_hidden_rows_when_comparing_the_policy():
    org._attr_repo.items[("TOOL", "t___gone")] = {"write": False, "team_only": True}
    org._provisioner_override.forbid_live = None
    assert [i for i in org.drift(user=ADMIN)["items"] if i["kind"] == "platform_forbid"]


def test_drift_has_no_forbid_item_without_a_policy_engine():
    org._attr_repo.items[("TOOL", FETCH)] = {"write": False, "team_only": True}
    org._provisioner_override.policies_enabled = False
    assert not [i for i in org.drift(user=ADMIN)["items"] if i["kind"] == "platform_forbid"]


def test_drift_survives_a_failed_policy_read():
    org._attr_repo.items[("TOOL", FETCH)] = {"write": False, "team_only": True}
    org._provisioner_override.forbid_read_fails = True
    out = org.drift(user=ADMIN)
    assert not [i for i in out["items"] if i["kind"] == "platform_forbid"] and out["checked_at"]


def test_team_only_is_refused_without_a_policy_engine():
    org._provisioner_override.policies_enabled = False
    try:
        put_tool(FETCH, team_only=True)
        raise AssertionError("expected 400")
    except HTTPException as exc:
        assert exc.status_code == 400 and exc.detail == "정책 엔진이 없어 팀 전용을 적용할 수 없습니다."
    assert org._attr_repo.list_items("TOOL") == {} and org._table.audit == []
    assert org._provisioner_override.forbid_synced == []


def test_write_only_still_works_without_a_policy_engine():
    org._provisioner_override.policies_enabled = False
    assert put_tool(FETCH, write=True)["write"] == [FETCH]


def test_team_only_can_be_cleared_without_a_policy_engine():
    org._attr_repo.items[("TOOL", FETCH)] = {"write": False, "team_only": True}
    org._provisioner_override.policies_enabled = False
    assert put_tool(FETCH)["team_only"] == []
    assert ("TOOL", FETCH) not in org._attr_repo.items


def test_global_writes_serialize_and_keep_both_restrictions_on_retry(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    import pytest
    from services.governance_lock import GovernanceBusy

    first, resume = Event(), Event()
    provisioner = org._provisioner_override
    sync = provisioner.sync_platform_forbid

    def pause(actions):
        first.set()
        assert resume.wait(2)
        sync(actions)

    monkeypatch.setattr(provisioner, "sync_platform_forbid", pause)
    a, b = (ToolAttributeService(org._attr_repo) for _ in range(2))
    with ThreadPoolExecutor() as pool:
        write = pool.submit(a.apply, provisioner, {"a": (False, True)}, "admin")
        assert first.wait(2)
        try:
            with pytest.raises(GovernanceBusy):
                b.apply(provisioner, {"b": (False, True)}, "admin")
        finally:
            resume.set()
        write.result()
    b.apply(provisioner, {"b": (False, True)}, "admin")
    assert provisioner.forbid_live == ["a", "b"]
    assert org._attr_repo.get_item("GOVERNANCE", "platform-forbid") == {"generation": 2, "applied": 2}


def test_reapply_never_changes_a_hidden_tools_stored_marks():
    org._attr_repo.put_item("TOOL", "remote___hidden", {"write": True, "team_only": True})
    org._known_tools_override = lambda: []
    org.reconcile_tools(user=ADMIN)
    assert org._provisioner_override.forbid_live == ["remote___hidden"]
    assert org._attr_repo.get_item("TOOL", "remote___hidden") == {"write": True, "team_only": True}
