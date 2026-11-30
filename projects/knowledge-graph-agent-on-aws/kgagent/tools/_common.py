"""Helpers shared by the graph tools.

Design rules every tool follows (see docs/design-principles.md):

- **Spec-driven, not hardcoded.** Labels, name properties, searchable
  properties and active filters all come from the :class:`GraphSpec`.
- **Scope filters live in code, not in the prompt.** Every query a tool issues
  applies the spec's active filters, because a forgotten filter fails silently.
- **Progressive disclosure.** Tools return summaries and counts first, with
  ``_id`` values to drill into, and paginate long lists instead of dumping them.
- **Portable openCypher.** Queries stay inside the subset Amazon Neptune and
  Neo4j both accept: no CALL/APOC, no EXISTS{} subqueries, every MATCH pattern
  on one line, plain MATCH before OPTIONAL MATCH.
"""

from __future__ import annotations

import json
import re
import threading
from collections import OrderedDict
from typing import Any

from ..backend.base import GraphBackend, QueryResult
from ..core.config import AgentConfig
from ..spec import GraphSpec
from .logging_util import log_query

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_MAX_TEXT = 400  # long string properties are trimmed in tool payloads
_INTERNAL_KEYS = {"_element_id", "_labels", "_type"}


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


def error(message: str, **extra: Any) -> str:
    return dumps({"error": message, **extra})


def is_ident(value: str) -> bool:
    return bool(value) and bool(_IDENT.match(value))


def q(name: str) -> str:
    """Backtick-quote an identifier for interpolation into Cypher."""
    if not is_ident(name):
        raise ValueError(f"not a valid identifier: {name!r}")
    return f"`{name}`"


def props_of(value: Any) -> dict:
    """Normalize a returned node/relationship into a plain property dict."""
    if value is None:
        return {}
    if isinstance(value, dict):
        return {k: v for k, v in value.items() if k not in _INTERNAL_KEYS}
    if hasattr(value, "items"):  # neo4j.graph.Node / Relationship
        return dict(value.items())
    return {}


def trim(value: Any) -> Any:
    if isinstance(value, str) and len(value) > _MAX_TEXT:
        return value[:_MAX_TEXT] + "…"
    return value


def and_join(*preds: str) -> str:
    """Join non-empty predicates with AND; '' when there are none."""
    parts = [p for p in preds if p]
    return " AND ".join(parts)


def where(*preds: str) -> str:
    joined = and_join(*preds)
    return f" WHERE {joined}" if joined else ""


class QueryCache:
    """Per-request memo of graph query results.

    Within one user request the agent often re-issues an identical query (it
    re-checks a count, or two tools resolve the same node). Serving repeats from
    memory saves a round trip each. The cache is cleared at the start of every
    request (:class:`QueryCacheHook`), so answers never come from stale data.
    Only successful results are kept. Thread-safe: Strands may run tools
    concurrently.
    """

    def __init__(self, max_entries: int = 512):
        self._data: OrderedDict = OrderedDict()
        self._lock = threading.Lock()
        self._max = max_entries
        self.hits = 0

    @staticmethod
    def key(query: str, params: dict | None, row_limit: int) -> str:
        return json.dumps([query, params or {}, row_limit], sort_keys=True, default=str)

    def get(self, key: str) -> QueryResult | None:
        with self._lock:
            hit = self._data.get(key)
            if hit is not None:
                self._data.move_to_end(key)
                self.hits += 1
            return hit

    def put(self, key: str, result: QueryResult) -> None:
        if result.error:
            return
        with self._lock:
            self._data[key] = result
            self._data.move_to_end(key)
            while len(self._data) > self._max:
                self._data.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


