"""Daily cost limits: who is over, read from the same ledger rows Insights shows.

The limit is decided at the start of a turn from two exact-key reads — the
caller's USERS# day item and the turn's team's TEAMS# day item — against the
caller's limit (org default, or their own override) and the team's limit.
A read that fails lets the turn through and says so in the log.
"""
import logging
import os
import sys
from decimal import Decimal

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.budget_service import BudgetExceeded, BudgetService, decide, validate_limit  # noqa: E402
from team_table_stub import Table  # noqa: E402

TODAY = "2026-12-13"


class Ledger:
    """UsageRepository's exact-key read, and nothing else."""

    def __init__(self, fail=False):
        self.items = {}
        self.fail = fail

    def get(self, pk, sk):
        if self.fail:
            raise RuntimeError("usage table down")
        return self.items.get((pk, sk))

    def spend_user(self, sub, micros, day=TODAY):
        self.items[(f"USERS#{day[:7]}", f"D#{day}#U#{sub}")] = {"model_cost_micros": micros, "turns": 1}

    def spend_team(self, team, micros, day=TODAY):
        self.items[(f"TEAMS#{day[:7]}", f"D#{day}#G#{team}")] = {"model_cost_micros": micros, "turns": 1}


def _table(**limits):
    """A teams table whose team rows carry these daily limits (None = no limit)."""
    table = Table()
    for name, limit in limits.items():
        table.put_team({"name": name, "label": f"{name} 팀", "daily_cost_limit_usd": limit})
    return table


def _svc(table=None, ledger=None):
    return BudgetService(
        settings=table if table is not None else Table(),
        usage=ledger if ledger is not None else Ledger(),
        today=lambda: TODAY,
        zone_name="Asia/Seoul",
    )


# ── the decision ───────────────────────────────────────────────────────────
def test_no_limits_never_blocks():
    assert decide(10_000_000, None, 10_000_000, None) is None


def test_under_the_limit_passes():
    assert decide(4_999_999, 5.0, 0, None) is None


def test_exactly_at_the_limit_blocks():
    assert decide(5_000_000, 5.0, 0, None) == "user"


def test_team_over_its_limit_blocks():
    assert decide(0, None, 20_000_001, 20.0) == "team"


def test_both_over_reports_the_user_limit():
    assert decide(6_000_000, 5.0, 30_000_000, 20.0) == "user"


# ── limit values ───────────────────────────────────────────────────────────
@pytest.mark.parametrize("bad", [0, -1, -0.5, "5", None, True])
def test_a_limit_must_be_a_positive_number(bad):
    with pytest.raises(ValueError):
        validate_limit(bad)


def test_default_limit_round_trips_and_clears():
    svc = _svc()
    assert svc.default_user_limit() is None
    svc.set_default_user_limit(5)
    assert svc.default_user_limit() == 5.0
    svc.set_default_user_limit(None)
    assert svc.default_user_limit() is None


def test_someone_without_an_override_follows_the_default():
    svc = _svc()
    svc.set_default_user_limit(5)
    assert svc.user_limit("u1") == {"mode": "default", "usd": None, "effective_usd": 5.0}


def test_a_custom_override_replaces_the_default():
    svc = _svc()
    svc.set_default_user_limit(5)
    svc.set_user_limit("u1", "custom", 12.5)
    assert svc.user_limit("u1") == {"mode": "custom", "usd": 12.5, "effective_usd": 12.5}
    assert svc.user_limit("u2")["effective_usd"] == 5.0


def test_unlimited_override_has_no_effective_limit():
    svc = _svc()
    svc.set_default_user_limit(5)
    svc.set_user_limit("u1", "unlimited")
    assert svc.user_limit("u1") == {"mode": "unlimited", "usd": None, "effective_usd": None}


def test_back_to_default_removes_the_override():
    svc = _svc()
    svc.set_default_user_limit(5)
    svc.set_user_limit("u1", "custom", 12.5)
    svc.set_user_limit("u1", "default")
    assert svc.user_limit("u1") == {"mode": "default", "usd": None, "effective_usd": 5.0}
    assert svc.user_overrides() == {}


