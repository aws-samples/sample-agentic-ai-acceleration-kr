"""System prompt builder: static instructions + a schema rendered from the spec.

Pattern: the instructions live in a version-controlled ``system.md`` (diff-able,
reviewable); the graph-specific part — role, tool guide, schema, scope rules,
verified examples — is rendered from the graph spec. The result depends only on
the spec and the tool set, so it is identical on every request and forms the
cached prefix of each Bedrock call. Per-request or per-user data must NOT be
added here (it would bust the cache); pass it through tool results instead.

The tool guide is not redundant with the tool JSON schemas: measured on the
project this sample came from, deleting the prose routing hints ("start with X,
use Y for Z") made the model pick worse tools even though every tool still had
a docstring. Keep it short, but keep it.
"""

from __future__ import annotations

from pathlib import Path

from ..spec import GraphSpec, cypher_literal

_PROMPT_DIR = Path(__file__).parent

_TOOL_GUIDE = {
    "search_nodes": "**search_nodes(keyword, label)** — START HERE whenever the question names "
    "something. Finds nodes by name/title/description and returns their `_id`.",
    "get_node": "**get_node(node_id)** — one node's properties plus counts of its relationships, "
    "so you know what to expand next.",
    "get_neighbors": "**get_neighbors(node_id, relationship, direction, neighbor_label)** — list "
    "direct neighbors (one hop), paginated, with edge properties.",
    "traverse": "**traverse(node_id, relationship, direction, max_depth)** — follow ONE "
    "relationship type for several hops: dependency/prerequisite chains, reporting lines, "
    "blast radius. Results are grouped by hop.",
    "find_paths": "**find_paths(from_id, to_id)** — shortest connections between two nodes "
    "over any relationships (\"how is A related to B?\").",
    "count_nodes": "**count_nodes(label, group_by, filters, connected_to)** — counts and "
    "breakdowns for one label, optionally limited to one node's neighbors. Use it instead of "
    "writing COUNT Cypher whenever it can express the question.",
    "navigate": "**navigate(node_id, direction)** — move one step through the hierarchy "
    "(children / parent / siblings / ancestors).",
    "get_subtree": "**get_subtree(node_id, row_depth)** — overview of a whole hierarchy branch "
    "in ONE call: one row per child with counts of everything beneath it, plus exact totals. "
    "Use this for \"what's in X\" / \"how many per Y\" instead of repeated navigate calls.",
}

_FLOWS = [
    ("search_nodes", "A named thing → `search_nodes` → `get_node` → `get_neighbors` for the detail asked."),
    ("traverse", "Chains / impact (\"what depends on X\", \"what does X need\") → `search_nodes` → `traverse`."),
    ("find_paths", "\"How is A connected to B\" → `search_nodes` for both → `find_paths`."),
    ("get_subtree", "Overview of a branch of the hierarchy → `search_nodes` → `get_subtree`."),
    ("count_nodes", "\"How many / breakdown by\" → `count_nodes` (with `connected_to` when scoped to one node)."),
]


def _load(name: str) -> str:
    return (_PROMPT_DIR / name).read_text(encoding="utf-8")


def _first_sentence(text: str) -> str:
    text = " ".join(text.split())
    for end in (". ", "? "):
        if end in text:
            return text.split(end, 1)[0] + end.strip()
    return text


def _language_rule(language: str) -> str:
    if not language or language.lower() == "auto":
        return "Answer in the same language as the user's question, naturally and concisely."
    return f"Answer in {language}, naturally and concisely."


def _tool_guide(spec: GraphSpec, tool_names: list[str]) -> str:
    lines = [f"- {_TOOL_GUIDE[n]}" for n in _TOOL_GUIDE if n in tool_names]
    for qt in spec.query_tools:
        if qt.name in tool_names:
            args = ", ".join(p.name for p in qt.parameters)
            lines.append(f"- **{qt.name}({args})** — {_first_sentence(qt.description)}")
    lines.append(
        "\nUse **run_readonly_cypher** ONLY when no tool above can express the request: "
        "multi-hop or cross-label aggregates, rankings, coverage gaps (\"X with no Y\"), or "
        "unusual joins. Start from a matching query example below when one exists."
    )
    return "\n".join(lines)


def _flows(tool_names: list[str]) -> str:
    return "\n".join(f"- {text}" for name, text in _FLOWS if name in tool_names)


def _prop_line(p) -> str:
    bits = [p.type]
    if p.values:
        bits.append("values: " + " | ".join(str(v) for v in p.values))
    desc = f" — {p.description}" if p.description else ""
    return f"`{p.name}` ({'; '.join(bits)}){desc}"


def _example_id(spec: GraphSpec) -> str:
    """A real identity value from the spec (query-tool example args), else a placeholder."""
    for qt in spec.query_tools:
        for value in qt.example_args.values():
            if isinstance(value, str) and spec.label_from_id(value):
                return value
    return f"{spec.nodes[0].label}:<key>"


