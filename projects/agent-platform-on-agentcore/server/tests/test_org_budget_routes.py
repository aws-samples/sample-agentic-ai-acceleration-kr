"""The Organization page sets the daily cost limits a turn is checked against:
the org-wide per-person default, and one person's override of it."""
import inspect
import os
import sys

import pytest
from fastapi import HTTPException

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.auth import AuthUser, require_admin  # noqa: E402
from routes import org, tool_grants  # noqa: E402
from services.audit_service import AuditService  # noqa: E402
from services.budget_service import BudgetService  # noqa: E402
from services.org_directory_service import NotCognitoUser, OrgUser  # noqa: E402
from services.gateway_tool_catalog import GatewayToolCatalog  # noqa: E402
from services.team_service import TeamService  # noqa: E402
from services.tool_grant_service import ToolGrantService  # noqa: E402
from team_table_stub import Table, seed  # noqa: E402

ADMIN = AuthUser(sub="s-a", username="alice", email="alice@example.com", groups=["admin"])
TODAY = "2026-12-13"
PEOPLE = [
    OrgUser(sub="s-a", username="s-a", email="alice@example.com", provider="cognito", role="admin"),
    OrgUser(sub="s-b", username="s-b", email="bob@example.com", provider="cognito", role="user", teams=["finance"]),
    OrgUser(sub="e-1", username="dan@corp", email="dan@corp.example", provider="entra", role="user"),
]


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

    def list_users(self, refresh=False):
        return list(self.users.values())

    def get_user(self, sub):
        return self.users.get(sub)

    def team_groups(self):
        return ["finance"]

    def set_role(self, u, role):
        if u.provider != "cognito":
            raise NotCognitoUser("Entra 사용자는 Entra ID 에서 바꾸세요.")

    def delete(self, u):
        del self.users[u.sub]


class Ledger:
    def __init__(self):
        self.items = {(f"USERS#{TODAY[:7]}", f"D#{TODAY}#U#s-b"): {"model_cost_micros": 1_250_000}}
        self.fail = False

    def get(self, pk, sk):
        if self.fail:
            raise RuntimeError("usage table down")
        return self.items.get((pk, sk))


class Usage:
    configured = False


def setup_function():
    table = Table()
    teams = TeamService(seed(table, {"finance": "arn:aws:iam::1:role/bap-harness-finance"}))
    org._teams_override = teams
    org._directory_override = Directory(list(PEOPLE))
    org._audit_override = AuditService(table)
    org._usage_override = Usage()
    org._ledger = Ledger()
    org._budget_override = BudgetService(settings=table, usage=org._ledger, today=lambda: TODAY)
    org._table = table
    tool_grants._service_override = ToolGrantService(
        table, GatewayToolCatalog(fetch=lambda: []), shared_actions=[], conditioned_actions=[])


def teardown_function():
    for name in ("_teams_override", "_directory_override", "_audit_override", "_usage_override", "_budget_override"):
        setattr(org, name, None)
    tool_grants._service_override = None


def _audit(action):
    return [e for e in org._table.audit if e["action"] == action]


def test_budget_routes_are_admin_only():
    for fn in (org.get_budget, org.put_budget):
        deps = [p.default.dependency for p in inspect.signature(fn).parameters.values() if hasattr(p.default, "dependency")]
        assert require_admin in deps, fn.__name__


def test_default_limit_reads_empty_then_round_trips_and_is_audited():
    assert org.get_budget(user=ADMIN) == {"user_daily_limit_usd": None}
    assert org.put_budget(org.BudgetSettings(user_daily_limit_usd=5), user=ADMIN) == {"user_daily_limit_usd": 5.0}
    assert org.get_budget(user=ADMIN) == {"user_daily_limit_usd": 5.0}
    entry = _audit("budget.update_default")[-1]
    assert entry["before"] == {"user_daily_limit_usd": None} and entry["after"] == {"user_daily_limit_usd": 5.0}


def test_default_limit_is_cleared_by_null():
    org.put_budget(org.BudgetSettings(user_daily_limit_usd=5), user=ADMIN)
    assert org.put_budget(org.BudgetSettings(user_daily_limit_usd=None), user=ADMIN) == {"user_daily_limit_usd": None}