def test_custom_needs_an_amount_and_unknown_modes_are_refused():
    svc = _svc()
    with pytest.raises(ValueError):
        svc.set_user_limit("u1", "custom")
    with pytest.raises(ValueError):
        svc.set_user_limit("u1", "custom", 0)
    with pytest.raises(ValueError):
        svc.set_user_limit("u1", "whatever", 3)


def test_overrides_are_listed_by_sub():
    svc = _svc()
    svc.set_user_limit("u1", "custom", 3)
    svc.set_user_limit("u2", "unlimited")
    assert svc.user_overrides() == {"u1": {"mode": "custom", "usd": 3.0}, "u2": {"mode": "unlimited", "usd": None}}


def test_a_stored_decimal_reads_as_a_float():
    table = Table()
    table.put_item("BUDGET", "default", {"user_daily_limit_usd": Decimal("7.5")})
    table.put_item("BUDGET", "U#u1", {"mode": "custom", "usd": Decimal("2")})
    svc = _svc(table=table)
    assert svc.default_user_limit() == 7.5
    assert svc.user_limit("u1")["effective_usd"] == 2.0


def test_a_broken_stored_value_is_no_limit_not_a_crash():
    table = Table()
    table.put_item("BUDGET", "default", {"user_daily_limit_usd": "lots"})
    table.put_item("BUDGET", "U#u1", {"mode": "custom", "usd": "lots"})
    svc = _svc(table=table)
    assert svc.default_user_limit() is None
    assert svc.user_limit("u1") == {"mode": "default", "usd": None, "effective_usd": None}


# ── today's spend ──────────────────────────────────────────────────────────
def test_no_ledger_item_today_is_zero_spend():
    svc = _svc()
    assert svc.user_spent_today("u1") == 0
    assert svc.team_spent_today("alpha") == 0


def test_yesterdays_spend_does_not_count():
    ledger = Ledger()
    ledger.spend_user("u1", 9_000_000, day="2026-12-12")
    assert _svc(ledger=ledger).user_spent_today("u1") == 0


# ── the gate ───────────────────────────────────────────────────────────────
def test_user_under_the_default_passes():
    ledger = Ledger()
    ledger.spend_user("u1", 1_000_000)
    svc = _svc(ledger=ledger)
    svc.set_default_user_limit(5)
    svc.check_user("u1")


def test_user_over_the_default_is_refused_with_a_message():
    ledger = Ledger()
    ledger.spend_user("u1", 5_120_000)
    svc = _svc(ledger=ledger)
    svc.set_default_user_limit(5)
    with pytest.raises(BudgetExceeded) as caught:
        svc.check_user("u1")
    exc = caught.value
    assert (exc.scope, exc.limit_usd, exc.spent_micros, exc.team) == ("user", 5.0, 5_120_000, None)
    assert str(exc) == (
        "오늘 사용 한도($5.00)를 넘었습니다. 지금까지 $5.12 사용했고, 내일 0시(Asia/Seoul)에 다시 쓸 수 있습니다."
    )


def test_first_turn_of_the_day_passes_under_a_limit():
    svc = _svc()
    svc.set_default_user_limit(5)
    svc.check_user("u1")


def test_no_limit_anywhere_reads_nothing_from_the_ledger():
    svc = _svc(ledger=Ledger(fail=True))
    svc.check_user("u1")
    svc.check_team("alpha")


def test_team_over_its_limit_is_refused_naming_the_team():
    ledger = Ledger()
    ledger.spend_team("alpha", 20_500_000)
    svc = _svc(table=_table(alpha=20.0), ledger=ledger)
    with pytest.raises(BudgetExceeded) as caught:
        svc.check_team("alpha")
    exc = caught.value
    assert (exc.scope, exc.limit_usd, exc.spent_micros, exc.team) == ("team", 20.0, 20_500_000, "alpha")
    assert str(exc) == (
        "팀 alpha 팀의 오늘 한도($20.00)를 넘었습니다. 지금까지 $20.50 사용했고, 내일 0시(Asia/Seoul)에 다시 쓸 수 있습니다."
    )


def test_a_turn_with_no_team_skips_the_team_check():
    _svc(table=_table(alpha=1.0), ledger=Ledger(fail=True)).check_team(None)


