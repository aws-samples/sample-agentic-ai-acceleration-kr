"""Read-only Cypher fallback tool.

Closure factory pattern (see references/tool-design.md): the backend and safety
limits are captured at construction time, so the tool the model sees has a clean
zero-dependency signature. This is the escape hatch for aggregate and ad-hoc
queries the structural tools cannot express — the agent is instructed to prefer
structural tools first.

Safety: the query is guarded read-only twice (here and in the backend), rows are
capped, and the query text is logged.
"""

from __future__ import annotations

import json

from strands import tool

from ..backend.base import GraphBackend
from ..backend.guard import WriteQueryError, assert_read_only
from ..core.config import AgentConfig
from .logging_util import log_query

# Progressive disclosure: the backend still executes with the full row_limit (so
# COUNT/aggregate queries are exact), but a large *detail* result is trimmed in
# the model-facing payload. Raw row dumps are the single largest source of tool
# tokens in graph QA, and the model summarises them anyway. We return one page
# (default `_DEFAULT_PAGE_SIZE`) plus paging metadata, so the agent can advance
# with `page_offset` instead of re-querying or losing rows.
_DEFAULT_PAGE_SIZE = 25
_MAX_PAGE_SIZE = 100


def make_cypher_tool(backend: GraphBackend, config: AgentConfig, cache=None):
    """Build the ``run_readonly_cypher`` tool bound to *backend* and *config*.

    *cache* is the per-request :class:`~kgagent.tools._common.QueryCache` (optional).
    """

    @tool
    def run_readonly_cypher(
        query: str,
        row_limit: int = 100,
        timeout_seconds: int = 30,
        page_offset: int = 0,
        page_size: int = _DEFAULT_PAGE_SIZE,
    ) -> str:
        """Execute a read-only openCypher query against the knowledge graph.

        Use this ONLY when the other tools cannot express the request — multi-hop
        or cross-label aggregates, rankings, "X with no Y" coverage gaps,
        multi-condition filters, or unusual joins. For lookups, neighbors, chains,
        paths, hierarchy overviews and single-label counts, prefer the dedicated
        tools: they apply scope filters for you and are cheaper.

        Write the query against the schema in the system prompt. Node identity is
        the identity property described there (default `_id`, format "Label:key").
        Apply the schema's active filters yourself — this tool does not. String
        matching is case-sensitive; use toLower(x) CONTAINS 'term' for keywords.

        Large results are PAGINATED: the query runs once (up to `row_limit` rows,
        itself capped by a hard configured maximum) and the payload returns one
        page. To page, call again with the SAME query and the `next_page_offset`
        you were given. Two flags tell you where you stand:
        `page.has_more` — more rows are in the fetched buffer; paging reaches them.
        `page.server_truncated` — the row cap cut the result set. Paging CANNOT
        reach the rest and raising `row_limit` will not either (`page.row_limit_cap`
        is the hard ceiling); narrow the query or aggregate instead.
        Counts/aggregates computed IN the query (count/sum/GROUP) are exact over
        ALL matching rows regardless of the cap — prefer them for any total.

        Args:
            query: A read-only openCypher query. Write clauses (CREATE, DELETE, SET,
                MERGE, REMOVE, DROP, CALL, LOAD, FOREACH) are rejected.
            row_limit: Max rows the query may scan/return server-side. Default 100,
                capped at the configured limit. Raise it if you need to page beyond
                the default window.
            timeout_seconds: Query timeout in seconds. Default 30.
            page_offset: Row index to start the returned page at (default 0). Use
                `next_page_offset` from a prior call to advance.
            page_size: Rows per page in the payload (default 25, capped at 100).

        Returns:
            JSON: {records, columns, row_count, page: {offset, size, returned,
            has_more, next_page_offset}} on success, or {error} if rejected/failed.
            `row_count` is the total available (up to row_limit); `page.has_more`
            signals another page exists.
        """
        try:
            assert_read_only(query)
        except WriteQueryError as e:
            return json.dumps({"error": str(e)}, ensure_ascii=False)

        capped_limit = min(max(row_limit, 1), config.row_limit)
        capped_timeout = min(max(timeout_seconds, 1), config.cypher_timeout_s)
        offset = max(page_offset, 0)
        size = min(max(page_size, 1), _MAX_PAGE_SIZE)

        key = cache.key(query, None, capped_limit) if cache is not None else ""
        result = cache.get(key) if cache is not None else None
        if result is None:
            result = backend.run_cypher(query, row_limit=capped_limit, timeout_s=capped_timeout)
            log_query("run_readonly_cypher", {"query": query, "row_limit": capped_limit}, result)
            if cache is not None:
                cache.put(key, result)

        if result.error:
            return json.dumps({"error": result.error}, ensure_ascii=False)

        records = result.records
        page = records[offset : offset + size]
        end = offset + len(page)
        # Two DIFFERENT conditions, kept separate on purpose:
        #   pageable  — more rows sit in the buffer we already fetched, so paging
        #               forward genuinely returns them.
        #   truncated — the server-side cap cut the result set; paging cannot
        #               reach the rest and raising row_limit will NOT either,
        #               because capped_limit is min(row_limit, config.row_limit).
        # Conflating them previously produced `has_more: true` with
        # `next_page_offset: null` plus advice to "raise row_limit" that the cap
        # silently refused — the agent then re-ran the same query repeatedly.
        pageable = end < len(records)
        payload = {
            "records": page,
            "columns": result.columns,
            "row_count": result.row_count,
            "page": {
                "offset": offset,
                "size": size,
                "returned": len(page),
                "has_more": pageable,
                "next_page_offset": end if pageable else None,
                "server_truncated": bool(result.truncated),
                "row_limit_cap": capped_limit,
            },
        }
        if pageable:
            payload["note"] = (
                f"Rows {offset}–{end - 1} of {len(records)} fetched. Call again with "
                f"page_offset={end} for the next page. For a total or breakdown, "
                "aggregate in the query (count/sum/GROUP)."
            )
        elif result.truncated:
            payload["note"] = (
                f"Server-side cap of {capped_limit} rows was hit, so this result is "
                "INCOMPLETE and paging cannot reach the rest — the cap is a hard "
                "configured maximum, so raising row_limit will not help. Narrow the "
                "query (add filters) or aggregate in the query "
                "(count/sum/GROUP) to get exact totals over all rows."
            )
        return json.dumps(payload, ensure_ascii=False)

    return run_readonly_cypher
