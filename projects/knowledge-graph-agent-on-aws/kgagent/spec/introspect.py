"""Draft a graph.yaml from a graph that is already loaded (Neo4j or Neptune).

For teams whose data is already in a graph, this is the starting point: it
samples the live graph through the same read-only backend the agent uses and
writes a spec with every label, relationship pattern and property it found,
plus guesses for the fields that need human judgment:

- ``name_property``      first populated string property named like name/title/*_name
- ``search_properties``  name-like and long free-text string properties
- ``active`` filter      a low-cardinality flag such as use_yn / is_active / status /
                         deleted — emitted as a COMMENTED suggestion, because a wrong
                         filter silently hides data
- property ``values``    listed when a string property has few distinct values

Only portable openCypher is used (no CALL / APOC / db.schema), so it works on
Neptune. The label and relationship scans read the whole graph once; on very
large graphs run it against a replica.
"""

from __future__ import annotations

import re
from collections import Counter

from ..backend.base import GraphBackend

_SAMPLE = 300
_MAX_VALUES = 8
_NAME_HINTS = ("name", "title", "label", "display_name")
_FLAG_HINTS = re.compile(r"(^|_)(use_yn|is_active|active|enabled|status|state|deleted|is_deleted|del_yn|lifecycle)$", re.I)
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _ptype(values: list) -> str:
    kinds = {type(v) for v in values if v is not None}
    if kinds <= {bool}:
        return "bool"
    if kinds <= {int}:
        return "int"
    if kinds <= {int, float}:
        return "float"
    return "string"


def _props(value) -> dict:
    if isinstance(value, dict):
        return {k: v for k, v in value.items() if k not in ("_element_id", "_labels", "_type")}
    if hasattr(value, "items"):
        return dict(value.items())
    return {}


def _profile(rows: list[dict]) -> dict[str, dict]:
    """Per property: type, fill rate, distinct values (capped), mean string length."""
    stats: dict[str, dict] = {}
    n = max(len(rows), 1)
    keys = sorted({k for r in rows for k in r})
    for k in keys:
        vals = [r.get(k) for r in rows if r.get(k) is not None]
        flat = [v for v in vals if not isinstance(v, (list, dict))]
        ptype = _ptype(flat)
        distinct = Counter(str(v) for v in flat)
        mean_len = sum(len(str(v)) for v in flat) / len(flat) if flat else 0
        stats[k] = {
            "type": ptype,
            "fill": len(vals) / n,
            "distinct": len(distinct),
            "values": [v for v, _ in distinct.most_common(_MAX_VALUES)],
            "mean_len": mean_len,
            "id_like": len(distinct) == len(flat) and len(flat) > 1,
            "url_like": bool(flat) and all(str(v).startswith(("http://", "https://", "s3://")) for v in flat),
        }
    return stats


