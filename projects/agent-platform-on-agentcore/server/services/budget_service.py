"""Daily cost limits: a turn is refused when its caller or its team is over.

Two limits, checked at the start of every chat turn (services/streaming_service):

- the caller's: the org-wide default, or that person's own override
  ("custom" amount, or "unlimited"). Everyone has one once a default is set —
  admins and people in no team included.
- the turn's team's: `daily_cost_limit_usd` on the team row, for the team the turn's
  spend is attributed to (services/policy_denial.resolve_turn_team). The same
  team Insights charges, so the figure that blocks is the figure on screen.

`daily_cost_alert_usd` is a different thing and is not read here: it is the
line an admin watches, this is the line nobody crosses.

What this does not do, on purpose:

- It is per turn. Cost reaches the ledger when a turn ends, so a turn already
  running finishes, and turns started together can overshoot by their own cost.
- A turn on a model with no price counts as zero.
- A read that fails lets the turn through, with a warning. A usage-table outage
  should not stop every conversation. That is why the reads below go to the
  repositories' keyed gets and not through UsageService: its readers answer an
  outage with an empty result, which here would read as "nothing spent".

Stored in the teams table under `pk = "BUDGET"`: `sk = "default"` holds the
org-wide default, `sk = "U#<sub>"` one person's override.
"""
import logging
import math
from decimal import Decimal
from typing import Any, Callable, Dict, Optional

from core import clock
from repositories.usage_repository import month_shard

logger = logging.getLogger(__name__)

BUDGET_PK = "BUDGET"
DEFAULT_SK = "default"
USER_SK_PREFIX = "U#"
MODES = ("default", "custom", "unlimited")


def validate_limit(usd: Any) -> float:
    """A limit is a positive amount. Blocking someone outright is what disabling
    the account is for, so zero is refused rather than read as "no turns"."""
    if isinstance(usd, bool) or not isinstance(usd, (int, float, Decimal)):
        raise ValueError("한도는 0보다 큰 금액이어야 합니다.")
    # NaN compares false with everything, so the sign check alone lets it (and
    # infinity) through; stored, it would break the comparison on every turn.
    amount = float(usd)
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError("한도는 0보다 큰 금액이어야 합니다.")
    return amount


def _amount(value: Any) -> Optional[float]:
    """A stored limit as a float, or None for anything that is not one."""
    try:
        return validate_limit(value)
    except ValueError:
        return None


def decide(
    user_spent_micros: int,
    user_limit_usd: Optional[float],
    team_spent_micros: int,
    team_limit_usd: Optional[float],
) -> Optional[str]:
    """Which limit refuses this turn: "user", "team" or None.

    At the limit counts as over. The caller's own limit is reported first when
    both are crossed: it is the one they can do something about tomorrow.
    """
    if user_limit_usd is not None and user_spent_micros >= round(user_limit_usd * 1_000_000):
        return "user"
    if team_limit_usd is not None and team_spent_micros >= round(team_limit_usd * 1_000_000):
        return "team"
    return None


class BudgetExceeded(Exception):
    """The turn would start past a daily limit. `str()` is what the person reads."""

    def __init__(self, scope: str, limit_usd: float, spent_micros: int, zone_name: str,
                 team: Optional[str] = None, team_label: str = "", *, legacy: bool = False):
        self.scope = scope
        self.limit_usd = limit_usd
        self.spent_micros = spent_micros
        self.team = team
        if legacy:
            # Legacy totals might include another issuer's account.
            super().__init__("이전 계정의 오늘 사용 한도에 도달했습니다. 관리자에게 문의하세요.")
            return
        head = (
            f"팀 {team_label or team}의 오늘 한도(${limit_usd:.2f})를 넘었습니다."
            if scope == "team"
            else f"오늘 사용 한도(${limit_usd:.2f})를 넘었습니다."
        )
        super().__init__(
            f"{head} 지금까지 ${spent_micros / 1_000_000:.2f} 사용했고, 내일 0시({zone_name})에 다시 쓸 수 있습니다."
        )


