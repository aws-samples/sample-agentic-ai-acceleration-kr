"""Exploration tools: get_node, get_neighbors, traverse, find_paths.

Multi-hop tools (traverse, find_paths) expand ONE HOP PER QUERY and keep the
visited set in Python rather than issuing a variable-length pattern
(``-[*1..k]-``). That keeps scope filters exact at every hop (a retired node
in the middle of a path stops the walk, which ``ALL(x IN nodes(p) …)`` would
also do but is not uniformly supported), makes cycles harmless, reports
exactly which hop found each node, and bounds the work per hop — a hub node
cannot blow up one giant path query.
"""

from __future__ import annotations

from strands import tool

from ._common import Ctx, dumps, error, is_ident, page_meta, q, trim, where

_NEIGHBOR_PAGE = 20
_MAX_PAGE = 100
_TRAVERSE_SHOW_PER_HOP = 40
_FRONTIER_CAP = 300
_MAX_PATHS = 3


def make_explore_tools(ctx: Ctx):
    spec = ctx.spec
    idp = ctx.idp

    def _check_rel(relationship: str) -> str | None:
        if relationship and not is_ident(relationship):
            return f"Invalid relationship {relationship!r}."
        if relationship and spec.relationships and relationship not in spec.rel_types:
            return f"Unknown relationship {relationship!r}. Known: {spec.rel_types}"
        return None

    def _check_label(label: str) -> str | None:
        if label and not is_ident(label):
            return f"Invalid label {label!r}."
        if label and not spec.node(label):
            return f"Unknown label {label!r}. Known: {spec.labels}"
        return None

    # ── get_node ─────────────────────────────────────────────────────

    @tool
    def get_node(node_id: str) -> str:
        """Get one node's properties plus a summary of how it is connected.

        Use after search_nodes to read a node's details. The relationship summary
        counts neighbors per (relationship, direction, neighbor label) so you can
        decide what to fetch next with get_neighbors — it does not list them.
        Retired neighbors are excluded from the counts.

        Args:
            node_id: The node's `_id` (format "Label:key", e.g. "Service:checkout-api").

        Returns:
            JSON {node: {_id, label, name, active, properties}, relationships:
            [{relationship, direction: "out"|"in", neighbor_label, count}]}.
        """
        resolved = ctx.resolve("get_node", node_id)
        if isinstance(resolved, str):
            return resolved
        label, props = resolved

        rels = []
        for direction, pattern in (("out", "-[r]->"), ("in", "<-[r]-")):
            r = ctx.run(
                "get_node.relationships",
                f"MATCH {ctx.node_pattern('n', node_id)}{pattern}(m)"
                f"{where(spec.any_node_active('m'), spec.rel_active('r', None))} "
                "RETURN type(r) AS rel, labels(m)[0] AS label, count(*) AS cnt",
                {"nid": node_id},
                row_limit=200,
            )
            if r.error:
                return error(r.error)
            rels += [
                {"relationship": x["rel"], "direction": direction, "neighbor_label": x["label"], "count": x["cnt"]}
                for x in r.records
            ]
        rels.sort(key=lambda x: (x["direction"], x["relationship"], x["neighbor_label"] or ""))

        node = ctx.summary(label, props, with_display=False)
        node["active"] = ctx.is_active(label, props)
        node["properties"] = {k: trim(v) for k, v in sorted(props.items()) if k != spec.id_property}
        out = {"node": node, "relationships": rels}
        if not node["active"]:
            out["note"] = "This record is RETIRED (inactive); other tools exclude it from results."
        return dumps(out)

    # ── get_neighbors ────────────────────────────────────────────────

    @tool
    def get_neighbors(
        node_id: str,
        relationship: str = "",
        direction: str = "both",
        neighbor_label: str = "",
        page_offset: int = 0,
        page_size: int = _NEIGHBOR_PAGE,
    ) -> str:
        """List a node's direct neighbors (one hop), with edge properties.

        Narrow with `relationship`, `direction` and `neighbor_label` — use the
        counts from get_node to pick them. Results are ordered by name and
        paginated; `page.total` is the exact number of matching neighbors.
        Retired neighbors and inactive relationships are excluded.

        Args:
            node_id: The node's `_id`.
            relationship: Optional relationship type, e.g. "OWNED_BY".
            direction: "out" (node -> neighbor), "in" (neighbor -> node) or "both".
            neighbor_label: Optional label the neighbors must have.
            page_offset: Index to start from (use `page.next_page_offset`).
            page_size: Neighbors per page (default 20, max 100).

        Returns:
            JSON {node: {_id, label, name}, neighbors: [{_id, label, name, relationship,
            direction, edge?: {...}, ...display properties}], counts: {out, in}, page}.
        """
        if direction not in ("out", "in", "both"):
            return error("direction must be 'out', 'in' or 'both'")
        problem = _check_rel(relationship) or _check_label(neighbor_label)
        if problem:
            return error(problem)
        resolved = ctx.resolve("get_neighbors", node_id)
        if isinstance(resolved, str):
            return resolved
        label, props = resolved

        rel = f":{q(relationship)}" if relationship else ""
        mlbl = f":{q(neighbor_label)}" if neighbor_label else ""
        m_active = spec.node_active("m", neighbor_label) if neighbor_label else spec.any_node_active("m")
        r_active = spec.rel_active("r", relationship or None)
        cond = where(m_active, r_active)
        patterns = {"out": f"-[r{rel}]->", "in": f"<-[r{rel}]-"}
        dirs = ["out", "in"] if direction == "both" else [direction]

        counts = {}
        for d in dirs:
            r = ctx.run(
                "get_neighbors.count",
                f"MATCH {ctx.node_pattern('n', node_id)}{patterns[d]}(m{mlbl}){cond} RETURN count(*) AS cnt",
                {"nid": node_id},
                row_limit=1,
            )
            if r.error:
                return error(r.error)
            counts[d] = r.records[0]["cnt"] if r.records else 0

        offset = max(int(page_offset or 0), 0)
        size = min(max(int(page_size or _NEIGHBOR_PAGE), 1), _MAX_PAGE)
        # Concatenate the directions (out first, then in) and page over the whole list.
        rows, skip, remaining = [], offset, size
        for d in dirs:
            if remaining <= 0:
                break
            if skip >= counts[d]:
                skip -= counts[d]
                continue
            r = ctx.run(
                "get_neighbors.list",
                f"MATCH {ctx.node_pattern('n', node_id)}{patterns[d]}(m{mlbl}){cond} "
                f"RETURN type(r) AS rel, labels(m) AS labels, m AS props, r AS edge "
                f"ORDER BY {ctx.order_expr('m')} SKIP {skip} LIMIT {remaining}",
                {"nid": node_id},
                row_limit=remaining,
            )
            if r.error:
                return error(r.error)
            for rec in r.records:
                labels = rec.get("labels") or []
                mlabel = next((x for x in labels if spec.node(x)), labels[0] if labels else None)
                item = ctx.summary(mlabel, ctx.edge_props(rec.get("props")))
                item["relationship"] = rec.get("rel")
                item["direction"] = d
                edge = ctx.edge_props(rec.get("edge"))
                if edge:
                    item["edge"] = edge
                rows.append(item)
            skip, remaining = 0, size - len(rows)

        total = sum(counts.values())
        return dumps(
            {
                "node": ctx.summary(label, props, with_display=False),
                "neighbors": rows,
                "counts": counts,
                "page": page_meta(offset, len(rows), total),
            }
        )

    # ── traverse ─────────────────────────────────────────────────────

    def _endpoint_labels(relationship: str, direction: str) -> tuple[list[str], list[str]]:
        """(source labels, target labels) for one hop along *relationship*."""
        rels = spec.rels_of_type(relationship)
        src = [r.from_label if direction == "out" else r.to_label for r in rels]
        dst = [r.to_label if direction == "out" else r.from_label for r in rels]
        return list(dict.fromkeys(src)), list(dict.fromkeys(dst))

    @tool
    def traverse(node_id: str, relationship: str, direction: str = "out", max_depth: int = 3) -> str:
        """Follow ONE relationship type for several hops (chains and blast radius).

        Use for dependency chains, prerequisite chains, reporting lines and
        "what is affected if X fails" — anything that repeats the same
        relationship. Results are grouped by hop: hop 1 = direct neighbors,
        hop 2 = their neighbors, and so on; every node appears once, at the
        shortest hop it is reached by, with `via` naming the node it was reached
        from. The walk stops at retired nodes and inactive relationships.

        Args:
            node_id: Start node `_id`.
            relationship: Relationship type to follow, e.g. "DEPENDS_ON".
            direction: "out" follows the arrow (a)-[r]->(b) from a to b;
                "in" walks it backwards (who points at this node).
            max_depth: Maximum hops, 1-6 (default 3).

        Returns:
            JSON {start, relationship, direction, by_hop: [{hop, count, nodes:
            [{_id, label, name, via, edge?, ...}]}], total_reached, truncated}.
        """
        if direction not in ("out", "in"):
            return error("direction must be 'out' or 'in'")
        if not relationship:
            return error("relationship is required (see the schema for types)")
        problem = _check_rel(relationship)
        if problem:
            return error(problem)
        depth = min(max(int(max_depth or 1), 1), 6)
        resolved = ctx.resolve("traverse", node_id)
        if isinstance(resolved, str):
            return resolved
        label, props = resolved

        src_labels, dst_labels = _endpoint_labels(relationship, direction)
        arrow = f"-[r:{q(relationship)}]->" if direction == "out" else f"<-[r:{q(relationship)}]-"
        b_label = f":{q(dst_labels[0])}" if len(dst_labels) == 1 else ""
        b_active = spec.node_active("b", dst_labels[0]) if len(dst_labels) == 1 else spec.any_node_active("b")
        r_active = spec.rel_active("r", relationship)

        visited = {node_id}
        frontier = [node_id]
        by_hop, truncated = [], False
        for hop in range(1, depth + 1):
            if not frontier:
                break
            if len(frontier) > _FRONTIER_CAP:
                frontier, truncated = frontier[:_FRONTIER_CAP], True
            a_label = f":{q(src_labels[0])}" if len(src_labels) == 1 else ""
            r = ctx.run(
                "traverse.hop",
                f"MATCH (a{a_label}){arrow}(b{b_label})"
                f"{where(f'a.{idp} IN $ids', b_active, r_active)} "
                f"RETURN a.{idp} AS via, b AS props, labels(b) AS labels, r AS edge",
                {"ids": frontier},
                row_limit=1000,
            )
            if r.error:
                return error(r.error)
            truncated = truncated or r.truncated
            nodes, next_frontier = [], []
            for rec in r.records:
                bprops = ctx.edge_props(rec.get("props"))
                bid = bprops.get(spec.id_property)
                if bid in visited:
                    continue
                visited.add(bid)
                labels = rec.get("labels") or []
                blabel = next((x for x in labels if spec.node(x)), labels[0] if labels else None)
                item = ctx.summary(blabel, bprops)
                item["via"] = rec.get("via")
                edge = ctx.edge_props(rec.get("edge"))
                if edge:
                    item["edge"] = edge
                nodes.append(item)
                next_frontier.append(bid)
            if nodes:
                nodes.sort(key=lambda x: str(x.get("name")))
                entry = {"hop": hop, "count": len(nodes), "nodes": nodes[:_TRAVERSE_SHOW_PER_HOP]}
                if len(nodes) > _TRAVERSE_SHOW_PER_HOP:
                    entry["note"] = f"showing {_TRAVERSE_SHOW_PER_HOP} of {len(nodes)}"
                by_hop.append(entry)
            frontier = next_frontier

        out = {
            "start": ctx.summary(label, props),
            "relationship": relationship,
            "direction": direction,
            "max_depth": depth,
            "by_hop": by_hop,
            "total_reached": len(visited) - 1,
            "truncated": truncated,
        }
        if not by_hop:
            out["note"] = f"No active nodes reachable via {relationship} ({direction})."
        elif frontier and len(by_hop) == depth:
            out["note"] = "max_depth reached; more nodes may exist further out."
        return dumps(out)

    # ── find_paths ───────────────────────────────────────────────────

    def _expand(frontier: list[str]) -> list[tuple[str, str, str, str]] | str:
        """One undirected hop from *frontier*: [(src, rel, direction, dst)]."""
        by_label: dict[str | None, list[str]] = {}
        for nid in frontier:
            by_label.setdefault(spec.label_from_id(nid), []).append(nid)
        edges = []
        for lbl, ids in by_label.items():
            a = f"(a:{q(lbl)})" if lbl else "(a)"
            for d, pat in (("out", "-[r]->"), ("in", "<-[r]-")):
                r = ctx.run(
                    "find_paths.expand",
                    f"MATCH {a}{pat}(b){where(f'a.{idp} IN $ids', spec.any_node_active('b'), spec.rel_active('r', None))} "
                    f"RETURN a.{idp} AS src, type(r) AS rel, b.{idp} AS dst",
                    {"ids": ids},
                    row_limit=1000,
                )
                if r.error:
                    return r.error
                edges += [(x["src"], x["rel"], d, x["dst"]) for x in r.records]
        return edges

    @tool
    def find_paths(from_id: str, to_id: str, max_hops: int = 4) -> str:
        """Find the shortest connections between two nodes, over any relationships.

        Use for "how is A related to B?" questions. Searches outward from both
        ends at once, following relationships in either direction, and returns
        up to 3 shortest paths. Retired nodes and inactive relationships are
        never used. For a chain of ONE relationship type, use traverse instead.

        Args:
            from_id: `_id` of the first node.
            to_id: `_id` of the second node.
            max_hops: Maximum path length, 1-6 (default 4).

        Returns:
            JSON {from, to, paths: [{length, path: "A -[REL]-> B <-[REL]- C", nodes:
            [{_id, label, name}]}], searched_hops, truncated}.
        """
        limit = min(max(int(max_hops or 1), 1), 6)
        for nid in (from_id, to_id):
            resolved = ctx.resolve("find_paths", nid)
            if isinstance(resolved, str):
                return resolved
        if from_id == to_id:
            return error("from_id and to_id are the same node")

        # parents[side][node] = list of (prev_node, rel, direction-from-prev)
        parents = {"f": {from_id: []}, "b": {to_id: []}}
        frontiers = {"f": [from_id], "b": [to_id]}
        meets: list[str] = []
        truncated, hops = False, 0
        while hops < limit and frontiers["f"] and frontiers["b"]:
            side = "f" if len(frontiers["f"]) <= len(frontiers["b"]) else "b"
            frontier = frontiers[side]
            if len(frontier) > _FRONTIER_CAP:
                frontier, truncated = frontier[:_FRONTIER_CAP], True
            edges = _expand(frontier)
            if isinstance(edges, str):
                return error(edges)
            hops += 1
            nxt = []
            for src, rel, d, dst in edges:
                if dst in parents[side]:
                    if dst not in nxt:
                        continue
                    parents[side][dst].append((src, rel, d))
                    continue
                parents[side][dst] = [(src, rel, d)]
                nxt.append(dst)
            frontiers[side] = nxt
            other = "b" if side == "f" else "f"
            meets = [n for n in nxt if n in parents[other]]
            if meets:
                break

        def _chain(side: str, node: str) -> list[tuple[str, str, str]]:
            """Steps from the side's root to *node*: [(prev, rel, dir, node)…] as triples."""
            steps = []
            while parents[side].get(node):
                prev, rel, d = parents[side][node][0]
                steps.append((prev, rel, d, node))
                node = prev
            return list(reversed(steps))

        paths = []
        for m in meets[:_MAX_PATHS]:
            fwd = _chain("f", m)  # from_id ... m, directions relative to walking forward
            back = _chain("b", m)  # to_id ... m
            # Walking from m to to_id reverses each backward step's direction.
            tail = [(node, rel, "in" if d == "out" else "out", prev) for prev, rel, d, node in reversed(back)]
            paths.append(fwd + tail)

        ids = {from_id, to_id} | {s[0] for p in paths for s in p} | {s[3] for p in paths for s in p}
        names: dict[str, dict] = {}
        by_label: dict[str | None, list[str]] = {}
        for nid in ids:
            by_label.setdefault(spec.label_from_id(nid), []).append(nid)
        for lbl, group in by_label.items():
            n = f"(n:{q(lbl)})" if lbl else "(n)"
            r = ctx.run(
                "find_paths.names",
                f"MATCH {n} WHERE n.{idp} IN $ids RETURN n AS props, labels(n) AS labels",
                {"ids": group},
                row_limit=len(group),
            )
            for rec in r.records:
                p = ctx.edge_props(rec.get("props"))
                labels = rec.get("labels") or []
                nl = next((x for x in labels if spec.node(x)), labels[0] if labels else None)
                names[p.get(spec.id_property)] = ctx.summary(nl, p, with_display=False)

        def _label(nid: str) -> str:
            return names.get(nid, {}).get("name") or nid

        rendered = []
        for p in paths:
            text = _label(from_id)
            for prev, rel, d, node in p:
                text += f" -[{rel}]-> {_label(node)}" if d == "out" else f" <-[{rel}]- {_label(node)}"
            node_ids = [from_id] + [s[3] for s in p]
            rendered.append(
                {"length": len(p), "path": text, "nodes": [names.get(n, {"_id": n}) for n in node_ids]}
            )

        out = {
            "from": names.get(from_id, {"_id": from_id}),
            "to": names.get(to_id, {"_id": to_id}),
            "paths": rendered,
            "searched_hops": hops,
            "truncated": truncated,
        }
        if not rendered:
            out["note"] = f"No path of length <= {limit} between the two nodes over active records."
        return dumps(out)

    return [get_node, get_neighbors, traverse, find_paths]
