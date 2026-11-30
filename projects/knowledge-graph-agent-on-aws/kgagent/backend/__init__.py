"""Pluggable graph backend layer.

The agent talks to graphs through the :class:`GraphBackend` interface only.
Concrete backends (Neo4j / Bolt, Amazon Neptune) are selected at runtime from
environment variables via :func:`make_backend`, so the same agent code runs
unchanged against a local Neo4j container and a production Neptune cluster.
"""

from .base import GraphBackend, QueryResult
from .factory import make_backend

__all__ = ["GraphBackend", "QueryResult", "make_backend"]