class Ctx:
    """Bundles the backend, spec and config so tools share one query path."""

    def __init__(self, backend: GraphBackend, spec: GraphSpec, config: AgentConfig, cache: QueryCache | None = None):
        self.backend = backend
        self.spec = spec
        self.config = config
        self.cache = cache

    @property
    def idp(self) -> str:
        return q(self.spec.id_property)

    def run(self, tool: str, query: str, params: dict | None = None, *, row_limit: int | None = None) -> QueryResult:
        limit = min(row_limit or self.config.row_limit, max(self.config.row_limit, 1000))
        key = QueryCache.key(query, params, limit) if self.cache is not None else ""
        if self.cache is not None:
            cached = self.cache.get(key)
            if cached is not None:
                log_query(f"{tool} (cached)", {"query": query, **(params or {})}, cached)
                return cached
        result = self.backend.run_cypher(
            query, params or {}, row_limit=limit, timeout_s=self.config.cypher_timeout_s
        )
        log_query(tool, {"query": query, **(params or {})}, result)
        if self.cache is not None:
            self.cache.put(key, result)
        return result

    # ── node resolution ──
    def node_pattern(self, var: str, node_id: str, param: str = "nid") -> str:
        """``(var:Label {_id: $param})`` — labelled when the id prefix names a known label.

        The label lets Neo4j use the per-label uniqueness index instead of
        scanning every node; Neptune indexes properties either way.
        """
        label = self.spec.label_from_id(node_id)
        lbl = f":{q(label)}" if label else ""
        return f"({var}{lbl} {{{self.idp}: ${param}}})"

    def resolve(self, tool: str, node_id: str) -> tuple[str | None, dict] | str:
        """Return ``(label, props)`` for *node_id*, or an error payload string."""
        if not node_id or not isinstance(node_id, str):
            return error("node_id is required")
        r = self.run(
            f"{tool}.resolve",
            f"MATCH {self.node_pattern('n', node_id)} RETURN labels(n) AS labels, n AS props LIMIT 1",
            {"nid": node_id},
            row_limit=1,
        )
        if r.error:
            return error(r.error)
        if not r.records:
            return error(
                f"Node not found: {node_id!r}. Use search_nodes to find the exact "
                f"{self.spec.id_property} (format 'Label:key')."
            )
        rec = r.records[0]
        labels = rec.get("labels") or []
        label = next((lbl for lbl in labels if self.spec.node(lbl)), labels[0] if labels else None)
        return label, props_of(rec.get("props"))

    # ── summaries ──
    def is_active(self, label: str | None, props: dict) -> bool:
        spec = self.spec.node(label) if label else None
        if not spec or not spec.active:
            return True
        f = spec.active
        value = props.get(f.property)
        if f.not_in:
            return value not in f.not_in
        return value == f.equals

    def summary(self, label: str | None, props: dict, *, with_display: bool = True) -> dict:
        out = {
            "_id": props.get(self.spec.id_property),
            "label": label,
            "name": self.spec.display_name(label, props),
        }
        spec = self.spec.node(label) if label else None
        if with_display and spec:
            for p in spec.display_properties:
                if props.get(p) is not None:
                    out[p] = trim(props[p])
        return out

    def edge_props(self, value: Any) -> dict:
        return {k: trim(v) for k, v in props_of(value).items()}

    def order_expr(self, var: str) -> str:
        return self.spec.name_expr(var)


def page_meta(offset: int, returned: int, total: int) -> dict:
    end = offset + returned
    return {
        "offset": offset,
        "returned": returned,
        "total": total,
        "has_more": end < total,
        "next_page_offset": end if end < total else None,
    }


def coerce_value(spec_type: str | None, value: Any) -> Any:
    """Best-effort conversion of a model-supplied filter value to the property type."""
    if isinstance(value, list):
        return [coerce_value(spec_type, v) for v in value]
    if not isinstance(value, str) or spec_type in (None, "string", "date"):
        return value
    text = value.strip()
    try:
        if spec_type == "int":
            return int(text)
        if spec_type == "float":
            return float(text)
    except ValueError:
        return value
    if spec_type == "bool":
        low = text.lower()
        if low in ("true", "yes", "y", "1"):
            return True
        if low in ("false", "no", "n", "0"):
            return False
    return value
