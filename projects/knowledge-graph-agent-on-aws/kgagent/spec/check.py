"""Validate a graph spec against a LIVE graph.

Catches the mistakes that make graph QA silently wrong rather than loudly
broken: a label or relationship the spec names but the graph lacks; a filter
property that no record carries (every filtered query returns zero rows); a
search property that is never populated; a hierarchy relationship that does
not connect its levels; example or query-tool Cypher that the engine rejects.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..backend.base import GraphBackend
from .model import GraphSpec


@dataclass
class Report:
    ok: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _count(backend: GraphBackend, query: str, params: dict | None = None) -> tuple[int | None, str]:
    r = backend.run_cypher(query, params or {}, row_limit=1, timeout_s=120)
    if r.error:
        return None, r.error
    return (r.records[0].get("cnt") if r.records else 0), ""


def check_graph(spec: GraphSpec, backend: GraphBackend) -> Report:
    rep = Report()
    idp = f"`{spec.id_property}`"

    for n in spec.nodes:
        lbl = f"`{n.label}`"
        total, err = _count(backend, f"MATCH (n:{lbl}) RETURN count(n) AS cnt")
        if err:
            rep.errors.append(f"{n.label}: query failed: {err}")
            continue
        if not total:
            rep.errors.append(f"{n.label}: no nodes with this label in the graph")
            continue
        with_id, _ = _count(backend, f"MATCH (n:{lbl}) WHERE n.{idp} IS NOT NULL RETURN count(n) AS cnt")
        if with_id != total:
            rep.errors.append(
                f"{n.label}: {total - (with_id or 0)} of {total} nodes lack the identity property "
                f"{spec.id_property!r} — tools cannot look them up"
            )
        else:
            rep.ok.append(f"{n.label}: {total} nodes")
        for p in {*n.search_properties, n.name_property} - {""}:
            filled, _ = _count(backend, f"MATCH (n:{lbl}) WHERE n.`{p}` IS NOT NULL RETURN count(n) AS cnt")
            if not filled:
                rep.errors.append(f"{n.label}.{p}: never populated, but used as name/search property")
            elif filled < total:
                rep.warnings.append(f"{n.label}.{p}: populated on {filled}/{total} nodes")
        if n.active:
            carried, _ = _count(
                backend, f"MATCH (n:{lbl}) WHERE n.`{n.active.property}` IS NOT NULL RETURN count(n) AS cnt"
            )
            active, err = _count(backend, f"MATCH (n:{lbl}) WHERE {n.active.predicate('n')} RETURN count(n) AS cnt")
            if err:
                rep.errors.append(f"{n.label}.active: filter query failed: {err}")
            elif not carried:
                rep.errors.append(
                    f"{n.label}.active: no node carries {n.active.property!r} — check the property name"
                )
            elif active == 0:
                rep.errors.append(f"{n.label}.active: the filter hides EVERY node ({n.active.describe()})")
            else:
                rep.ok.append(f"{n.label}: {active}/{total} active ({n.active.describe()})")

    for r in spec.relationships:
        cnt, err = _count(
            backend, f"MATCH (:`{r.from_label}`)-[x:`{r.type}`]->(:`{r.to_label}`) RETURN count(x) AS cnt"
        )
        if err:
            rep.errors.append(f"[:{r.type}]: query failed: {err}")
        elif not cnt:
            rev, _ = _count(
                backend, f"MATCH (:`{r.to_label}`)-[x:`{r.type}`]->(:`{r.from_label}`) RETURN count(x) AS cnt"
            )
            hint = " (found in the REVERSE direction — swap from/to)" if rev else ""
            rep.errors.append(f"(:{r.from_label})-[:{r.type}]->(:{r.to_label}): no relationships{hint}")
        else:
            rep.ok.append(f"(:{r.from_label})-[:{r.type}]->(:{r.to_label}): {cnt}")
            if r.active:
                act, err = _count(
                    backend,
                    f"MATCH (:`{r.from_label}`)-[x:`{r.type}`]->(:`{r.to_label}`) WHERE {r.active.predicate('x')} "
                    "RETURN count(x) AS cnt",
                )
                if err:
                    rep.errors.append(f"[:{r.type}].active: filter query failed: {err}")
                elif not act:
                    rep.errors.append(f"[:{r.type}].active: the filter hides EVERY relationship")

    if spec.hierarchy:
        levels = spec.hierarchy.levels
        for i in range(1, len(levels)):
            child, parent = levels[i], levels[i - 1]
            pat = (
                f"(c:`{child.label}`)-[:`{child.parent_relationship}`]->(p:`{parent.label}`)"
                if child.points_up
                else f"(p:`{parent.label}`)-[:`{child.parent_relationship}`]->(c:`{child.label}`)"
            )
            multi, err = _count(
                backend, f"MATCH {pat} WITH c, count(DISTINCT p) AS parents WHERE parents > 1 RETURN count(c) AS cnt"
            )
            if err:
                rep.errors.append(f"hierarchy {child.label}: {err}")
            elif multi:
                rep.warnings.append(
                    f"hierarchy: {multi} {child.label} nodes have more than one {parent.label} parent — "
                    "the tree is not strict, so subtree totals may double count"
                )
        rep.ok.append("hierarchy: " + " -> ".join(lvl.label for lvl in levels))

    for ex in spec.examples:
        r = backend.run_cypher(ex.cypher, row_limit=5, timeout_s=60)
        if r.error:
            rep.errors.append(f"example {ex.question!r}: {r.error}")
        else:
            rep.ok.append(f"example runs ({r.row_count} rows): {ex.question}")

    if spec.query_tools:
        from ..core.config import AgentConfig
        from ..tools._common import Ctx
        from ..tools.query_tools import run_query_tool

        ctx = Ctx(backend, spec, AgentConfig.from_env(spec_path=""))
        for qt in spec.query_tools:
            missing = [p.name for p in qt.parameters if p.required and p.name not in qt.example_args]
            if missing:
                rep.warnings.append(f"query tool {qt.name}: add example_args for {missing} to test it")
                continue
            payload = run_query_tool(ctx, qt, qt.example_args)
            if "error" in payload:
                rep.errors.append(f"query tool {qt.name}: {payload['error']}")
            else:
                rep.ok.append(f"query tool {qt.name}: {payload['row_count']} rows for {qt.example_args}")
    return rep