def introspect(backend: GraphBackend, *, id_property: str = "_id", sample: int = _SAMPLE) -> dict:
    """Return a draft spec dict (see :func:`to_yaml` for the commented YAML)."""
    labels_r = backend.run_cypher("MATCH (n) RETURN labels(n)[0] AS label, count(*) AS cnt", row_limit=1000, timeout_s=300)
    if labels_r.error:
        raise RuntimeError(labels_r.error)
    rels_r = backend.run_cypher(
        "MATCH (a)-[r]->(b) RETURN labels(a)[0] AS a, type(r) AS t, labels(b)[0] AS b, count(*) AS cnt",
        row_limit=5000,
        timeout_s=300,
    )
    if rels_r.error:
        raise RuntimeError(rels_r.error)

    nodes, suggestions = [], {}
    for rec in sorted(labels_r.records, key=lambda r: -r["cnt"]):
        label = rec["label"]
        if not label or not _IDENT.match(label):
            continue
        r = backend.run_cypher(f"MATCH (n:`{label}`) RETURN n AS props LIMIT {sample}", row_limit=sample)
        rows = [_props(x.get("props")) for x in r.records]
        stats = _profile(rows)
        props = {}
        for k, s in stats.items():
            if k == id_property or not _IDENT.match(k):
                continue
            body: dict = {"type": s["type"]}
            if s["type"] == "string" and 1 < s["distinct"] <= _MAX_VALUES and not s["id_like"] and s["mean_len"] < 30:
                body["values"] = s["values"]
            if s["fill"] < 0.5:
                body["description"] = f"TODO: only {s['fill']:.0%} of sampled nodes have it"
            props[k] = body
        strings = [k for k, s in stats.items() if s["type"] == "string" and k in props]
        name_prop = next(
            (k for hint in _NAME_HINTS for k in strings if k.lower() == hint or k.lower().endswith("_" + hint)),
            next((k for k in strings if "name" in k.lower() or "title" in k.lower()), ""),
        )
        search = [name_prop] if name_prop else []
        search += [k for k in strings if k != name_prop and stats[k]["mean_len"] >= 40 and not stats[k]["url_like"]][:2]
        node = {"label": label, "description": f"TODO: describe {label} ({rec['cnt']} nodes)"}
        if name_prop:
            node["name_property"] = name_prop
        if search:
            node["search_properties"] = search
        node["properties"] = props
        nodes.append(node)
        flags = [k for k, s in stats.items() if _FLAG_HINTS.search(k) and 1 < s["distinct"] <= 5]
        if flags:
            k = flags[0]
            suggestions[label] = f"{k} in {stats[k]['values']}"
        if id_property not in stats:
            node["description"] += f" — WARNING: no `{id_property}` property; tools cannot look these nodes up"

    rels = []
    for rec in sorted(rels_r.records, key=lambda r: (r["t"] or "", -r["cnt"])):
        if not all(rec.get(k) and _IDENT.match(rec[k]) for k in ("a", "t", "b")):
            continue
        rr = backend.run_cypher(f"MATCH ()-[r:`{rec['t']}`]->() RETURN r AS props LIMIT 100", row_limit=100)
        stats = _profile([_props(x.get("props")) for x in rr.records])
        rel = {
            "type": rec["t"],
            "from": rec["a"],
            "to": rec["b"],
            "description": f"TODO: describe ({rec['cnt']} relationships)",
        }
        rprops = {k: {"type": s["type"]} for k, s in stats.items() if _IDENT.match(k)}
        if rprops:
            rel["properties"] = rprops
        rels.append(rel)
        flags = [k for k, s in stats.items() if _FLAG_HINTS.search(k) and 1 < s["distinct"] <= 5]
        if flags:
            suggestions[f"[:{rec['t']}]"] = f"{flags[0]} in {stats[flags[0]]['values']}"

    return {
        "version": 1,
        "name": "my-graph",
        "description": "TODO: one or two sentences on what this graph holds.",
        "agent": {"role": "TODO: who the assistant is and what it answers.", "language": "auto"},
        "id_property": id_property,
        "nodes": nodes,
        "relationships": rels,
        "_active_suggestions": suggestions,
    }


def to_yaml(draft: dict) -> str:
    import yaml

    suggestions = draft.pop("_active_suggestions", {})
    header = [
        "# Draft graph spec generated by `kgagent introspect`. Review every TODO, then run",
        "#   kgagent validate --spec <this file> --graph",
        "# Field reference: docs/graph-spec.md",
    ]
    if suggestions:
        header.append("#")
        header.append("# Possible retired-record flags found (add an `active:` block if they mean that):")
        for label, hint in suggestions.items():
            header.append(f"#   {label}: {hint}")
    header.append(
        "#\n# Optional next steps: add a `hierarchy:` if the graph has a containment tree, "
        "`query_tools:` for frequent questions, and `examples:` with verified Cypher."
    )
    body = yaml.safe_dump(draft, sort_keys=False, allow_unicode=True, width=100)
    return "\n".join(header) + "\n" + body