@pytest.mark.parametrize("bad", [0, -1])
def test_default_limit_must_be_positive(bad):
    with pytest.raises(HTTPException) as caught:
        org.put_budget(org.BudgetSettings(user_daily_limit_usd=bad), user=ADMIN)
    assert caught.value.status_code == 400
    assert _audit("budget.update_default") == []


def test_user_rows_carry_the_limit_they_are_under():
    org.put_budget(org.BudgetSettings(user_daily_limit_usd=5), user=ADMIN)
    org.update_user("s-b", org.UserUpdate(cost_limit=org.CostLimitUpdate(mode="custom", usd=12.5)), user=ADMIN)
    rows = {r["sub"]: r for r in org.list_users(q="", team="", role="", provider="", status="", refresh=False, user=ADMIN)["users"]}
    assert rows["s-b"]["cost_limit"] == {"mode": "custom", "usd": 12.5, "effective_usd": 12.5}
    assert rows["s-a"]["cost_limit"] == {"mode": "default", "usd": None, "effective_usd": 5.0}
    assert "today_cost_micros" not in rows["s-b"]        # the list does not read every person's day


def test_one_user_carries_todays_spend():
    row = org.get_user("s-b", user=ADMIN)
    assert row["today_cost_micros"] == 1_250_000
    assert row["cost_limit"] == {"mode": "default", "usd": None, "effective_usd": None}
    assert org.get_user("s-a", user=ADMIN)["today_cost_micros"] == 0


def test_todays_spend_is_unknown_not_zero_when_the_ledger_cannot_be_read():
    org._ledger.fail = True
    assert org.get_user("s-b", user=ADMIN)["today_cost_micros"] is None


def test_override_goes_custom_unlimited_and_back_to_default_with_audit():
    org.put_budget(org.BudgetSettings(user_daily_limit_usd=5), user=ADMIN)
    out = org.update_user("s-b", org.UserUpdate(cost_limit=org.CostLimitUpdate(mode="custom", usd=12.5)), user=ADMIN)
    assert out["cost_limit"]["effective_usd"] == 12.5
    out = org.update_user("s-b", org.UserUpdate(cost_limit=org.CostLimitUpdate(mode="unlimited")), user=ADMIN)
    assert out["cost_limit"] == {"mode": "unlimited", "usd": None, "effective_usd": None}
    out = org.update_user("s-b", org.UserUpdate(cost_limit=org.CostLimitUpdate(mode="default")), user=ADMIN)
    assert out["cost_limit"] == {"mode": "default", "usd": None, "effective_usd": 5.0}
    entries = _audit("user.update_limit")
    assert [e["after"] for e in entries] == [
        {"mode": "custom", "usd": 12.5}, {"mode": "unlimited", "usd": None}, {"mode": "default", "usd": None},
    ]
    assert entries[0]["before"] == {"mode": "default", "usd": None} and entries[0]["target"] == "bob@example.com"


@pytest.mark.parametrize("body", [
    {"mode": "custom"}, {"mode": "custom", "usd": 0}, {"mode": "custom", "usd": -2}, {"mode": "sometimes", "usd": 3},
])
def test_a_bad_override_is_400_and_changes_nothing(body):
    with pytest.raises(HTTPException) as caught:
        org.update_user("s-b", org.UserUpdate(cost_limit=org.CostLimitUpdate(**body)), user=ADMIN)
    assert caught.value.status_code == 400
    assert org._budget_override.user_overrides() == {} and _audit("user.update_limit") == []


def test_an_omitted_cost_limit_leaves_the_override_alone():
    org.update_user("s-b", org.UserUpdate(cost_limit=org.CostLimitUpdate(mode="custom", usd=3)), user=ADMIN)
    org.update_user("s-b", org.UserUpdate(role="user"), user=ADMIN)
    assert org._budget_override.user_limit("s-b")["usd"] == 3.0


def test_an_entra_user_can_be_given_a_limit_though_nothing_else_is_writable():
    out = org.update_user("e-1", org.UserUpdate(cost_limit=org.CostLimitUpdate(mode="custom", usd=2)), user=ADMIN)
    assert out["cost_limit"]["effective_usd"] == 2.0


def test_deleting_a_user_removes_their_override():
    org.update_user("s-b", org.UserUpdate(cost_limit=org.CostLimitUpdate(mode="custom", usd=3)), user=ADMIN)
    org.delete_user("s-b", user=ADMIN)
    assert org._budget_override.user_overrides() == {}


