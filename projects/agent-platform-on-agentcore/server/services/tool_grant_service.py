"""Personal, time-limited grants of write / team-only gateway tools.

Stored in the teams table under `pk = "GRANT"`, `sk = "<sub>#<tool>"`, so one
person's grants are one prefix Query and a (person, tool) pair has exactly one
row: a new request overwrites a finished or expired one.

Nothing here widens rights on a failure: `active_tools` lets a read error
propagate so the caller (the turn pass) can fail closed.
"""
import time
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, List, Set

from core.auth import AuthUser
from models.tool_grant import ToolGrant

GRANT_PK = "GRANT"
DAY = 86400
PURGE_AFTER = 30 * DAY
MIN_REASON = 10


class GrantInvalid(ValueError):
    """The request breaks a rule (HTTP 400)."""


class GrantConflict(RuntimeError):
    """The row is not in a state that allows this (HTTP 409)."""


class GrantNotFound(LookupError):
    """There is no such row (HTTP 404)."""


def _key(sub: str, tool: str) -> str:
    return f"{sub}#{tool}"


class ToolGrantService:
    def __init__(self, repository: Any, catalog: Any, *, shared_actions: Iterable[str],
                 conditioned_actions: Iterable[str], max_days: int = 90,
                 clock: Callable[[], float] = time.time):
        self._repo = repository
        self._catalog = catalog
        self._shared = set(shared_actions)
        self._conditioned = set(conditioned_actions)
        self._max_days = max_days
        self._clock = clock

    # ── reads ────────────────────────────────────────────────────────────
    def active_tools(self, sub: str) -> Set[str]:
        now = self._now()
        return {g.tool for g in self.list_for(sub) if g.is_active(now)}

    def list_for(self, sub: str) -> List[ToolGrant]:
        return self._rows(f"{sub}#")

    def list_all(self, status: str = "") -> List[ToolGrant]:
        return [g for g in self._rows("") if not status or g.status == status]

    # ── a person's own actions ───────────────────────────────────────────
    def request(self, user: AuthUser, tool: str, reason: str, days: int,
                thread_id: str = "", record_id: str = "") -> ToolGrant:
        if user.is_admin:
            raise GrantInvalid("관리자는 직접 권한을 부여할 수 있어 요청하지 않습니다")
        reason = self._check(tool, reason, days)
        existing = self._get(user.sub, tool)
        if existing and (existing.status == "requested" or existing.is_active(self._now())):
            raise GrantConflict("이미 요청 중이거나 사용 중인 권한입니다")
        grant = ToolGrant(sub=user.sub, tool=tool, status="requested", reason=reason,
                          requested_by=user.sub, requested_at=self._iso(), requested_days=days,
                          thread_id=thread_id, record_id=record_id)
        self._put(grant)
        return grant

    def cancel(self, user: AuthUser, tool: str) -> None:
        row = self._get(user.sub, tool)
        if row is None:
            raise GrantNotFound("요청을 찾을 수 없습니다")
        if row.status != "requested":
            raise GrantConflict("대기 중인 요청만 취소할 수 있습니다")
        self._repo.delete_item(GRANT_PK, _key(user.sub, tool))

    # ── admin decisions ──────────────────────────────────────────────────
    def approve(self, admin: AuthUser, sub: str, tool: str, days: int, note: str = "") -> ToolGrant:
        row = self._requested(sub, tool)
        if admin.sub == row.requested_by or admin.sub == sub:
            raise GrantInvalid("본인이 요청한 권한은 승인할 수 없습니다")
        self._check_days(days)
        return self._activate(row, admin, days, note)

    def reject(self, admin: AuthUser, sub: str, tool: str, note: str = "") -> ToolGrant:
        return self._close(self._requested(sub, tool), "rejected", admin, note)

    def revoke(self, admin: AuthUser, sub: str, tool: str, note: str = "") -> ToolGrant:
        row = self._get(sub, tool)
        if row is None:
            raise GrantNotFound("권한을 찾을 수 없습니다")
        if row.status != "active":
            raise GrantConflict("사용 중인 권한만 회수할 수 있습니다")
        return self._close(row, "revoked", admin, note)

    def grant(self, admin: AuthUser, sub: str, tool: str, reason: str, days: int) -> ToolGrant:
        if sub == admin.sub:
            raise GrantInvalid("본인에게는 권한을 부여할 수 없습니다")
        reason = self._check(tool, reason, days)
        existing = self._get(sub, tool)
        if existing and existing.is_active(self._now()):
            raise GrantConflict("이미 사용 중인 권한입니다")
        row = ToolGrant(sub=sub, tool=tool, status="requested", reason=reason,
                        requested_by=admin.sub, requested_at=self._iso(), requested_days=days)
        return self._activate(row, admin, days, "")

    def delete_for(self, sub: str) -> None:
        for key in self._repo.list_items(GRANT_PK, f"{sub}#"):
            self._repo.delete_item(GRANT_PK, key)

    # ── internals ────────────────────────────────────────────────────────
    def _now(self) -> int:
        return int(self._clock())

    def _iso(self) -> str:
        return datetime.fromtimestamp(self._now(), timezone.utc).isoformat()

    def _check_days(self, days: int) -> None:
        if not 1 <= days <= self._max_days:
            raise GrantInvalid(f"기간은 1일 이상 {self._max_days}일 이하여야 합니다")

    def _check(self, tool: str, reason: str, days: int) -> str:
        """Shared rules of `request` and `grant`; returns the trimmed reason."""
        if tool in self._shared or tool in self._conditioned or not self._catalog.known(tool):
            raise GrantInvalid("권한을 부여할 수 없는 툴입니다")
        reason = reason.strip()
        if len(reason) < MIN_REASON:
            raise GrantInvalid(f"사유는 {MIN_REASON}자 이상이어야 합니다")
        self._check_days(days)
        return reason

    def _requested(self, sub: str, tool: str) -> ToolGrant:
        row = self._get(sub, tool)
        if row is None:
            raise GrantNotFound("요청을 찾을 수 없습니다")
        if row.status != "requested":
            raise GrantConflict("대기 중인 요청이 아닙니다")
        return row

    def _activate(self, row: ToolGrant, admin: AuthUser, days: int, note: str) -> ToolGrant:
        expires = self._now() + days * DAY
        done = row.model_copy(update={"status": "active", "decided_by": admin.sub, "decided_at": self._iso(),
                                      "decision_note": note, "expires_at": expires,
                                      "purge_at": expires + PURGE_AFTER})
        self._put(done)
        return done

    def _close(self, row: ToolGrant, status: str, admin: AuthUser, note: str) -> ToolGrant:
        done = row.model_copy(update={"status": status, "decided_by": admin.sub, "decided_at": self._iso(),
                                      "decision_note": note, "purge_at": self._now() + PURGE_AFTER})
        self._put(done)
        return done

    def _get(self, sub: str, tool: str) -> "ToolGrant | None":
        item = self._repo.get_item(GRANT_PK, _key(sub, tool))
        return ToolGrant(**item) if item else None

    def _put(self, grant: ToolGrant) -> None:
        self._repo.put_item(GRANT_PK, _key(grant.sub, grant.tool), grant.model_dump())

    def _rows(self, prefix: str) -> List[ToolGrant]:
        return [ToolGrant(**row) for row in self._repo.list_items(GRANT_PK, prefix).values()]
