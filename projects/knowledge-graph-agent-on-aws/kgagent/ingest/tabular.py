"""Read plain CSV files into typed node / relationship records, as mapped by the spec.

The spec's ``source:`` blocks say which file and key column each label and
relationship comes from; each property's ``column`` (default: the property
name) says where its value lives. This module turns those files into
backend-neutral records:

    NodeRecord(label, id="Label:key", props={...typed...})
    EdgeRecord(type, from_label, from_id, to_label, to_id, props={...})

and reports data problems before anything is written: missing files/columns,
duplicate keys, values that do not parse as the declared type, and
relationships whose endpoints do not exist (dangling edges).
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field

from ..spec import GraphSpec, PropertySpec

_TRUE = {"true", "t", "yes", "y", "1"}
_FALSE = {"false", "f", "no", "n", "0"}


@dataclass
class NodeRecord:
    label: str
    id: str
    props: dict


@dataclass
class EdgeRecord:
    type: str
    from_label: str
    from_id: str
    to_label: str
    to_id: str
    props: dict


@dataclass
class Dataset:
    nodes: list[NodeRecord] = field(default_factory=list)
    edges: list[EdgeRecord] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def counts(self) -> dict:
        out: dict[str, int] = {}
        for n in self.nodes:
            out[n.label] = out.get(n.label, 0) + 1
        for e in self.edges:
            key = f"[:{e.type}]"
            out[key] = out.get(key, 0) + 1
        return out


def node_id(label: str, key: str) -> str:
    return f"{label}:{key}"


def convert(prop: PropertySpec, raw: str):
    """Parse a CSV cell into the property's declared type. '' -> None (omitted)."""
    text = raw.strip()
    if text == "":
        return None
    if prop.type == "int":
        return int(text)
    if prop.type == "float":
        return float(text)
    if prop.type == "bool":
        low = text.lower()
        if low in _TRUE:
            return True
        if low in _FALSE:
            return False
        raise ValueError(f"not a boolean: {raw!r}")
    return text  # string and date (dates are kept as ISO-8601 strings)


def _read(spec: GraphSpec, path_str: str, ds: Dataset, needed: list[str], owner: str) -> list[dict] | None:
    path = spec.resolve(path_str)
    if not path.is_file():
        ds.errors.append(f"{owner}: source file not found: {path}")
        return None
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        header = reader.fieldnames or []
        missing = [c for c in needed if c not in header]
        if missing:
            ds.errors.append(f"{owner}: {path.name} is missing column(s) {missing} (has {header})")
            return None
        return list(reader)


def _props(row: dict, props: tuple[PropertySpec, ...], owner: str, line: int, ds: Dataset) -> dict:
    out = {}
    for p in props:
        col = p.column or p.name
        if col not in row:
            continue
        try:
            value = convert(p, row[col] or "")
        except ValueError as e:
            ds.errors.append(f"{owner} row {line}: column {col!r}: {e}")
            continue
        if value is not None:
            out[p.name] = value
    return out


def read_dataset(spec: GraphSpec) -> Dataset:
    """Read every ``source:`` block of *spec*. Check ``Dataset.errors`` before loading."""
    ds = Dataset()
    known: dict[str, set[str]] = {}

    for n in spec.nodes:
        if not n.source:
            ds.warnings.append(f"{n.label}: no `source:` block — not loaded from CSV")
            continue
        cols = [n.source.key] + [p.column or p.name for p in n.properties]
        rows = _read(spec, n.source.file, ds, [n.source.key], n.label)
        if rows is None:
            continue
        absent = [c for c in cols[1:] if rows and c not in rows[0]]
        if absent:
            ds.warnings.append(f"{n.label}: declared properties without a column in {n.source.file}: {absent}")
        keys = known.setdefault(n.label, set())
        for i, row in enumerate(rows, start=2):
            key = (row.get(n.source.key) or "").strip()
            if not key:
                ds.errors.append(f"{n.label} row {i}: empty key column {n.source.key!r}")
                continue
            if key in keys:
                ds.errors.append(f"{n.label} row {i}: duplicate key {key!r}")
                continue
            keys.add(key)
            props = _props(row, n.properties, n.label, i, ds)
            props[spec.id_property] = node_id(n.label, key)
            ds.nodes.append(NodeRecord(n.label, props[spec.id_property], props))

    for r in spec.relationships:
        if not r.source:
            ds.warnings.append(f"[:{r.type}] ({r.from_label}->{r.to_label}): no `source:` block — not loaded")
            continue
        owner = f"[:{r.type}]"
        rows = _read(spec, r.source.file, ds, [r.source.from_key, r.source.to_key], owner)
        if rows is None:
            continue
        dangling = 0
        seen = set()
        for i, row in enumerate(rows, start=2):
            a = (row.get(r.source.from_key) or "").strip()
            b = (row.get(r.source.to_key) or "").strip()
            if not a or not b:
                continue  # an empty foreign key = no relationship for this row
            if a not in known.get(r.from_label, set()) or b not in known.get(r.to_label, set()):
                dangling += 1
                if dangling <= 5:
                    ds.errors.append(
                        f"{owner} row {i}: endpoint not found ({r.from_label} {a!r} -> {r.to_label} {b!r})"
                    )
                continue
            pair = (a, b)
            if pair in seen:
                ds.warnings.append(f"{owner} row {i}: duplicate pair {a!r} -> {b!r} (kept once)")
                continue
            seen.add(pair)
            ds.edges.append(
                EdgeRecord(
                    r.type,
                    r.from_label,
                    node_id(r.from_label, a),
                    r.to_label,
                    node_id(r.to_label, b),
                    _props(row, r.properties, owner, i, ds),
                )
            )
        if dangling > 5:
            ds.errors.append(f"{owner}: {dangling} dangling rows in total")
    return ds