def test_a_request_the_idp_refuses_does_not_leave_the_limit_half_applied():
    # Entra roles are not writable here; the limit in the same request must not
    # be stored (and audited) while the request as a whole answers 400.
    with pytest.raises(HTTPException) as caught:
        org.update_user("e-1", org.UserUpdate(role="admin", cost_limit=org.CostLimitUpdate(mode="custom", usd=2)), user=ADMIN)
    assert caught.value.status_code == 400
    assert org._budget_override.user_overrides() == {} and _audit("user.update_limit") == []


def _without_a_ledger():
    org._budget_override = BudgetService(settings=org._table, usage=None)


def test_a_limit_nothing_would_enforce_is_refused_not_stored():
    # No usage ledger: a stored limit would show on screen and never block.
    _without_a_ledger()
    with pytest.raises(HTTPException) as caught:
        org.put_budget(org.BudgetSettings(user_daily_limit_usd=5), user=ADMIN)
    assert caught.value.status_code == 501
    with pytest.raises(HTTPException) as caught:
        org.update_user("s-b", org.UserUpdate(cost_limit=org.CostLimitUpdate(mode="custom", usd=3)), user=ADMIN)
    assert caught.value.status_code == 501
    with pytest.raises(HTTPException) as caught:
        org.update_team("finance", org.TeamConfigUpdate(daily_cost_limit_usd=30), user=ADMIN)
    assert caught.value.status_code == 501
    assert org._table.items == {} and org._teams_override.get("finance").daily_cost_limit_usd is None


def test_clearing_a_limit_still_works_without_a_ledger():
    org.put_budget(org.BudgetSettings(user_daily_limit_usd=5), user=ADMIN)
    _without_a_ledger()
    assert org.put_budget(org.BudgetSettings(user_daily_limit_usd=None), user=ADMIN) == {"user_daily_limit_usd": None}
    org.update_user("s-b", org.UserUpdate(cost_limit=org.CostLimitUpdate(mode="default")), user=ADMIN)
    org.update_team("finance", org.TeamConfigUpdate(label="재무"), user=ADMIN)


def test_a_limit_that_cannot_be_stored_leaves_the_role_alone():
    # The other half of the same rule: the limit is written first, so a store
    # that is down fails the request before the IdP is asked to change anything.
    changed = []
    org._directory_override.set_role = lambda u, role: changed.append(role)
    org._table.put_item = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("table down"))
    with pytest.raises(HTTPException) as caught:
        org.update_user("s-b", org.UserUpdate(role="admin", cost_limit=org.CostLimitUpdate(mode="custom", usd=2)), user=ADMIN)
    assert caught.value.status_code == 503
    assert changed == [] and _audit("user.update_role") == []


def test_a_refused_request_puts_an_earlier_override_back():
    org.update_user("e-1", org.UserUpdate(cost_limit=org.CostLimitUpdate(mode="custom", usd=7)), user=ADMIN)
    with pytest.raises(HTTPException):
        org.update_user("e-1", org.UserUpdate(role="admin", cost_limit=org.CostLimitUpdate(mode="unlimited")), user=ADMIN)
    assert org._budget_override.user_overrides() == {"e-1": {"mode": "custom", "usd": 7.0}}
    assert len(_audit("user.update_limit")) == 1


def test_a_role_change_is_taken_back_when_a_later_idp_write_fails():
    # {"role": "admin", "enabled": false}: the role write lands, disabling fails.
    # The request answers with the failure, so the role must not stay changed.
    directory = org._directory_override
    roles = []

    def set_role(u, role):
        roles.append(role)

    def set_enabled(u, enabled):
        raise RuntimeError("cognito down")

    directory.set_role, directory.set_enabled = set_role, set_enabled
    with pytest.raises(RuntimeError):
        org.update_user("s-b", org.UserUpdate(role="admin", enabled=False,
                                              cost_limit=org.CostLimitUpdate(mode="custom", usd=2)), user=ADMIN)
    assert roles == ["admin", "user"]
    assert org._budget_override.user_overrides() == {}
    trail = [(e["after"] or {}).get("role") for e in _audit("user.update_role")]
    assert sorted(trail) == ["admin", "user"]  # the change and its reversal are both on record
