"""Write a dataset in the Amazon Neptune openCypher bulk-load CSV format.

Output layout (one file per label / relationship type, as the loader expects):

    <out>/nodes/<Label>.csv   :ID,:LABEL,_id:String,name:String,tier:Int,...
    <out>/edges/<TYPE>.csv    :ID,:START_ID,:END_ID,:TYPE,kind:String,...

Two details matter:

- The node's identity goes in BOTH ``:ID`` (Neptune's element id, used to join
  edges) and an ``_id`` *property* — the tools look nodes up by the property
  (``MATCH (n {_id: $id})``), and ``:ID`` alone is not a property. Loading
  without the property column makes every tool lookup return "not found".
- Edges carry their own ``:ID`` column, so start the load with
  ``userProvidedEdgeIds: TRUE`` (``infra/load_neptune.sh`` does).

Upload the directory to S3 and start the load with ``infra/load_neptune.sh``.
"""

from __future__ import annotations

import csv
from pathlib import Path

from ..spec import GraphSpec
from .tabular import Dataset

_TYPE = {"string": "String", "date": "String", "int": "Long", "float": "Double", "bool": "Bool"}


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def write_bulk(spec: GraphSpec, ds: Dataset, out_dir: str | Path) -> dict[str, int]:
    out = Path(out_dir)
    (out / "nodes").mkdir(parents=True, exist_ok=True)
    (out / "edges").mkdir(parents=True, exist_ok=True)
    written: dict[str, int] = {}

    for n in spec.nodes:
        rows = [r for r in ds.nodes if r.label == n.label]
        if not rows:
            continue
        props = [p for p in n.properties if p.name != spec.id_property]
        header = [":ID", ":LABEL", f"{spec.id_property}:String"] + [f"{p.name}:{_TYPE[p.type]}" for p in props]
        path = out / "nodes" / f"{n.label}.csv"
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh, lineterminator="\n")
            w.writerow(header)
            for r in rows:
                w.writerow([r.id, n.label, r.id] + [_cell(r.props.get(p.name)) for p in props])
        written[str(path.relative_to(out))] = len(rows)

    by_type: dict[str, list] = {}
    for e in ds.edges:
        by_type.setdefault(e.type, []).append(e)
    for rtype, rows in by_type.items():
        # A type may be declared for several label pairs; union their properties.
        props = []
        for r in spec.rels_of_type(rtype):
            for p in r.properties:
                if p.name not in {x.name for x in props}:
                    props.append(p)
        header = [":ID", ":START_ID", ":END_ID", ":TYPE"] + [f"{p.name}:{_TYPE[p.type]}" for p in props]
        path = out / "edges" / f"{rtype}.csv"
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh, lineterminator="\n")
            w.writerow(header)
            for i, e in enumerate(rows, start=1):
                w.writerow(
                    [f"{rtype}:{i}", e.from_id, e.to_id, rtype] + [_cell(e.props.get(p.name)) for p in props]
                )
        written[str(path.relative_to(out))] = len(rows)
    return written
