"""The graph spec — the one file that plugs your data into the agent.

A ``graph.yaml`` describes your graph: which node labels and relationships
exist, which property names a node, which properties are searchable, which
records are retired (soft-deleted), whether a containment hierarchy exists,
and optional domain-specific query tools. Everything domain-specific in the
agent — the system prompt's schema section, the scope filters the tools apply,
the hierarchy tools, the extra query tools — is derived from this spec, so
bringing a new dataset is a YAML edit, not a code change.

The same file optionally maps plain CSV files to nodes and relationships
(``source:`` blocks), which ``kgagent ingest`` uses to load the data. A spec for
a graph that is already loaded simply omits the ``source:`` blocks.

See ``docs/graph-spec.md`` for the field reference.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

PROPERTY_TYPES = ("string", "int", "float", "bool", "date")

# Labels / relationship types / property names are interpolated into Cypher
# (they cannot be query parameters), so the spec restricts them to identifiers.
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_TOOL_NAME = re.compile(r"^[a-z][a-z0-9_]{2,63}$")


class SpecError(ValueError):
    """Raised when a graph spec is malformed. The message lists every problem."""


# ── Dataclasses ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class PropertySpec:
    name: str
    type: str = "string"
    description: str = ""
    values: tuple = ()  # known/allowed values, shown to the model as hints
    column: str = ""  # source CSV column (defaults to the property name)


@dataclass(frozen=True)
class ActiveFilter:
    """Marks which records are live. Retired records are hidden by every tool.

    Exactly one of ``equals`` / ``not_in`` is set:
      - ``equals``: a record is active only when ``property == equals``
        (a missing property counts as inactive).
      - ``not_in``: a record is active unless ``property`` is one of the values
        (a missing property counts as active).
    """

    property: str
    equals: Any = None
    not_in: tuple = ()

    def predicate(self, var: str, quoted: bool = True) -> str:
        """Cypher boolean expression that is true for an active record.

        ``quoted=False`` drops the identifier backticks (for display in the prompt;
        spec identifiers are validated, so both forms are equivalent Cypher).
        """
        prop = f"{var}.`{self.property}`" if quoted else f"{var}.{self.property}"
        if self.not_in:
            values = ", ".join(cypher_literal(v) for v in self.not_in)
            return f"NOT coalesce({prop} IN [{values}], false)"
        return f"{prop} = {cypher_literal(self.equals)}"

    def describe(self) -> str:
        if self.not_in:
            return f"`{self.property}` not in {list(self.not_in)}"
        return f"`{self.property}` = {cypher_literal(self.equals)}"


@dataclass(frozen=True)
class NodeSource:
    file: str
    key: str  # column holding the node key; identity becomes "Label:<key>"


@dataclass(frozen=True)
class NodeSpec:
    label: str
    description: str = ""
    name_property: str = ""
    search_properties: tuple[str, ...] = ()
    display_properties: tuple[str, ...] = ()
    properties: tuple[PropertySpec, ...] = ()
    active: ActiveFilter | None = None
    source: NodeSource | None = None

    def prop(self, name: str) -> PropertySpec | None:
        return next((p for p in self.properties if p.name == name), None)


@dataclass(frozen=True)
class RelSource:
    file: str
    from_key: str
    to_key: str


@dataclass(frozen=True)
class RelSpec:
    type: str
    from_label: str
    to_label: str
    description: str = ""
    properties: tuple[PropertySpec, ...] = ()
    active: ActiveFilter | None = None
    source: RelSource | None = None

    def prop(self, name: str) -> PropertySpec | None:
        return next((p for p in self.properties if p.name == name), None)


@dataclass(frozen=True)
class HierarchyLevel:
    label: str
    parent_relationship: str = ""  # empty for the top level
    # True when the relationship points child -> parent, e.g. (Team)-[:PART_OF]->(BU).
    # Derived from the relationship's from/to labels at load time.
    points_up: bool = True
    order_property: str = ""


@dataclass(frozen=True)
class Attachment:
    """Leaf content hung off a hierarchy level, counted in subtree rollups."""

    label: str
    relationship: str
    level: str  # the hierarchy label it attaches to
    points_up: bool = True  # (attachment)-[rel]->(level node)


@dataclass(frozen=True)
class Hierarchy:
    levels: tuple[HierarchyLevel, ...]
    attachments: tuple[Attachment, ...] = ()
    description: str = ""

    def index(self, label: str) -> int:
        for i, lvl in enumerate(self.levels):
            if lvl.label == label:
                return i
        return -1


@dataclass(frozen=True)
class ToolParam:
    name: str
    type: str = "string"
    description: str = ""
    required: bool = True
    default: Any = None


@dataclass(frozen=True)
class QueryTool:
    """A domain query exposed to the model as its own tool (no Python needed)."""

    name: str
    description: str
    cypher: str
    parameters: tuple[ToolParam, ...] = ()
    example_args: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Example:
    question: str
    cypher: str
    notes: str = ""


@dataclass(frozen=True)
class AgentSettings:
    name: str = "Knowledge graph assistant"
    role: str = ""
    language: str = "auto"  # "auto" = reply in the user's language
    instructions: str = ""


@dataclass(frozen=True)
class GraphSpec:
    name: str
    description: str
    nodes: tuple[NodeSpec, ...]
    relationships: tuple[RelSpec, ...]
    agent: AgentSettings = AgentSettings()
    id_property: str = "_id"
    hierarchy: Hierarchy | None = None
    query_tools: tuple[QueryTool, ...] = ()
    examples: tuple[Example, ...] = ()
    synonyms: dict = field(default_factory=dict)
    base_dir: Path = Path(".")

    # ── lookups ──
    def node(self, label: str) -> NodeSpec | None:
        return next((n for n in self.nodes if n.label == label), None)

    def rel(self, rel_type: str) -> RelSpec | None:
        return next((r for r in self.relationships if r.type == rel_type), None)

    def rels_of_type(self, rel_type: str) -> list[RelSpec]:
        return [r for r in self.relationships if r.type == rel_type]

    @property
    def labels(self) -> list[str]:
        return [n.label for n in self.nodes]

    @property
    def rel_types(self) -> list[str]:
        seen: list[str] = []
        for r in self.relationships:
            if r.type not in seen:
                seen.append(r.type)
        return seen

    def label_from_id(self, node_id: str) -> str | None:
        """The label encoded in a ``"Label:key"`` identity, if it is a known label."""
        if not isinstance(node_id, str) or ":" not in node_id:
            return None
        prefix = node_id.split(":", 1)[0]
        return prefix if self.node(prefix) else None

    # ── Cypher fragments shared by the tools ──
    def node_active(self, var: str, label: str | None) -> str:
        """Active predicate for a node of a KNOWN label ('' when unfiltered)."""
        spec = self.node(label) if label else None
        return spec.active.predicate(var) if spec and spec.active else ""

    def any_node_active(self, var: str) -> str:
        """Active predicate for a node whose label is not known in advance.

        One ``(NOT 'L' IN labels(n) OR <pred>)`` term per filtered label, so an
        unfiltered label is never tested against a property it does not carry
        (which would silently drop every row).
        """
        terms = [
            f"(NOT '{n.label}' IN labels({var}) OR {n.active.predicate(var)})"
            for n in self.nodes
            if n.active
        ]
        return " AND ".join(terms)

    def rel_active(self, var: str, rel_type: str | None) -> str:
        terms = []
        for r in self.relationships:
            if r.active and (rel_type is None or r.type == rel_type):
                pred = r.active.predicate(var)
                terms.append(pred if rel_type else f"(type({var}) <> '{r.type}' OR {pred})")
        # Deduplicate (a type can be declared for several label pairs).
        return " AND ".join(dict.fromkeys(terms))

    def name_expr(self, var: str) -> str:
        """Cypher expression yielding a display name for a node of any label."""
        whens = [
            f"WHEN '{n.label}' IN labels({var}) THEN {var}.`{n.name_property}`"
            for n in self.nodes
            if n.name_property
        ]
        fallback = f"{var}.`{self.id_property}`"
        if not whens:
            return fallback
        return f"coalesce(CASE {' '.join(whens)} END, {fallback})"

    def display_name(self, label: str | None, props: dict) -> str:
        spec = self.node(label) if label else None
        if spec and spec.name_property and props.get(spec.name_property) not in (None, ""):
            return str(props[spec.name_property])
        for key in ("name", "title"):
            if props.get(key):
                return str(props[key])
        return str(props.get(self.id_property, ""))

    def resolve(self, path: str) -> Path:
        p = Path(path)
        return p if p.is_absolute() else self.base_dir / p


def cypher_literal(value: Any) -> str:
    """Render a scalar as a Cypher literal (used only for spec-authored values)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if value is None:
        return "null"
    text = str(value).replace("\\", "\\\\").replace("'", "\\'")
    return f"'{text}'"