def test_a_team_without_a_limit_or_without_a_row_passes():
    ledger = Ledger()
    ledger.spend_team("alpha", 99_000_000)
    svc = _svc(table=_table(alpha=None), ledger=ledger)
    svc.check_team("alpha")
    svc.check_team("ghost")


def test_a_ledger_outage_lets_the_turn_through_and_warns(caplog):
    svc = _svc(table=_table(alpha=1.0), ledger=Ledger(fail=True))
    svc.set_default_user_limit(5)
    with caplog.at_level(logging.WARNING):
        svc.check_user("u1")
        svc.check_team("alpha")
    assert sum("Budget check skipped" in r.getMessage() for r in caplog.records) == 2


def test_a_settings_outage_lets_the_turn_through_and_warns(caplog):
    svc = _svc(table=Table(fail=True))
    with caplog.at_level(logging.WARNING):
        svc.check_user("u1")
    assert any("Budget check skipped" in r.getMessage() for r in caplog.records)


def test_unconfigured_service_checks_nothing():
    svc = BudgetService(settings=None, usage=None)
    assert svc.configured is False
    svc.check_user("u1")
    svc.check_team("alpha")


def test_the_team_check_reads_one_row_by_key_not_every_team():
    # Every turn pays for this read; a Query of the whole TEAM partition per turn does not scale.
    table = _table(alpha=20.0)
    table.list_teams = lambda: (_ for _ in ()).throw(AssertionError("the team check must not list every team"))
    ledger = Ledger()
    ledger.spend_team("alpha", 20_000_000)
    with pytest.raises(BudgetExceeded):
        _svc(table=table, ledger=ledger).check_team("alpha")


def test_a_team_row_with_a_broken_limit_is_no_limit():
    ledger = Ledger()
    ledger.spend_team("alpha", 99_000_000)
    _svc(table=_table(alpha="lots"), ledger=ledger).check_team("alpha")


@pytest.mark.parametrize("amount", [float("nan"), float("inf"), Decimal("NaN"), Decimal("Infinity")])
def test_a_limit_that_is_not_a_finite_amount_is_refused(amount):
    # NaN compares false with everything, so `<= 0` alone lets it through; a
    # stored one would then break the comparison on every turn.
    with pytest.raises(ValueError):
        validate_limit(amount)


# ── the ledger's own keys ──────────────────────────────────────────────────
def test_the_gate_reads_what_the_usage_ledger_actually_writes():
    """The fake ledger above spells the keys out by hand. This one lets the real
    UsageService write a turn and the gate read it back, so a change to where
    the ledger keeps a day's cost cannot leave the limit reading an empty row."""
    from services.usage_service import UsageService
    from test_usage_ledger import LedgerRepo, turn

    repo = LedgerRepo()
    out = turn(UsageService(repository=repo), owner_sub="u1", team="eng", date=TODAY,
               started_at=f"{TODAY}T10:00:00Z", ended_at=f"{TODAY}T10:00:05Z")
    table = _table(eng=1.0)
    table.put_item("BUDGET", "default", {"user_daily_limit_usd": Decimal("1")})
    svc = _svc(table=table, ledger=repo)

    assert out["cost_micros"] and svc.user_spent_today("u1") == out["cost_micros"]
    assert svc.team_spent_today("eng") == out["cost_micros"]
    with pytest.raises(BudgetExceeded):
        svc.check_user("u1")
    with pytest.raises(BudgetExceeded):
        svc.check_team("eng")


def test_unmigrated_custom_cap_still_applies_to_old_and_new_daily_spend():
    ledger = Ledger()
    ledger.spend_user("raw", 1_500_000)
    ledger.spend_user("qualified", 600_000)
    svc = _svc(ledger=ledger)
    svc.set_user_limit("raw", "custom", 2)
    with pytest.raises(BudgetExceeded) as caught:
        svc.check_user("qualified", "raw")
    assert "$" not in str(caught.value)
    assert svc.user_spent_today("qualified") == 600_000


def test_legacy_unlimited_does_not_grant_an_exemption_at_another_issuer():
    svc = _svc()
    svc.set_default_user_limit(1)
    svc.set_user_limit("raw", "unlimited")
    svc._usage.spend_user("raw", 2_000_000)
    with pytest.raises(BudgetExceeded):
        svc.check_user("qualified", "raw")
    svc.check_user("different", "other")
