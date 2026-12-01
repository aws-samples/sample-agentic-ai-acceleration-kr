"""Spec-defined query tools: domain tools written as Cypher in graph.yaml.

A ``query_tools:`` entry becomes a first-class Strands tool — its own name,
description and typed parameters — with no Python to write. This is how a team
captures the questions its users ask most ("who is on call for X", "which
services lack a runbook") as scoped, tested queries instead of hoping the model
writes the right Cypher every time.

Safety: the Cypher is checked read-only when the spec loads AND on every call
(the backend guards again), parameters are bound as Cypher parameters — never
string-interpolated — and results are row-capped and trimmed.
"""

from __future__ import annotations

from strands.tools.tools import PythonAgentTool

from ..spec import QueryTool
from ._common import Ctx, dumps, trim

_RETURN_ROWS = 50
_JSON_TYPES = {"string": "string", "integer": "integer", "number": "number", "boolean": "boolean"}


def _coerce(ptype: str, value):
    try:
        if ptype == "integer":
            return int(value)
        if ptype == "number":
            return float(value)
        if ptype == "boolean" and isinstance(value, str):
            return value.strip().lower() in ("true", "yes", "1", "y")
    except (TypeError, ValueError):
        return value
    return value


def _spec_for(qt: QueryTool) -> dict:
    properties, required = {}, []
    for p in qt.parameters:
        prop = {"type": _JSON_TYPES.get(p.type, "string"), "description": p.description or p.name}
        if not p.required:
            prop["default"] = p.default
        properties[p.name] = prop
        if p.required:
            required.append(p.name)
    description = (
        f"{qt.description}\n\nRuns a fixed, read-only graph query. Returns JSON "
        "{records, row_count, truncated}."
    )
    return {
        "name": qt.name,
        "description": description,
        "inputSchema": {"json": {"type": "object", "properties": properties, "required": required}},
    }


def run_query_tool(ctx: Ctx, qt: QueryTool, args: dict) -> dict:
    """Execute *qt* with *args*; returns the payload dict (also used by `kgagent validate`)."""
    params = {}
    for p in qt.parameters:
        if p.name in args and args[p.name] is not None:
            params[p.name] = _coerce(p.type, args[p.name])
        elif p.required:
            return {"error": f"missing required parameter {p.name!r}"}
        else:
            params[p.name] = p.default
    result = ctx.run(qt.name, qt.cypher, params)
    if result.error:
        return {"error": result.error}
    rows = [{k: trim(v) for k, v in rec.items()} for rec in result.records[:_RETURN_ROWS]]
    payload = {"records": rows, "row_count": result.row_count, "truncated": result.truncated}
    if result.row_count > _RETURN_ROWS:
        payload["note"] = f"showing the first {_RETURN_ROWS} of {result.row_count} rows"
    return payload


def make_query_tools(ctx: Ctx) -> list[PythonAgentTool]:
    tools = []
    for qt in ctx.spec.query_tools:

        def _call(tool_use, _qt=qt, **_kwargs):
            payload = run_query_tool(ctx, _qt, tool_use.get("input") or {})
            return {
                "toolUseId": tool_use["toolUseId"],
                "status": "error" if "error" in payload else "success",
                "content": [{"text": dumps(payload)}],
            }

        _call.__name__ = qt.name
        tools.append(PythonAgentTool(qt.name, _spec_for(qt), _call))
    return tools
