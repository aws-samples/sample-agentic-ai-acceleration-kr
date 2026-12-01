"""Backend factory — selects Neptune or Neo4j from the environment.

Selection rule (highest precedence first):

1. ``GRAPH_BACKEND`` explicitly set to ``neptune`` or ``neo4j``.
2. ``NEPTUNE_ENDPOINT`` present  -> Neptune.
3. Otherwise                     -> Neo4j (local Bolt default).

This is the single switch that moves the agent from a local graph to a
production Neptune cluster — no agent or tool code changes.
"""

from __future__ import annotations

import os

from .base import GraphBackend


def make_backend() -> GraphBackend:
    """Construct the configured :class:`GraphBackend` from environment vars."""
    choice = os.environ.get("GRAPH_BACKEND", "").strip().lower()
    neptune_endpoint = os.environ.get("NEPTUNE_ENDPOINT", "").strip()

    if choice == "neptune" or (not choice and neptune_endpoint):
        return _make_neptune(neptune_endpoint)
    if choice == "neo4j" or not choice:
        return _make_neo4j()
    raise ValueError(f"Unknown GRAPH_BACKEND={choice!r}. Use 'neptune' or 'neo4j'.")


def _make_neptune(endpoint: str) -> GraphBackend:
    from .neptune_backend import NeptuneBackend

    if not endpoint:
        raise ValueError(
            "GRAPH_BACKEND=neptune requires NEPTUNE_ENDPOINT to be set to the "
            "cluster endpoint host."
        )
    return NeptuneBackend(
        endpoint=endpoint,
        port=int(os.environ.get("NEPTUNE_PORT", "8182")),
        use_ssl=os.environ.get("NEPTUNE_USE_SSL", "true").lower() == "true",
        use_iam_auth=os.environ.get("NEPTUNE_USE_IAM_AUTH", "true").lower() == "true",
        region=os.environ.get("NEPTUNE_REGION") or os.environ.get("AWS_REGION"),
        tunnel=os.environ.get("NEPTUNE_TUNNEL", "").strip() or None,
    )


def _make_neo4j() -> GraphBackend:
    from .neo4j_backend import Neo4jBackend

    return Neo4jBackend(
        uri=os.environ.get("NEO4J_URI", "bolt://localhost:7687"),
        user=os.environ.get("NEO4J_USER", "neo4j"),
        password=os.environ.get("NEO4J_PASSWORD", "localdev-password"),
        database=os.environ.get("NEO4J_DATABASE") or None,
    )
