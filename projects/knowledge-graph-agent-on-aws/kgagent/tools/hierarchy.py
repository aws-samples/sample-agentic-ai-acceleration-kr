"""Hierarchy tools: navigate and get_subtree.

Registered only when the spec declares a ``hierarchy`` — a strict containment
tree such as BusinessUnit -> Team -> Service, Course -> Module -> Lesson, or
Region -> Site -> Rack -> Device. Because the tree is strict, one bounded
query per rollup returns exact per-child counts, which replaces the slow
pattern of walking the tree with many navigate calls.
"""

from __future__ import annotations

from strands import tool

from ..spec import GraphSpec, Hierarchy
from ._common import Ctx, and_join, dumps, error, q

_CHILD_CAP = 100
_SUBTREE_ROW_CAP = 50


def _hop(spec: GraphSpec, hier: Hierarchy, child_idx: int, child_var: str, parent_var: str, edge_var: str,
         child_label: bool = True, parent_label: bool = True) -> str:
    """One parent/child hop as a pattern fragment, honoring the edge direction."""
    level = hier.levels[child_idx]
    parent = hier.levels[child_idx - 1]
    c = f"({child_var}:{q(level.label)})" if child_label else f"({child_var})"
    p = f"({parent_var}:{q(parent.label)})" if parent_label else f"({parent_var})"
    rel = q(level.parent_relationship)
    return f"{c}-[{edge_var}:{rel}]->{p}" if level.points_up else f"{p}-[{edge_var}:{rel}]->{c}"


def _active(spec: GraphSpec, hier: Hierarchy, idx: int, node_var: str, edge_var: str | None) -> str:
    level = hier.levels[idx]
    return and_join(
        spec.node_active(node_var, level.label),
        spec.rel_active(edge_var, level.parent_relationship) if edge_var else "",
    )


def _down_chain(spec: GraphSpec, hier: Hierarchy, start_idx: int, start_var: str, end_idx: int) -> tuple[str, str, str]:
    """Pattern from the node at *start_idx* down to *end_idx*.

    Returns (pattern, predicates, end_var). The whole chain is ONE path pattern
    on one line (Neptune rejects patterns split across lines).
    """
    if end_idx == start_idx:
        return "", "", start_var
    parts, preds = [], []
    prev = start_var
    pattern = ""
    for i in range(start_idx + 1, end_idx + 1):
        var, evar = f"d{i}", f"de{i}"
        level = hier.levels[i]
        rel = q(level.parent_relationship)
        node = f"({var}:{q(level.label)})"
        seg = f"<-[{evar}:{rel}]-{node}" if level.points_up else f"-[{evar}:{rel}]->{node}"
        pattern += seg
        preds.append(_active(spec, hier, i, var, evar))
        prev = var
    parts.append(f"({start_var}){pattern}")
    return parts[0], and_join(*preds), prev


