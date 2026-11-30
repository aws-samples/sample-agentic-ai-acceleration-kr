"""count_nodes — scoped counts and group-bys without hand-written Cypher.

Hand-written aggregates are the most common source of wrong numbers in graph
QA: a forgotten scope filter, a filter on a property the label does not carry
(zero rows, silently), or counting placements instead of distinct nodes. This
tool applies the spec's active filters itself, validates property names
against the schema, and always counts DISTINCT nodes.
"""

from __future__ import annotations

from strands import tool

from ._common import Ctx, and_join, coerce_value, dumps, error, is_ident, q

_TOP_MAX = 100


def make_aggregate_tool(ctx: Ctx):
    spec = ctx.spec
    idp = ctx.idp

    @tool
    def count_nodes(
        label: str,
        group_by: str = "",
        filters: dict | None = None,
        connected_to: str = "",
        relationship: str = "",
        top: int = 20,
    ) -> str:
        """Count nodes of one label, optionally filtered, grouped, or limited to one node's neighbors.

        Examples:
          count_nodes("Service", group_by="tier")
          count_nodes("Incident", filters={"severity": "SEV1"})
          count_nodes("Incident", group_by="severity", connected_to="Service:checkout-api")
          count_nodes("Service", group_by="edge.kind", connected_to="Service:payments-api",
                      relationship="DEPENDS_ON")

        Retired records and inactive relationships are excluded. Counts are of
        DISTINCT nodes. For multi-hop or cross-label aggregates use
        run_readonly_cypher.

        Args:
            label: Node label to count (see the schema).
            group_by: Optional property of `label` to group by, or "edge.<prop>" to
                group by a property of the relationship to `connected_to`.
            filters: Optional {property: value} equality filters on `label`; a list
                value means "any of". Values are converted to the property's type.
            connected_to: Optional `_id`; only count nodes directly connected to it
                (either direction).
            relationship: Optional relationship type for the `connected_to` link.
            top: Maximum groups to return (default 20, max 100), largest first.

        Returns:
            JSON {label, filters, connected_to?, total, groups?: [{key, count}],
            groups_total?}.
        """
        node = spec.node(label)
        if not node:
            return error(f"Unknown label {label!r}.", labels=spec.labels)
        declared = {p.name: p for p in node.properties}

        def _check_prop(name: str, owner_props: dict, owner: str) -> str | None:
            if not is_ident(name):
                return f"Invalid property name {name!r}."
            if owner_props and name not in owner_props:
                return f"{owner} has no property {name!r}. Properties: {sorted(owner_props)}"
            return None

        params: dict = {}
        preds = [spec.node_active("n", label)]
        for i, (key, value) in enumerate((filters or {}).items()):
            problem = _check_prop(key, declared, label)
            if problem:
                return error(problem)
            ptype = declared[key].type if key in declared else None
            value = coerce_value(ptype, value)
            params[f"f{i}"] = value
            op = "IN" if isinstance(value, list) else "="
            preds.append(f"n.{q(key)} {op} $f{i}")

        pattern = f"(n:{q(label)})"
        rel_spec = None
        if connected_to:
            if relationship and not is_ident(relationship):
                return error(f"Invalid relationship {relationship!r}.")
            if relationship and spec.relationships and relationship not in spec.rel_types:
                return error(f"Unknown relationship {relationship!r}. Known: {spec.rel_types}")
            rel = f":{q(relationship)}" if relationship else ""
            pattern = f"(n:{q(label)})-[r{rel}]-{ctx.node_pattern('c', connected_to, 'cid')}"
            params["cid"] = connected_to
            preds.append(spec.rel_active("r", relationship or None))
            rel_spec = spec.rel(relationship) if relationship else None

        key_expr = None
        if group_by:
            if group_by.startswith("edge."):
                if not connected_to:
                    return error("group_by='edge.<prop>' requires connected_to")
                prop = group_by[5:]
                problem = _check_prop(prop, {p.name: p for p in rel_spec.properties} if rel_spec else {}, relationship or "edge")
                if problem:
                    return error(problem)
                key_expr = f"r.{q(prop)}"
            else:
                problem = _check_prop(group_by, declared, label)
                if problem:
                    return error(problem)
                key_expr = f"n.{q(group_by)}"

        cond = and_join(*preds)
        body = f"MATCH {pattern}{f' WHERE {cond}' if cond else ''}"
        total_r = ctx.run("count_nodes.total", f"{body} RETURN count(DISTINCT n) AS total", params, row_limit=1)
        if total_r.error:
            return error(total_r.error)
        out: dict = {
            "label": label,
            "filters": filters or {},
            "total": total_r.records[0]["total"] if total_r.records else 0,
        }
        if connected_to:
            out["connected_to"] = connected_to
            if relationship:
                out["relationship"] = relationship
        if node.active:
            out["scope"] = f"active {label} records only ({node.active.describe()} excluded otherwise)"

        if key_expr:
            limit = min(max(int(top or 20), 1), _TOP_MAX)
            g = ctx.run(
                "count_nodes.groups",
                f"{body} RETURN {key_expr} AS key, count(DISTINCT n) AS count ORDER BY count DESC, key LIMIT {limit + 1}",
                params,
                row_limit=limit + 1,
            )
            if g.error:
                return error(g.error)
            groups = [{"key": rec.get("key"), "count": rec.get("count")} for rec in g.records]
            out["groups"] = groups[:limit]
            if len(groups) > limit:
                out["note"] = f"more than {limit} groups; showing the largest {limit}"
        return dumps(out)

    return count_nodes
