"""People on the Organization page: invite, role, teams, status — with the locks that keep an admin in."""
import inspect
import os
import sys

import pytest
from fastapi import HTTPException

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import routes.org as org  # noqa: E402
from core.auth import AuthUser, require_admin  # noqa: E402
from services.audit_service import AuditService  # noqa: E402
from services.org_directory_service import InviteFailed, InviteHalfCreated, NotCognitoUser, OrgUser  # noqa: E402
from services.team_service import TeamService  # noqa: E402
import routes.tool_grants as tool_grant_routes  # noqa: E402
from services.gateway_tool_catalog import GatewayToolCatalog  # noqa: E402
from services.tool_grant_service import ToolGrantService  # noqa: E402
from team_table_stub import Table as StubTable, seed  # noqa: E402

ADMIN = AuthUser(sub="s-a", username="alice", email="alice@example.com", groups=["admin"])
ROLES = {"finance": "arn:aws:iam::1:role/f"}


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

    def list_audit(self, m, s, e):
        return list(self.audit)


class Directory:
    def account_write(self):
        from services.governance_lock import exclusive
        return exclusive(self.accounts, "accounts")

    def current_account(self, person):
        if person.provider != "cognito":
            raise NotCognitoUser("Entra 사용자는 Entra ID 에서 바꾸세요.")
        return self.users[person.sub]

    def another_active_admin(self, sub):
        return any(u.sub != sub and u.role == "admin" and u.enabled for u in self.users.values())


    def __init__(self, users):
        from team_table_stub import Table as Accounts
        self.accounts = Accounts()
        self.users = {u.sub: u for u in users}
        self.calls = []

    def list_users(self, refresh=False):
        self.calls.append(("list", refresh))
        return list(self.users.values())

    def get_user(self, sub):
        return self.users.get(sub)

    def team_groups(self):
        return ["finance", "hr"]

    def invite(self, email, teams, role, send_email=True):
        self.calls.append(("invite", email, tuple(teams), role, send_email))
        if email == "dup@example.com":
            raise InviteFailed("이미 등록된 사용자입니다.")
        u = OrgUser(sub=f"new-{email}", username=email, email=email, provider="cognito", role=role, teams=list(teams))
        self.users[u.sub] = u
        return u, (None if send_email else "Temp1234!abcd")

    def _only_cognito(self, u):
        if u.provider != "cognito":
            raise NotCognitoUser("Entra 사용자는 Entra ID 에서 바꾸세요.")

    def set_role(self, u, role):
        self._only_cognito(u)
        self.calls.append(("role", u.sub, role))
        self.users[u.sub] = u.model_copy(update={"role": role})

    def set_teams(self, u, teams, *, on_change=None):
        self._only_cognito(u)
        self.calls.append(("teams", u.sub, tuple(teams)))
        if on_change and set(teams) != set(u.teams):
            on_change(u.teams, sorted(teams))

    def set_enabled(self, u, enabled):
        self._only_cognito(u)
        self.calls.append(("enabled", u.sub, enabled))
        self.users[u.sub] = self.users[u.sub].model_copy(update={"enabled": enabled})

    def reset_password(self, u):
        self._only_cognito(u)
        self.calls.append(("reset", u.sub))

    def delete(self, u):
        self._only_cognito(u)
        self.calls.append(("delete", u.sub))
        del self.users[u.sub]


class Usage:
    configured = True

    def begin_read(self):
        pass

    def user_totals(self, s, e):
        return {"s-b": {"turns": 4}}

    def user_costs(self, s, e):
        return {"s-b": {"model_cost_micros": 900}}


