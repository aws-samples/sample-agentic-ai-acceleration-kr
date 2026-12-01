"""Load a dataset into Neo4j (local development and evaluation).

This is the ONLY write path in the project, and it deliberately bypasses the
read-only :class:`GraphBackend`: it opens its own driver session, so the agent's
backend never gains write capability. Point it at a development database.

Loading is idempotent: a uniqueness constraint on the identity property per
label, then batched ``UNWIND … MERGE`` for nodes and relationships. Re-running
updates properties in place; ``wipe=True`` empties the database first.
"""

from __future__ import annotations

from collections import defaultdict

from ..spec import GraphSpec
from .tabular import Dataset

_BATCH = 1000


def _q(name: str) -> str:
    return f"`{name}`"


def load_neo4j(
    spec: GraphSpec,
    ds: Dataset,
    *,
    uri: str,
    user: str,
    password: str,
    database: str | None = None,
    wipe: bool = False,
) -> dict[str, int]:
    from neo4j import GraphDatabase

    idp = _q(spec.id_property)
    loaded: dict[str, int] = {}
    with GraphDatabase.driver(uri, auth=(user, password)) as driver:
        driver.verify_connectivity()
        with driver.session(database=database) as session:
            if wipe:
                session.run("MATCH (n) CALL { WITH n DETACH DELETE n } IN TRANSACTIONS OF 10000 ROWS").consume()

            for label in {n.label for n in ds.nodes}:
                session.run(
                    f"CREATE CONSTRAINT {_q(f'{label.lower()}_identity')} IF NOT EXISTS "
                    f"FOR (n:{_q(label)}) REQUIRE n.{idp} IS UNIQUE"
                ).consume()

            nodes_by_label: dict[str, list[dict]] = defaultdict(list)
            for n in ds.nodes:
                nodes_by_label[n.label].append(n.props)
            for label, rows in nodes_by_label.items():
                for i in range(0, len(rows), _BATCH):
                    session.run(
                        f"UNWIND $rows AS row MERGE (n:{_q(label)} {{{idp}: row.{idp}}}) SET n += row",
                        rows=rows[i : i + _BATCH],
                    ).consume()
                loaded[label] = len(rows)

            edges_by_key: dict[tuple, list[dict]] = defaultdict(list)
            for e in ds.edges:
                edges_by_key[(e.type, e.from_label, e.to_label)].append(
                    {"a": e.from_id, "b": e.to_id, "props": e.props}
                )
            for (rtype, a_label, b_label), rows in edges_by_key.items():
                for i in range(0, len(rows), _BATCH):
                    session.run(
                        f"UNWIND $rows AS row "
                        f"MATCH (a:{_q(a_label)} {{{idp}: row.a}}) "
                        f"MATCH (b:{_q(b_label)} {{{idp}: row.b}}) "
                        f"MERGE (a)-[r:{_q(rtype)}]->(b) SET r += row.props",
                        rows=rows[i : i + _BATCH],
                    ).consume()
                key = f"[:{rtype}]"
                loaded[key] = loaded.get(key, 0) + len(rows)
    return loaded