def render_schema(spec: GraphSpec) -> str:
    out = [f"# Graph schema — {spec.name}"]
    if spec.description:
        out.append(spec.description)
    example_id = _example_id(spec)
    out.append(
        f"\nNode identity: every node has the `{spec.id_property}` property, unique across labels"
        f" (format \"Label:key\", e.g. \"{example_id}\"). Pass it to tools as `node_id`."
    )

    out.append("\n## Node labels")
    for n in spec.nodes:
        head = f"- **{n.label}**" + (f" — {n.description}" if n.description else "")
        out.append(head)
        if n.properties:
            out.append("  - Properties: " + "; ".join(_prop_line(p) for p in n.properties))
        meta = []
        if n.name_property:
            meta.append(f"name: `{n.name_property}`")
        if n.search_properties:
            meta.append("searchable: " + ", ".join(f"`{p}`" for p in n.search_properties))
        if n.active:
            meta.append(f"active when {n.active.describe()}")
        if meta:
            out.append("  - " + " · ".join(meta))

    out.append("\n## Relationships (direction matters)")
    for r in spec.relationships:
        props = ""
        if r.properties:
            props = " {" + ", ".join(
                f"{p.name}: {p.type}" + (f" ({'|'.join(str(v) for v in p.values)})" if p.values else "")
                for p in r.properties
            ) + "}"
        desc = f" — {' '.join(r.description.split())}" if r.description else ""
        out.append(f"- (:{r.from_label})-[:{r.type}{props}]->(:{r.to_label}){desc}")
        for p in r.properties:
            if p.description:
                out.append(f"  - `{p.name}`: {p.description}")

    chains = [r.type for r in spec.relationships if r.from_label == r.to_label]
    if chains:
        out.append(
            "\nSelf-referencing relationships (follow them with `traverse`): "
            + ", ".join(f"`{c}`" for c in dict.fromkeys(chains))
        )

    if spec.hierarchy:
        h = spec.hierarchy
        out.append("\n## Hierarchy (strict containment tree, top → bottom)")
        if h.description:
            out.append(h.description)
        path = h.levels[0].label
        for lvl in h.levels[1:]:
            arrow = f"<-[:{lvl.parent_relationship}]-" if lvl.points_up else f"-[:{lvl.parent_relationship}]->"
            path += f" {arrow} {lvl.label}"
        out.append(path)
        if h.attachments:
            out.append(
                "Attached content counted by get_subtree: "
                + ", ".join(f"{a.label} (via {a.relationship} on {a.level})" for a in h.attachments)
            )

    out.append("\n## Scope rules — retired records")
    filtered_nodes = [n for n in spec.nodes if n.active]
    filtered_rels = [r for r in spec.relationships if r.active]
    if filtered_nodes or filtered_rels:
        out.append(
            "The tools hide retired records automatically. Hand-written Cypher must apply the "
            "same filters itself:"
        )
        for n in filtered_nodes:
            out.append(f"- {n.label}: `{n.active.predicate('x', quoted=False)}`")
        for r in filtered_rels:
            out.append(f"- [:{r.type}] relationships: `{r.active.predicate('r', quoted=False)}`")
        unfiltered = [n.label for n in spec.nodes if not n.active]
        if unfiltered:
            out.append(
                f"All other labels ({', '.join(unfiltered)}) and relationships have NO active "
                "filter. Never filter them on those properties: a filter on a property a "
                "record does not carry silently returns zero rows."
            )
    else:
        out.append("This graph has no retired-record filters.")

    value_hints = []
    for n in spec.nodes:
        for p in n.properties:
            if p.type == "date":
                value_hints.append(f"`{n.label}.{p.name}` is an ISO-8601 string; compare as strings.")
            if p.type == "bool":
                value_hints.append(f"`{n.label}.{p.name}` is a boolean: write `= true`, not `= 'true'`.")
    for r in spec.relationships:
        for p in r.properties:
            if p.type == "bool":
                value_hints.append(f"`[:{r.type}].{p.name}` is a boolean: write `= true`, not `= 'true'`.")
    if value_hints:
        out.append("\nValue hints: " + " ".join(dict.fromkeys(value_hints)))

    out.append(
        """
## openCypher dialect — stay portable (Amazon Neptune and Neo4j)
Each of these fails outright on Neptune, so a query that uses one returns nothing:
1. No `CALL` procedures or APOC, and no `EXISTS { … }` / `COUNT { … }` subqueries. For
   "X with no Y" use a pattern predicate, `WHERE NOT ((x)<-[:REL]-(:Label))`, or
   `OPTIONAL MATCH` + `count(y) = 0`.
2. Comments only with `//`. A `--` comment is parsed as arithmetic.
3. Keep each MATCH pattern on ONE line; a pattern wrapped across lines is rejected.
4. A plain `MATCH` may not follow an `OPTIONAL MATCH`; put plain MATCHes first.
Also: when joins fan out, count `DISTINCT` nodes; order by explicit properties; string
matching is case-sensitive, so use `toLower(x.prop) CONTAINS 'term'` for keywords."""
    )

    if spec.examples:
        out.append("\n## Query examples (verified against this graph — start from these)")
        for ex in spec.examples:
            out.append(f"\nQ: {ex.question}")
            if ex.notes:
                out.append(ex.notes)
            out.append(f"```cypher\n{ex.cypher}\n```")
    return "\n".join(out)


def build_system_prompt(spec: GraphSpec, tool_names: list[str] | None = None) -> str:
    """Assemble the static system prompt for *spec* and the registered tools."""
    from ..tools import BUILTIN_TOOL_NAMES

    names = list(tool_names) if tool_names is not None else [
        n for n in BUILTIN_TOOL_NAMES if spec.hierarchy or n not in ("navigate", "get_subtree")
    ] + [t.name for t in spec.query_tools]
    role = spec.agent.role or (
        f"You are {spec.agent.name}, an assistant that answers questions about the "
        f"{spec.name} knowledge graph using the tools below."
    )
    extra = ""
    if spec.agent.instructions:
        extra = "\n# Domain notes\n\n" + spec.agent.instructions.strip() + "\n"
    body = (
        _load("system.md")
        .replace("{{role}}", role.strip())
        .replace("{{language_rule}}", _language_rule(spec.agent.language))
        .replace("{{tool_guide}}", _tool_guide(spec, names))
        .replace("{{flows}}", _flows(names))
        .replace("{{domain_instructions}}", extra)
    )
    return f"{body.rstrip()}\n\n{render_schema(spec)}\n"


__all__ = ["build_system_prompt", "render_schema", "cypher_literal"]