PEOPLE = [
    OrgUser(sub="s-a", username="s-a", email="alice@example.com", provider="cognito", role="admin"),
    OrgUser(sub="s-b", username="s-b", email="bob@example.com", provider="cognito", role="user", teams=["finance"], status="CONFIRMED"),
    OrgUser(sub="s-c", username="s-c", email="carol@example.com", provider="cognito", role="user", enabled=False, status="CONFIRMED"),
    OrgUser(sub="e-1", username="dan@corp", email="dan@corp.example", provider="entra", role="user", teams=["hr"], last_login="2026-10-09T00:00:00+00:00"),
]


def setup_function():
    table = Table()
    org._teams_override = TeamService(seed(table, ROLES))
    org._directory_override = Directory(list(PEOPLE))
    org._audit_override = AuditService(table)
    org._usage_override = Usage()
    org._table = table
    items = StubTable()
    tool_grant_routes._service_override = ToolGrantService(
        items, GatewayToolCatalog(fetch=lambda: ["t___w", "t___x"]), shared_actions=[], conditioned_actions=[])


def teardown_function():
    for name in ("_teams_override", "_directory_override", "_audit_override", "_usage_override"):
        setattr(org, name, None)
    tool_grant_routes._service_override = None


def test_admin_only_on_every_user_route():
    for fn in (org.list_users, org.invite_users, org.get_user, org.update_user, org.reset_user_password, org.delete_user):
        deps = [p.default.dependency for p in inspect.signature(fn).parameters.values() if hasattr(p.default, "dependency")]
        assert require_admin in deps, fn.__name__


def test_list_filters_and_joins_usage():
    out = org.list_users(q="", team="", role="", provider="", status="", refresh=False, user=ADMIN)
    rows = {r["sub"]: r for r in out["users"]}
    assert rows["s-b"]["turns_30d"] == 4 and rows["s-b"]["model_cost_micros_30d"] == 900 and rows["s-a"]["turns_30d"] == 0
    assert [r["sub"] for r in org.list_users(q="bob", team="", role="", provider="", status="", refresh=False, user=ADMIN)["users"]] == ["s-b"]
    assert [r["sub"] for r in org.list_users(q="", team="hr", role="", provider="", status="", refresh=False, user=ADMIN)["users"]] == ["e-1"]
    assert [r["sub"] for r in org.list_users(q="", team="", role="admin", provider="", status="", refresh=False, user=ADMIN)["users"]] == ["s-a"]
    assert [r["sub"] for r in org.list_users(q="", team="", role="", provider="entra", status="", refresh=False, user=ADMIN)["users"]] == ["e-1"]
    assert [r["sub"] for r in org.list_users(q="", team="", role="", provider="", status="disabled", refresh=False, user=ADMIN)["users"]] == ["s-c"]
    org.list_users(q="", team="", role="", provider="", status="", refresh=True, user=ADMIN)
    assert ("list", True) in org._directory_override.calls


def test_invite_many_reports_each_and_returns_temp_password_only_when_suppressed():
    out = org.invite_users(org.InviteRequest(emails=["erin@example.com", "dup@example.com"], teams=["hr"], role="user"), user=ADMIN)
    assert [i["email"] for i in out["invited"]] == ["erin@example.com"] and "temporary_password" not in out["invited"][0]
    assert out["failed"] == [{"email": "dup@example.com", "detail": "이미 등록된 사용자입니다."}]
    out = org.invite_users(org.InviteRequest(emails=["frank@example.com"], send_email=False), user=ADMIN)
    assert out["invited"][0]["temporary_password"] == "Temp1234!abcd"
    audit = org._table.audit
    assert [e["action"] for e in audit] == ["user.invite", "user.invite", "user.invite"]
    assert all("temporary_password" not in (e["after"] or {}) for e in audit)
    assert audit[1]["result"] == "error"


def test_invite_rejects_unknown_team_and_bad_role_before_calling():
    d = org._directory_override
    with pytest.raises(HTTPException) as bad_team:
        org.invite_users(org.InviteRequest(emails=["x@example.com"], teams=["ghost"]), user=ADMIN)
    assert bad_team.value.status_code == 400
    with pytest.raises(HTTPException) as bad_role:
        org.invite_users(org.InviteRequest(emails=["x@example.com"], role="owner"), user=ADMIN)
    assert bad_role.value.status_code == 400
    assert not any(c[0] == "invite" for c in d.calls)


