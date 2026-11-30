"""Abstract graph backend interface.

Every backend returns the same :class:`QueryResult` shape so tools and metrics
are backend-agnostic. Node identity is the ``_id`` string property in the
format ``"Label:key"`` (e.g. ``"Service:checkout-api"``) — consistent across the
Neo4j loader and the Neptune bulk load.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class QueryResult:
    """Uniform result envelope returned by every backend.

    Attributes:
        records: Rows as a list of column-name -> value dicts.
        columns: Ordered column names.
        row_count: Number of rows returned.
        truncated: True if the row limit was hit (more rows may exist).
        elapsed_ms: Wall-clock query time in milliseconds.
        error: Non-empty when the query failed (parse error, timeout, etc.).
        query_text: The Cypher text that produced this result (for logging).
    """

    records: list[dict[str, Any]] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    elapsed_ms: float = 0.0
    error: str = ""
    query_text: str = ""


class GraphBackend(ABC):
    """Read-only openCypher execution surface.

    Implementations must enforce that only read queries reach the database.
    The abstract layer stays free of any driver-specific types so callers can
    swap Neo4j for Neptune without code changes.
    """

    @abstractmethod
    def run_cypher(
        self,
        query: str,
        params: dict | None = None,
        *,
        row_limit: int = 200,
        timeout_s: int = 30,
    ) -> QueryResult:
        """Execute a read-only Cypher query and return a :class:`QueryResult`."""

    @abstractmethod
    def health(self) -> bool:
        """Return True if the backend is reachable."""

    @abstractmethod
    def close(self) -> None:
        """Release any underlying connections/drivers."""

    # ── Convenience helpers (shared across backends) ────────────────

    def node_count(self) -> int:
        r = self.run_cypher("MATCH (n) RETURN count(n) AS cnt")
        return r.records[0]["cnt"] if r.records else 0

    def edge_count(self) -> int:
        r = self.run_cypher("MATCH ()-[r]->() RETURN count(r) AS cnt")
        return r.records[0]["cnt"] if r.records else 0
