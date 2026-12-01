"""Structured tool-call logging.

Each tool call emits one structured log line (JSON) capturing the query, row
counts, truncation, and latency. This satisfies the observability requirement
for a shipped agent: operators can trace every graph access, spot row
explosions, and audit that only read queries ran — without a heavyweight
metrics pipeline.

For deep evaluation (tokens per correct answer, edge expansions, etc.) use the
Strands Evals trace evaluators in ``evals/`` instead; this module is the
always-on production breadcrumb.
"""

from __future__ import annotations

import json
import logging

from ..backend.base import QueryResult

logger = logging.getLogger("kgagent.tools")


def log_query(tool_name: str, args: dict, result: QueryResult) -> None:
    """Emit one structured log line for a completed backend query."""
    logger.info(
        json.dumps(
            {
                "event": "graph_query",
                "tool": tool_name,
                "args": {k: _truncate(v) for k, v in args.items()},
                "rows": result.row_count,
                "truncated": result.truncated,
                "elapsed_ms": round(result.elapsed_ms, 1),
                "error": result.error or None,
            },
            ensure_ascii=False,
        )
    )


def _truncate(value: object, limit: int = 300) -> object:
    text = str(value)
    return text if len(text) <= limit else text[:limit] + "…"
