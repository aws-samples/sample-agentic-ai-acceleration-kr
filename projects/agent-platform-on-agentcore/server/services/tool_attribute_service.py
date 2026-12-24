"""Per-tool marks an admin sets on gateway tools: `write` and `team_only`.

Stored in the teams table under `pk = "TOOL"`, `sk = <tool name>`. A tool with
neither mark has no row, so "no rows" means every tool is read-only and open to
everyone; the marks only ever narrow rights.

Authorization and reconciliation require a strongly consistent read.
"""
from datetime import datetime, timezone
from typing import Any, Dict, Set

from services.governance_lock import GovernanceBusy, STATE_PK, exclusive

from pydantic import BaseModel

TOOL_PK = "TOOL"


class ToolAttributesUnavailable(RuntimeError):
    """The current marks could not be read."""


class ToolAttributes(BaseModel):
    write: bool
    team_only: bool
    updated_by: str = ""
    updated_at: str = ""


class ToolAttributeService:
    def __init__(self, repository: Any):
        self._repo = repository

    def all(self, fresh: bool = True) -> Dict[str, ToolAttributes]:
        try:
            return self._read()
        except Exception as exc:
            raise ToolAttributesUnavailable(str(exc)) from exc

    def _read(self) -> Dict[str, ToolAttributes]:
        if self._repo is None:
            return {}
        rows = self._repo.list_items(TOOL_PK, consistent=True)
        return {tool: ToolAttributes(write=bool(r.get("write")), team_only=bool(r.get("team_only")),
                                     updated_by=r.get("updated_by", ""), updated_at=r.get("updated_at", ""))
                for tool, r in rows.items()}

    def write_tools(self) -> Set[str]:
        return {t for t, a in self.all().items() if a.write}

    def team_only_tools(self) -> Set[str]:
        return {t for t, a in self.all().items() if a.team_only}

    def _state(self):
        return self._repo.get_item(STATE_PK, "platform-forbid", consistent=True) or {}

    def apply(self, provisioner, changes, by):
        """Serialize marks and their full policy. A dirty generation survives a crash.

        changes maps tool -> (write, team_only); None for write preserves the
        stored bit (the migration only acquires team-only restrictions).
        """
        with exclusive(self._repo, "platform-forbid"):
            before = self.all()
            generation = self._state().get("generation")
            edits = []
            updated_at = datetime.now(timezone.utc).isoformat()
            for tool, (write, team_only) in changes.items():
                if write is None:
                    prior = before.get(tool)
                    if prior and prior.team_only == team_only:
                        continue
                    write = bool(prior and prior.write)
                fields = {"write": write, "team_only": team_only, "updated_by": by, "updated_at": updated_at}
                edits.append((tool, fields if write or team_only else None))
            # A DynamoDB transaction fits 99 edits plus the durable generation.
            for start in range(0, max(1, len(edits)), 99):
                generation = self._repo.commit_tool_policy(edits[start:start + 99], generation)
            self._sync(provisioner, generation)
            return before

    def _sync(self, provisioner, generation):
        forbidden = sorted(t for t, a in self.all().items() if a.team_only)
        if forbidden and not provisioner.policies_enabled:
            raise ToolAttributesUnavailable("정책 엔진을 사용할 수 없습니다.")
        provisioner.sync_platform_forbid(forbidden)
        expected = {"generation": generation} if generation else None
        if not self._repo.compare_item(STATE_PK, "platform-forbid", expected,
                                       {"generation": generation, "applied": generation}):
            raise GovernanceBusy("도구 정책이 변경되었습니다. 다시 시도하세요.")

    def reconcile(self, provisioner):
        state = self._state()
        if state and state.get("applied") == state["generation"]:
            return
        try:
            with exclusive(self._repo, "platform-forbid"):
                state = self._state()
                if not state or state.get("applied") != state["generation"]:
                    self._sync(provisioner, int(state.get("generation", 0)))
        except GovernanceBusy:
            return
