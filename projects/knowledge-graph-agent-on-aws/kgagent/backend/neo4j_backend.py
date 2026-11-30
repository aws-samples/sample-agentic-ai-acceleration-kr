"""Neo4j / Bolt backend.

Works with a local Neo4j (Finch/Docker container) or any Bolt-compatible
endpoint. Used for local development and evaluation; swap to Neptune for
production by setting ``NEPTUNE_ENDPOINT`` (see :func:`make_backend`).
"""

from __future__ import annotations

import time

from neo4j import GraphDatabase, Query, RoutingControl
from neo4j.exceptions import Neo4jError

from .base import GraphBackend, QueryResult
from .guard import WriteQueryError, assert_read_only, ensure_row_limit


class Neo4jBackend(GraphBackend):
    def __init__(self, uri: str, user: str, password: str, *, database: str | None = None):
        self._driver = GraphDatabase.driver(uri, auth=(user, password))
        self._database = database

    def run_cypher(
        self,
        query: str,
        params: dict | None = None,
        *,
        row_limit: int = 200,
        timeout_s: int = 30,
    ) -> QueryResult:
        try:
            assert_read_only(query)
        except WriteQueryError as e:
            return QueryResult(error=str(e), query_text=query)

        limited_query = ensure_row_limit(query, row_limit)
        t0 = time.perf_counter()
        try:
            # routing_=READ pins the query to a reader (belt-and-suspenders with
            # the read-only guard). timeout lives on the Query object — passing
            # it as a kwarg would be misread as a Cypher parameter in driver 6.x.
            eager = self._driver.execute_query(
                Query(limited_query, timeout=timeout_s),
                parameters_=params or {},
                routing_=RoutingControl.READ,
                database_=self._database,
            )
            records_raw = [dict(record) for record in eager.records]
            columns = list(eager.keys)
        except Neo4jError as e:
            return QueryResult(
                error=f"{e.code}: {e.message}" if getattr(e, "code", None) else str(e),
                elapsed_ms=(time.perf_counter() - t0) * 1000,
                query_text=query,
            )

        elapsed = (time.perf_counter() - t0) * 1000
        # ensure_row_limit over-fetched by one; trim it and flag real truncation.
        truncated = len(records_raw) > row_limit
        if truncated:
            records_raw = records_raw[:row_limit]
        return QueryResult(
            records=records_raw,
            columns=columns,
            row_count=len(records_raw),
            truncated=truncated,
            elapsed_ms=elapsed,
            query_text=query,
        )

    def health(self) -> bool:
        try:
            self._driver.verify_connectivity()
            return True
        except Exception:
            return False

    def close(self) -> None:
        self._driver.close()