def test_update_role_teams_enabled_and_audits_each():
    d = org._directory_override
    out = org.update_user("s-b", org.UserUpdate(role="admin", teams=["hr"], enabled=False), user=ADMIN)
    assert ("role", "s-b", "admin") in d.calls and ("teams", "s-b", ("hr",)) in d.calls and ("enabled", "s-b", False) in d.calls
    assert out["sub"] == "s-b"
    assert [e["action"] for e in org._table.audit] == ["user.update_role", "user.update_teams", "user.disable"]


def test_self_demotion_is_always_400():
    # Spec §5.1: refused whether or not another admin exists (final review I6).
    d = org._directory_override
    with pytest.raises(HTTPException) as caught:
        org.update_user("s-a", org.UserUpdate(role="user"), user=ADMIN)
    assert caught.value.status_code == 400 and "자기 자신" in caught.value.detail
    d.users["s-b"] = PEOPLE[1].model_copy(update={"role": "admin"})
    with pytest.raises(HTTPException) as caught:
        org.update_user("s-a", org.UserUpdate(role="user"), user=ADMIN)
    assert caught.value.status_code == 400 and "자기 자신" in caught.value.detail
    assert not any(c[0] == "role" for c in d.calls)


def test_self_cannot_be_disabled_or_deleted():
    for op in (lambda: org.update_user("s-a", org.UserUpdate(enabled=False), user=ADMIN),
               lambda: org.delete_user("s-a", user=ADMIN)):
        with pytest.raises(HTTPException) as caught:
            op()
        assert caught.value.status_code == 400


def test_demoting_one_of_two_admins_is_fine():
    org._directory_override.users["s-b"] = PEOPLE[1].model_copy(update={"role": "admin"})
    org.update_user("s-b", org.UserUpdate(role="user"), user=ADMIN)
    assert ("role", "s-b", "user") in org._directory_override.calls


def test_entra_user_write_is_400_without_cognito_call():
    d = org._directory_override
    before = len(d.calls)
    for op in (lambda: org.update_user("e-1", org.UserUpdate(teams=["finance"]), user=ADMIN),
               lambda: org.reset_user_password("e-1", user=ADMIN),
               lambda: org.delete_user("e-1", user=ADMIN)):
        with pytest.raises(HTTPException) as caught:
            op()
        assert caught.value.status_code == 400 and "Entra" in caught.value.detail
    assert len(d.calls) == before


def test_unknown_team_in_update_is_400():
    with pytest.raises(HTTPException) as caught:
        org.update_user("s-b", org.UserUpdate(teams=["ghost"]), user=ADMIN)
    assert caught.value.status_code == 400


def test_reset_and_delete_audit_and_404():
    org.reset_user_password("s-b", user=ADMIN)
    org.delete_user("s-c", user=ADMIN)
    assert [e["action"] for e in org._table.audit] == ["user.reset_password", "user.delete"]
    with pytest.raises(HTTPException) as caught:
        org.get_user("ghost", user=ADMIN)
    assert caught.value.status_code == 404


def _grant(sub, tool="t___w"):
    return tool_grant_routes._service_override.grant(ADMIN, sub, tool, "분기 정산 티켓 생성 필요", 3)


def test_deleting_a_user_removes_their_grants():
    _grant("s-c")
    _grant("s-c", "t___x")
    _grant("s-b")
    org.delete_user("s-c", user=ADMIN)
    assert [k for k in tool_grant_routes._service_override._repo.items] == [("GRANT", "s-b#t___w")]


