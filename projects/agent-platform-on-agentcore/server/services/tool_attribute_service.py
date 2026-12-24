"""Per-tool marks an admin sets on gateway tools: `write` and `team_only`.

Stored in the teams table under `pk = "TOOL"`, `sk = <tool name>`. A tool with
neither mark has no row, so "no rows" means every tool is read-only and open to
everyone; the marks only ever narrow rights.

A failed read must never widen rights, so it serves the last good value, and
with none raises `ToolAttributesUnavailable` for the caller to fail closed on.
"""
import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Set

from pydantic import BaseModel

logger = logging.getLogger(__name__)

TOOL_PK = "TOOL"


class ToolAttributesUnavailable(RuntimeError):
    """The marks could not be read and no earlier read exists."""


class ToolAttributes(BaseModel):
    write: bool
    team_only: bool
    updated_by: str = ""
    updated_at: str = ""


class ToolAttributeService:
    def __init__(self, repository: Any, clock: Callable[[], float] = time.monotonic, ttl_seconds: float = 60):
        self._repo = repository
        self._clock = clock
        self._ttl = ttl_seconds
        self._cache: Dict[str, ToolAttributes] = {}
        self._loaded = False
        self._loaded_at = 0.0
        self._lock = threading.Lock()

    def all(self, fresh: bool = False) -> Dict[str, ToolAttributes]:
        with self._lock:
            if fresh or not self._loaded or self._clock() - self._loaded_at >= self._ttl:
                try:
                    self._cache = self._read(consistent=fresh)
                    self._loaded, self._loaded_at = True, self._clock()
                except Exception as exc:
                    if not self._loaded:
                        raise ToolAttributesUnavailable(str(exc)) from exc
                    logger.warning("tool attribute refresh failed, serving the last good value: %s", exc)
            return dict(self._cache)

    def _read(self, consistent: bool = False) -> Dict[str, ToolAttributes]:
        # A fresh read builds the forbid policy: it must see the mark just saved.
        if self._repo is None:
            return {}
        rows = self._repo.list_items(TOOL_PK, consistent=consistent)
        return {tool: ToolAttributes(write=bool(r.get("write")), team_only=bool(r.get("team_only")),
                                     updated_by=r.get("updated_by", ""), updated_at=r.get("updated_at", ""))
                for tool, r in rows.items()}

    def write_tools(self) -> Set[str]:
        return {t for t, a in self.all().items() if a.write}

    def team_only_tools(self) -> Set[str]:
        return {t for t, a in self.all().items() if a.team_only}

    def put(self, tool: str, *, write: bool, team_only: bool, by: str) -> None:
        if write or team_only:
            self._repo.put_item(TOOL_PK, tool, {
                "write": write, "team_only": team_only, "updated_by": by,
                "updated_at": datetime.now(timezone.utc).isoformat()})
        else:
            self._repo.delete_item(TOOL_PK, tool)
        with self._lock:
            # Expire the cache but keep the last good value for a failing re-read.
            self._loaded_at = float("-inf")