def make_hierarchy_tools(ctx: Ctx):
    spec = ctx.spec
    hier = spec.hierarchy
    assert hier is not None
    idp = ctx.idp
    level_names = " -> ".join(lvl.label for lvl in hier.levels)

    def _locate(tool_name: str, node_id: str):
        resolved = ctx.resolve(tool_name, node_id)
        if isinstance(resolved, str):
            return resolved
        label, props = resolved
        idx = hier.index(label) if label else -1
        if idx < 0:
            return error(f"{node_id} is a {label}, which is not a hierarchy level ({level_names}).")
        return label, props, idx

    def _order(idx: int, var: str) -> str:
        prop = hier.levels[idx].order_property
        return f"{var}.{q(prop)}" if prop else ctx.order_expr(var)

    def _children(nid: str, idx: int, exclude: str | None = None):
        child_idx = idx + 1
        pat = _hop(spec, hier, child_idx, "c", "p", "e")
        preds = and_join(f"p.{idp} = $nid", _active(spec, hier, child_idx, "c", "e"),
                         f"c.{idp} <> $ex" if exclude else "")
        params = {"nid": nid, **({"ex": exclude} if exclude else {})}
        cnt = ctx.run("navigate.count", f"MATCH {pat} WHERE {preds} RETURN count(DISTINCT c) AS cnt", params, row_limit=1)
        rows = ctx.run(
            "navigate.children",
            f"MATCH {pat} WHERE {preds} RETURN DISTINCT c AS props ORDER BY {_order(child_idx, 'c')} LIMIT {_CHILD_CAP}",
            params,
            row_limit=_CHILD_CAP,
        )
        if cnt.error or rows.error:
            return cnt.error or rows.error
        label = hier.levels[child_idx].label
        items = [ctx.summary(label, ctx.edge_props(r.get("props"))) for r in rows.records]
        return items, (cnt.records[0]["cnt"] if cnt.records else len(items))

    def _parent(nid: str, idx: int):
        pat = _hop(spec, hier, idx, "c", "p", "e")
        preds = and_join(f"c.{idp} = $nid", _active(spec, hier, idx - 1, "p", None),
                         spec.rel_active("e", hier.levels[idx].parent_relationship))
        r = ctx.run("navigate.parent", f"MATCH {pat} WHERE {preds} RETURN p AS props LIMIT 1", {"nid": nid}, row_limit=1)
        if r.error:
            return r.error
        if not r.records:
            return None
        return ctx.summary(hier.levels[idx - 1].label, ctx.edge_props(r.records[0].get("props")))

    @tool
    def navigate(node_id: str, direction: str = "children") -> str:
        """Move through the containment hierarchy (levels are listed in the schema).

        Args:
            node_id: `_id` of a node at any hierarchy level.
            direction: "children" (one level down), "parent" (one level up),
                "siblings" (same parent, excluding this node) or "ancestors"
                (the full chain up to the top level, nearest first).

        Returns:
            JSON {current: {_id, label, name}, direction, results: [{_id, label, name,
            ...display properties}], count}. For a whole-branch overview with
            counts, use get_subtree instead of repeated navigate calls.
        """
        if direction not in ("children", "parent", "siblings", "ancestors"):
            return error("direction must be 'children', 'parent', 'siblings' or 'ancestors'")
        located = _locate("navigate", node_id)
        if isinstance(located, str):
            return located
        label, props, idx = located
        current = ctx.summary(label, props, with_display=False)
        out = {"current": current, "direction": direction}

        if direction == "children":
            if idx == len(hier.levels) - 1:
                return dumps({**out, "results": [], "count": 0, "note": f"{label} is the leaf level."})
            res = _children(node_id, idx)
            if isinstance(res, str):
                return error(res)
            items, total = res
            out.update(results=items, count=total)
            if total > len(items):
                out["note"] = f"showing {len(items)} of {total}"
            return dumps(out)

        if idx == 0:
            return dumps({**out, "results": [], "count": 0, "note": f"{label} is the top level."})

        if direction == "parent":
            parent = _parent(node_id, idx)
            if isinstance(parent, str):
                return error(parent)
            return dumps({**out, "results": [parent] if parent else [], "count": 1 if parent else 0})

        if direction == "siblings":
            parent = _parent(node_id, idx)
            if isinstance(parent, str):
                return error(parent)
            if not parent:
                return dumps({**out, "results": [], "count": 0, "note": "No active parent."})
            res = _children(parent["_id"], idx - 1, exclude=node_id)
            if isinstance(res, str):
                return error(res)
            items, total = res
            return dumps({**out, "parent": parent, "results": items, "count": total})

        # ancestors
        chain, cur, cur_idx = [], node_id, idx
        while cur_idx > 0:
            parent = _parent(cur, cur_idx)
            if isinstance(parent, str):
                return error(parent)
            if not parent:
                break
            chain.append(parent)
            cur, cur_idx = parent["_id"], cur_idx - 1
        return dumps({**out, "results": chain, "count": len(chain)})

    @tool
    def get_subtree(node_id: str, row_depth: int = 1) -> str:
        """Overview of everything under a hierarchy node, with exact counts, in ONE call.

        Use for "what's in X?", "give me an overview of X", "how many Y does
        each Z have?". Returns one row per descendant at `row_depth` levels
        below the node, each with counts of every deeper level and of the
        attached content (see the schema), plus exact totals for the whole
        subtree. Retired records are excluded at every level.

        Args:
            node_id: `_id` of a hierarchy node that has children.
            row_depth: 1 = one row per direct child (default); 2 = per grandchild.

        Returns:
            JSON {node, row_label, totals: {Label: count}, rows: [{_id, name, ...,
            counts: {Label: count}}], rows_total, capped}. `totals` count DISTINCT
            records, so content attached to several rows is counted once.
        """
        located = _locate("get_subtree", node_id)
        if isinstance(located, str):
            return located
        label, props, idx = located
        depth = max(int(row_depth or 1), 1)
        row_idx = idx + depth
        if row_idx >= len(hier.levels):
            return error(
                f"{label} has no level {depth} below it (levels: {level_names}). "
                "Use get_neighbors or navigate for leaf nodes."
            )

        # root -> row-level nodes, as one pattern.
        root_pat, root_preds, row_var = _down_chain(spec, hier, idx, "root", row_idx)
        root_pat = root_pat.replace("(root)", f"(root:{q(label)})", 1)  # labelled -> index lookup
        base = f"MATCH {root_pat} WHERE {and_join(f'root.{idp} = $nid', root_preds)}"
        row_label = hier.levels[row_idx].label

        rows_r = ctx.run(
            "get_subtree.rows",
            f"{base} RETURN DISTINCT {row_var} AS props ORDER BY {_order(row_idx, row_var)} LIMIT {_SUBTREE_ROW_CAP + 1}",
            {"nid": node_id},
            row_limit=_SUBTREE_ROW_CAP + 1,
        )
        if rows_r.error:
            return error(rows_r.error)
        rows_total_r = ctx.run("get_subtree.row_count", f"{base} RETURN count(DISTINCT {row_var}) AS cnt", {"nid": node_id}, row_limit=1)
        rows_total = rows_total_r.records[0]["cnt"] if rows_total_r.records else 0

        rows = {}
        for rec in rows_r.records[:_SUBTREE_ROW_CAP]:
            p = ctx.edge_props(rec.get("props"))
            item = ctx.summary(row_label, p)
            item["counts"] = {}
            rows[item["_id"]] = item

        # Measures: each deeper level, then each attachment at or below the row level.
        measures = []
        for k in range(row_idx + 1, len(hier.levels)):
            measures.append((hier.levels[k].label, k, None))
        for att in hier.attachments:
            k = hier.index(att.level)
            if k >= row_idx:
                measures.append((att.label, k, att))

        totals = {row_label: rows_total}
        for name, k, att in measures:
            # Rename the row var so the second pattern can start from it.
            sub_pat, sub_preds, end_var = _down_chain(spec, hier, row_idx, row_var, k)
            if att is None:
                target, att_pat, att_preds = end_var, "", ""
            else:
                rel = q(att.relationship)
                anode = f"(x:{q(att.label)})"
                att_pat = f"({end_var})<-[xe:{rel}]-{anode}" if att.points_up else f"({end_var})-[xe:{rel}]->{anode}"
                att_preds = and_join(spec.node_active("x", att.label), spec.rel_active("xe", att.relationship))
                target = "x"
            patterns = [p for p in (sub_pat, att_pat) if p]
            match2 = f" MATCH {', '.join(patterns)}" if patterns else ""
            cond = and_join(sub_preds, att_preds)
            body = f"{base}{match2}{f' WHERE {cond}' if cond else ''}"
            per_row = ctx.run(
                "get_subtree.measure",
                f"{body} RETURN {row_var}.{idp} AS id, count(DISTINCT {target}) AS cnt",
                {"nid": node_id},
                row_limit=1000,
            )
            total = ctx.run("get_subtree.total", f"{body} RETURN count(DISTINCT {target}) AS cnt", {"nid": node_id}, row_limit=1)
            if per_row.error or total.error:
                return error(per_row.error or total.error)
            for rec in per_row.records:
                if rec.get("id") in rows:
                    rows[rec["id"]]["counts"][name] = rec["cnt"]
            totals[name] = total.records[0]["cnt"] if total.records else 0

        for item in rows.values():
            for name, _k, _att in measures:
                item["counts"].setdefault(name, 0)

        return dumps(
            {
                "node": ctx.summary(label, props, with_display=False),
                "row_label": row_label,
                "totals": totals,
                "rows": list(rows.values()),
                "rows_total": rows_total,
                "capped": rows_total > len(rows),
            }
        )

    return [navigate, get_subtree]