def test_a_failing_grant_cleanup_surfaces_instead_of_leaving_grants_silently():
    def boom(sub):
        raise RuntimeError("table down")

    tool_grant_routes._service_override.delete_for = boom
    with pytest.raises(RuntimeError):
        org.delete_user("s-c", user=ADMIN)
    # Still there, so the admin can retry; nothing was audited as deleted.
    assert "s-c" in org._directory_override.users
    assert [e["action"] for e in org._table.audit] == []


def test_user_detail_carries_that_persons_grants():
    _grant("s-b")
    _grant("s-c")
    out = org.get_user("s-b", user=ADMIN)
    assert [(g["sub"], g["tool"], g["status"]) for g in out["tool_grants"]] == [("s-b", "t___w", "active")]


def test_user_detail_shows_no_grants_when_the_read_fails():
    def boom(sub):
        raise RuntimeError("table down")

    tool_grant_routes._service_override.list_for = boom
    out = org.get_user("s-b", user=ADMIN)
    assert out["tool_grants"] == [] and out["sub"] == "s-b"


def test_half_created_invite_is_reported_as_failed_and_audited():
    def boom(email, teams, role, send_email=True):
        raise InviteHalfCreated("사용자는 만들어졌지만 finance 그룹에 넣지 못했습니다.")

    org._directory_override.invite = boom
    out = org.invite_users(org.InviteRequest(emails=["gina@example.com"], teams=["finance"]), user=ADMIN)
    assert out["invited"] == [] and "finance" in out["failed"][0]["detail"]
    assert org._table.audit[0]["result"] == "error"


def test_partial_team_update_audits_applied_groups_and_invalidates_app_passes(monkeypatch):
    d = org._directory_override
    notified = []
    monkeypatch.setattr(org, "_apps_people_changed", notified.append)
    def partial(user, teams, *, on_change):
        on_change(["finance"], [])
        raise RuntimeError("failed adding hr")
    monkeypatch.setattr(d, "set_teams", partial)
    with pytest.raises(RuntimeError, match="failed adding hr"):
        org.update_user("s-b", org.UserUpdate(teams=["hr"]), user=ADMIN)
    entry, = org._table.audit
    assert entry["before"] == {"teams": ["finance"]} and entry["after"] == {"teams": []}
    assert notified == ["user.update"]


@pytest.mark.parametrize("first", ["demote", "disable", "delete"])
@pytest.mark.parametrize("second", ["demote", "disable", "delete"])
def test_concurrent_last_admin_mutations_keep_a_survivor(first, second, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    d = org._directory_override
    d.users["s-b"] = d.users["s-b"].model_copy(update={"role": "admin"})
    actor = AuthUser(sub="operator", username="operator", groups=["admin"])
    entered, resume = Event(), Event()
    check = d.another_active_admin

    def pause(sub):
        entered.set()
        assert resume.wait(2)
        return check(sub)

    def call(action, sub):
        if action == "delete":
            return org.delete_user(sub, user=actor)
        body = {"role": "user"} if action == "demote" else {"enabled": False}
        return org.update_user(sub, org.UserUpdate(**body), user=actor)

    monkeypatch.setattr(d, "another_active_admin", pause)
    with ThreadPoolExecutor() as pool:
        change = pool.submit(call, first, "s-a")
        assert entered.wait(2)
        try:
            with pytest.raises(HTTPException) as busy:
                call(second, "s-b")
            assert busy.value.status_code == 409
        finally:
            resume.set()
        change.result()
    with pytest.raises(HTTPException) as last_admin:
        call(second, "s-b")
    assert last_admin.value.status_code == 400
    assert d.users["s-b"].role == "admin" and d.users["s-b"].enabled


def test_unsupported_account_deletion_preserves_grants():
    _grant("e-1")
    with pytest.raises(HTTPException) as refused:
        org.delete_user("e-1", user=ADMIN)
    assert refused.value.status_code == 400
    assert tool_grant_routes.service().active_tools("e-1") == {"t___w"}