class BudgetService:
    def __init__(
        self,
        settings=None,
        usage=None,
        today: Callable[[], str] = clock.today,
        zone_name: str = clock.ZONE_NAME,
    ):
        self._settings = settings  # TeamRepository: get_team, get_item / put_item / delete_item / list_items
        self._usage = usage        # UsageRepository: get
        self._today = today
        self._zone_name = zone_name

    @property
    def configured(self) -> bool:
        return self._settings is not None and self._usage is not None

    # ── limits ─────────────────────────────────────────────────────────────
    def default_user_limit(self) -> Optional[float]:
        row = self._settings.get_item(BUDGET_PK, DEFAULT_SK) or {}
        return _amount(row.get("user_daily_limit_usd"))

    def set_default_user_limit(self, usd: Optional[float]) -> None:
        if usd is None:
            self._settings.delete_item(BUDGET_PK, DEFAULT_SK)
        else:
            self._settings.put_item(BUDGET_PK, DEFAULT_SK, {"user_daily_limit_usd": validate_limit(usd)})

    @staticmethod
    def _override(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """A stored override as {"mode", "usd"}, or None when it says nothing usable."""
        if not row:
            return None
        if row.get("mode") == "unlimited":
            return {"mode": "unlimited", "usd": None}
        usd = _amount(row.get("usd"))
        return {"mode": "custom", "usd": usd} if row.get("mode") == "custom" and usd is not None else None

    def user_overrides(self) -> Dict[str, Dict[str, Any]]:
        """sub -> {"mode", "usd"} for everyone who has an override."""
        out: Dict[str, Dict[str, Any]] = {}
        for sk, row in self._settings.list_items(BUDGET_PK).items():
            override = self._override(row) if sk.startswith(USER_SK_PREFIX) else None
            if override:
                out[sk[len(USER_SK_PREFIX):]] = override
        return out

    def resolve(self, override: Optional[Dict[str, Any]], default: Optional[float]) -> Dict[str, Any]:
        """One person's limit as the UI shows it, from values already read."""
        if not override:
            return {"mode": "default", "usd": None, "effective_usd": default}
        return {**override, "effective_usd": override["usd"]}

    def user_limit(self, sub: str) -> Dict[str, Any]:
        override = self._override(self._settings.get_item(BUDGET_PK, f"{USER_SK_PREFIX}{sub}"))
        # An override answers the question by itself; the default is only read without one.
        return self.resolve(override, None if override else self.default_user_limit())

    def set_user_limit(self, sub: str, mode: str, usd: Optional[float] = None) -> None:
        if mode not in MODES:
            raise ValueError(f"알 수 없는 한도 방식입니다: {mode}")
        key = f"{USER_SK_PREFIX}{sub}"
        if mode == "default":
            self._settings.delete_item(BUDGET_PK, key)
        elif mode == "unlimited":
            self._settings.put_item(BUDGET_PK, key, {"mode": "unlimited"})
        else:
            self._settings.put_item(BUDGET_PK, key, {"mode": "custom", "usd": validate_limit(usd)})

    # ── today's spend ──────────────────────────────────────────────────────
    def _spent(self, partition: str, marker: str, who: str) -> int:
        day = self._today()
        item = self._usage.get(f"{partition}#{month_shard(day)}", f"D#{day}#{marker}#{who}") or {}
        return int(item.get("model_cost_micros") or 0)

    def user_spent_today(self, sub: str) -> int:
        return self._spent("USERS", "U", sub)

    def team_spent_today(self, team: str) -> int:
        return self._spent("TEAMS", "G", team)

    # ── the gate ───────────────────────────────────────────────────────────
    def check_user(self, sub: str, legacy_sub: str = "") -> None:
        """Keep the existing cap effective while verified legacy rows are being migrated."""
        if not self.configured or not sub:
            return
        try:
            limit = self.user_limit(sub)["effective_usd"]
            spent = self.user_spent_today(sub) if limit is not None else None
            if spent is not None and decide(spent, limit, 0, None):
                raise BudgetExceeded("user", limit, spent, self._zone_name)

            if legacy_sub and legacy_sub != sub:
                previous = self._override(self._settings.get_item(BUDGET_PK, f"{USER_SK_PREFIX}{legacy_sub}"))
                if previous and previous["mode"] == "custom":
                    limit = min(limit, previous["usd"]) if limit is not None else previous["usd"]
                if limit is not None:
                    spent = spent if spent is not None else self.user_spent_today(sub)
                    total = spent + self.user_spent_today(legacy_sub)
                    if decide(total, limit, 0, None):
                        raise BudgetExceeded("user", limit, total, self._zone_name, legacy=True)
        except BudgetExceeded:
            logger.info("Turn refused: user %s reached a daily budget", sub)
            raise
        except Exception:
            logger.warning("Budget check skipped: could not read the limit or today's spend of user %s", sub, exc_info=True)

    def check_team(self, team: Optional[str]) -> None:
        """Raise BudgetExceeded when the turn's team is at or over its limit today."""
        if not self.configured or not team:
            return
        try:
            # The one row, by key. TeamService answers `get` by reading every
            # team, which is a Query per turn for a single number.
            row = self._settings.get_team(team) or {}
            limit = _amount(row.get("daily_cost_limit_usd"))
            if limit is None:
                return
            spent = self.team_spent_today(team)
        except Exception:
            logger.warning("Budget check skipped: could not read the limit or today's spend of team %s", team, exc_info=True)
            return
        if decide(0, None, spent, limit):
            logger.info("Turn refused: team %s is at $%.4f of a $%.2f daily limit", team, spent / 1_000_000, limit)
            raise BudgetExceeded("team", limit, spent, self._zone_name, team=team, team_label=str(row.get("label") or team))