# ── Loading ──────────────────────────────────────────────────────────


def load_spec(path: str | Path) -> GraphSpec:
    """Load and validate a ``graph.yaml``. Raises :class:`SpecError` on problems."""
    path = Path(path)
    if not path.is_file():
        raise SpecError(f"Graph spec not found: {path}")
    with open(path, encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    return parse_spec(raw, base_dir=path.resolve().parent)


def parse_spec(raw: dict, base_dir: Path | str = ".") -> GraphSpec:
    errors: list[str] = []
    if not isinstance(raw, dict):
        raise SpecError("graph spec must be a YAML mapping")

    id_property = raw.get("id_property", "_id")
    if not _IDENT.match(str(id_property)):
        errors.append(f"id_property {id_property!r} must be an identifier")

    nodes = [_parse_node(n, errors) for n in _as_list(raw.get("nodes"), "nodes", errors)]
    nodes = [n for n in nodes if n is not None]
    labels = {n.label for n in nodes}
    if len(labels) != len(nodes):
        errors.append("duplicate node labels")
    if not nodes:
        errors.append("at least one node label is required under `nodes:`")

    rels = [
        _parse_rel(r, labels, errors)
        for r in _as_list(raw.get("relationships"), "relationships", errors)
    ]
    rels = [r for r in rels if r is not None]

    hierarchy = _parse_hierarchy(raw.get("hierarchy"), nodes, rels, errors)
    query_tools = tuple(
        t for t in (_parse_query_tool(t, errors) for t in _as_list(raw.get("query_tools"), "query_tools", errors)) if t
    )
    names = [t.name for t in query_tools]
    if len(set(names)) != len(names):
        errors.append("duplicate query tool names")

    examples = []
    for i, ex in enumerate(_as_list(raw.get("examples"), "examples", errors)):
        if not isinstance(ex, dict) or not ex.get("question") or not ex.get("cypher"):
            errors.append(f"examples[{i}] needs `question` and `cypher`")
            continue
        examples.append(Example(str(ex["question"]), str(ex["cypher"]).strip(), str(ex.get("notes", ""))))

    agent_raw = raw.get("agent") or {}
    agent = AgentSettings(
        name=str(agent_raw.get("name", "Knowledge graph assistant")),
        role=str(agent_raw.get("role", "")).strip(),
        language=str(agent_raw.get("language", "auto")),
        instructions=str(agent_raw.get("instructions", "")).strip(),
    )

    synonyms_raw = (raw.get("search") or {}).get("synonyms") or {}
    synonyms = {
        str(k).lower(): [str(x).lower() for x in (v if isinstance(v, list) else [v])]
        for k, v in synonyms_raw.items()
    }

    if errors:
        raise SpecError("Invalid graph spec:\n  - " + "\n  - ".join(errors))

    return GraphSpec(
        name=str(raw.get("name", "graph")),
        description=str(raw.get("description", "")).strip(),
        nodes=tuple(nodes),
        relationships=tuple(rels),
        agent=agent,
        id_property=str(id_property),
        hierarchy=hierarchy,
        query_tools=query_tools,
        examples=tuple(examples),
        synonyms=synonyms,
        base_dir=Path(base_dir),
    )


def _as_list(value, where: str, errors: list[str]) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        errors.append(f"`{where}` must be a list")
        return []
    return value


def _ident(value, what: str, errors: list[str]) -> str:
    text = str(value or "")
    if not _IDENT.match(text):
        errors.append(f"{what} {value!r} must be an identifier (letters, digits, _)")
    return text


def _parse_props(raw, owner: str, errors: list[str]) -> tuple[PropertySpec, ...]:
    props = []
    for name, body in (raw or {}).items():
        _ident(name, f"{owner} property", errors)
        body = body if isinstance(body, dict) else {"type": body or "string"}
        ptype = str(body.get("type", "string"))
        if ptype not in PROPERTY_TYPES:
            errors.append(f"{owner}.{name}: type {ptype!r} not in {PROPERTY_TYPES}")
        values = body.get("values")
        if values is None:
            values = ()
        elif not isinstance(values, (list, tuple)):
            values = (values,)
        props.append(
            PropertySpec(
                name=str(name),
                type=ptype,
                description=str(body.get("description", "")).strip(),
                values=tuple(values),
                column=str(body.get("column", "") or ""),
            )
        )
    return tuple(props)


def _parse_active(raw, owner: str, errors: list[str]) -> ActiveFilter | None:
    if not raw:
        return None
    if not isinstance(raw, dict) or "property" not in raw:
        errors.append(f"{owner}.active needs `property` and one of `equals` / `not_in`")
        return None
    prop = _ident(raw["property"], f"{owner}.active.property", errors)
    has_eq, has_not_in = "equals" in raw, "not_in" in raw
    if has_eq == has_not_in:
        errors.append(f"{owner}.active needs exactly one of `equals` / `not_in`")
        return None
    if has_not_in:
        vals = raw["not_in"]
        vals = tuple(vals) if isinstance(vals, list) else (vals,)
        return ActiveFilter(property=prop, not_in=vals)
    return ActiveFilter(property=prop, equals=raw["equals"])


def _parse_node(raw, errors: list[str]) -> NodeSpec | None:
    if not isinstance(raw, dict) or "label" not in raw:
        errors.append("every entry under `nodes:` needs a `label`")
        return None
    label = _ident(raw["label"], "node label", errors)
    props = _parse_props(raw.get("properties"), label, errors)
    prop_names = {p.name for p in props}

    def _prop_list(key: str) -> tuple[str, ...]:
        vals = tuple(str(v) for v in (raw.get(key) or ()))
        for v in vals:
            _ident(v, f"{label}.{key} entry", errors)
            if props and v not in prop_names:
                errors.append(f"{label}.{key}: {v!r} is not a declared property")
        return vals

    name_property = str(raw.get("name_property", "") or "")
    if name_property:
        _ident(name_property, f"{label}.name_property", errors)
        if props and name_property not in prop_names:
            errors.append(f"{label}.name_property {name_property!r} is not a declared property")

    source = None
    if raw.get("source"):
        src = raw["source"]
        if not isinstance(src, dict) or not src.get("file") or not src.get("key"):
            errors.append(f"{label}.source needs `file` and `key`")
        else:
            source = NodeSource(file=str(src["file"]), key=str(src["key"]))

    return NodeSpec(
        label=label,
        description=str(raw.get("description", "")).strip(),
        name_property=name_property,
        search_properties=_prop_list("search_properties"),
        display_properties=_prop_list("display_properties"),
        properties=props,
        active=_parse_active(raw.get("active"), label, errors),
        source=source,
    )


def _parse_rel(raw, labels: set[str], errors: list[str]) -> RelSpec | None:
    if not isinstance(raw, dict) or not all(k in raw for k in ("type", "from", "to")):
        errors.append("every entry under `relationships:` needs `type`, `from` and `to`")
        return None
    rtype = _ident(raw["type"], "relationship type", errors)
    for end in ("from", "to"):
        if raw[end] not in labels:
            errors.append(f"relationship {rtype}: `{end}` label {raw[end]!r} is not declared under nodes")
    source = None
    if raw.get("source"):
        src = raw["source"]
        if not isinstance(src, dict) or not all(src.get(k) for k in ("file", "from_key", "to_key")):
            errors.append(f"relationship {rtype}.source needs `file`, `from_key` and `to_key`")
        else:
            source = RelSource(str(src["file"]), str(src["from_key"]), str(src["to_key"]))
    return RelSpec(
        type=rtype,
        from_label=str(raw["from"]),
        to_label=str(raw["to"]),
        description=str(raw.get("description", "")).strip(),
        properties=_parse_props(raw.get("properties"), rtype, errors),
        active=_parse_active(raw.get("active"), rtype, errors),
        source=source,
    )


def _direction(rels: list[RelSpec], rtype: str, child: str, parent: str) -> bool | None:
    """True if ``rtype`` points child -> parent, False if parent -> child, None if absent."""
    for r in rels:
        if r.type != rtype:
            continue
        if (r.from_label, r.to_label) == (child, parent):
            return True
        if (r.from_label, r.to_label) == (parent, child):
            return False
    return None


def _parse_hierarchy(raw, nodes: list[NodeSpec], rels: list[RelSpec], errors: list[str]) -> Hierarchy | None:
    if not raw:
        return None
    labels = {n.label for n in nodes}
    levels: list[HierarchyLevel] = []
    for i, lvl in enumerate(raw.get("levels") or []):
        if not isinstance(lvl, dict) or lvl.get("label") not in labels:
            errors.append(f"hierarchy.levels[{i}] needs a `label` declared under nodes")
            continue
        order = str(lvl.get("order_property", "") or "")
        if i == 0:
            levels.append(HierarchyLevel(label=lvl["label"], order_property=order))
            continue
        rtype = str(lvl.get("parent_relationship", ""))
        parent = levels[-1].label if levels else ""
        up = _direction(rels, rtype, lvl["label"], parent)
        if up is None:
            errors.append(
                f"hierarchy level {lvl['label']}: parent_relationship {rtype!r} must be a "
                f"relationship between {lvl['label']} and {parent}"
            )
            continue
        levels.append(HierarchyLevel(lvl["label"], rtype, up, order))
    if len(levels) < 2:
        errors.append("hierarchy needs at least two levels")
        return None

    level_labels = {lvl.label for lvl in levels}
    attachments = []
    for i, att in enumerate(raw.get("attachments") or []):
        if not isinstance(att, dict) or not all(att.get(k) for k in ("label", "relationship", "level")):
            errors.append(f"hierarchy.attachments[{i}] needs `label`, `relationship` and `level`")
            continue
        if att["level"] not in level_labels:
            errors.append(f"hierarchy.attachments[{i}]: level {att['level']!r} is not a hierarchy level")
            continue
        up = _direction(rels, att["relationship"], att["label"], att["level"])
        if up is None:
            errors.append(
                f"hierarchy.attachments[{i}]: {att['relationship']!r} must connect "
                f"{att['label']} and {att['level']}"
            )
            continue
        attachments.append(Attachment(att["label"], att["relationship"], att["level"], up))
    return Hierarchy(tuple(levels), tuple(attachments), str(raw.get("description", "")).strip())


def _parse_query_tool(raw, errors: list[str]) -> QueryTool | None:
    if not isinstance(raw, dict) or not all(raw.get(k) for k in ("name", "description", "cypher")):
        errors.append("every query tool needs `name`, `description` and `cypher`")
        return None
    name = str(raw["name"])
    if not _TOOL_NAME.match(name):
        errors.append(f"query tool name {name!r} must be snake_case, 3-64 chars")
    params = []
    for pname, body in (raw.get("parameters") or {}).items():
        _ident(pname, f"query tool {name} parameter", errors)
        body = body if isinstance(body, dict) else {"type": body or "string"}
        ptype = str(body.get("type", "string"))
        if ptype not in ("string", "integer", "number", "boolean"):
            errors.append(f"query tool {name}.{pname}: type must be string/integer/number/boolean")
        params.append(
            ToolParam(
                name=str(pname),
                type=ptype,
                description=str(body.get("description", "")).strip(),
                required="default" not in body,
                default=body.get("default"),
            )
        )
    # Write-clause check up front so a bad spec fails at startup, not mid-conversation.
    from ..backend.guard import WriteQueryError, assert_read_only

    try:
        assert_read_only(str(raw["cypher"]))
    except WriteQueryError as e:
        errors.append(f"query tool {name}: {e}")
    return QueryTool(
        name=name,
        description=str(raw["description"]).strip(),
        cypher=str(raw["cypher"]).strip(),
        parameters=tuple(params),
        example_args=dict(raw.get("example_args") or {}),
    )
