"""Amazon Neptune backend (openCypher over HTTPS).

Talks to Neptune's ``/openCypher`` HTTPS endpoint. IAM database authentication
(SigV4 request signing) is enabled by default and can be turned off for
clusters that use VPC-only network auth.

Neptune returns openCypher results in a ``{"results": [ {col: value, ...} ]}``
envelope, which we normalize into the shared :class:`QueryResult`.

Endpoint conventions:
    NEPTUNE_ENDPOINT        neptune cluster host, e.g.
                            my-cluster.cluster-xxxx.us-east-1.neptune.amazonaws.com
    NEPTUNE_PORT            default 8182
    NEPTUNE_USE_IAM_AUTH    "true" (default) to SigV4-sign requests
    NEPTUNE_USE_SSL         "true" (default)
    NEPTUNE_TUNNEL          optional "127.0.0.1:8182" — send requests to a local
                            SSM port-forward instead of resolving the endpoint
                            (development from a laptop; see below)

SigV4 signs the ``Host`` header and Neptune's TLS certificate names the real
endpoint, so a tunnel cannot simply be addressed as ``https://localhost``. With
``NEPTUNE_TUNNEL`` set, the TCP connection goes to the tunnel while TLS SNI,
certificate verification, the ``Host`` header and the signature all keep the
real endpoint name — no ``/etc/hosts`` edit (and no sudo) needed.
"""

from __future__ import annotations

import logging
import random
import time

from .base import GraphBackend, QueryResult
from .guard import WriteQueryError, assert_read_only, ensure_row_limit

# Neptune's openCypher HTTP timeout header (server-side query timeout, ms).
_TIMEOUT_HEADER = "x-neptune-query-timeout"
_SERVICE_NAME = "neptune-db"

# Engine error codes Neptune documents as safe to retry. Measured in this
# project's deploy test: a 4 GB writer under 4 concurrent agents returned
# MemoryLimitExceededException ("Operation terminated (out of memory)") on
# queries that are trivial for the data, and the agent burned extra tool calls
# working around errors a short backoff would have absorbed.
_RETRYABLE_CODES = (
    "MemoryLimitExceededException",
    "QueryLimitExceededException",
    "ThrottlingException",
    "ConcurrentModificationException",
    "InternalFailureException",
)
_MAX_ATTEMPTS = 4  # first try + 3 retries
logger = logging.getLogger(__name__)
_BACKOFF_S = 0.4


def _unwrap(value):
    """Flatten Neptune's node/relationship envelope into a plain property dict.

    Returning a whole node (``RETURN n``) yields
    ``{"~id":…, "~entityType":"node", "~labels":[…], "~properties":{…}}`` — the
    properties are NESTED. The Neo4j driver instead hands back something that
    behaves like the property mapping itself, so any caller written against Neo4j
    (``dict(props).get("name")``) silently reads ``""`` on Neptune. Flatten
    here, in the one place every tool's rows pass through, so tools never have to
    know which backend they are on.

    ``~id``/``~labels`` are preserved under the friendlier ``_element_id`` /
    ``_labels`` keys; the graph's own ``_id`` property (the identity convention
    the tools match on) is inside ``~properties`` and so survives as ``_id``.
    """
    if isinstance(value, dict):
        if "~properties" in value or "~entityType" in value:
            flat = dict(value.get("~properties") or {})
            if value.get("~id") is not None:
                flat.setdefault("_element_id", value["~id"])
            if value.get("~labels"):
                flat.setdefault("_labels", value["~labels"])
            if value.get("~type"):  # relationships carry ~type, not ~labels
                flat.setdefault("_type", value["~type"])
            return flat
        return {k: _unwrap(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_unwrap(v) for v in value]
    return value


def _tunnel_adapter(server_hostname: str):
    """requests adapter that keeps TLS SNI + hostname checks on *server_hostname*."""
    from requests.adapters import HTTPAdapter

    class _SNIAdapter(HTTPAdapter):
        def init_poolmanager(self, *args, **kwargs):
            kwargs["server_hostname"] = server_hostname
            kwargs["assert_hostname"] = server_hostname
            super().init_poolmanager(*args, **kwargs)

    return _SNIAdapter()


class NeptuneBackend(GraphBackend):
    def __init__(
        self,
        endpoint: str,
        *,
        port: int = 8182,
        use_ssl: bool = True,
        use_iam_auth: bool = True,
        region: str | None = None,
        tunnel: str | None = None,
    ):
        # Imported lazily so local/Neo4j-only installs need not carry these.
        import requests

        self._requests = requests
        self._use_iam_auth = use_iam_auth
        self._region = region
        scheme = "https" if use_ssl else "http"
        self._url = f"{scheme}://{endpoint}:{port}/openCypher"  # what is signed
        self._send_url = self._url  # where the request is sent
        self._host_header = f"{endpoint}:{port}"
        self._session = requests.Session()
        if tunnel:
            self._send_url = f"{scheme}://{tunnel}/openCypher"
            if use_ssl:
                self._session.mount(f"https://{tunnel}", _tunnel_adapter(endpoint))

        if use_iam_auth:
            import boto3

            boto_session = boto3.Session()
            self._credentials = boto_session.get_credentials()
            self._region = region or boto_session.region_name
            if self._credentials is None:
                raise RuntimeError(
                    "NEPTUNE_USE_IAM_AUTH is enabled but no AWS credentials were "
                    "found. Configure credentials or set NEPTUNE_USE_IAM_AUTH=false."
                )
        else:
            self._credentials = None

    def _sign(self, body: str, headers: dict) -> dict:
        """Attach SigV4 auth headers for the openCypher POST request."""
        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest

        aws_request = AWSRequest(method="POST", url=self._url, data=body, headers=headers)
        SigV4Auth(self._credentials, _SERVICE_NAME, self._region).add_auth(aws_request)
        return dict(aws_request.headers)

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

        # Neptune openCypher takes the query in a form-encoded body. Parameters
        # are JSON-encoded under the "parameters" field.
        import json as _json
        from urllib.parse import urlencode

        form = {"query": limited_query}
        if params:
            form["parameters"] = _json.dumps(params)
        body = urlencode(form)

        t0 = time.perf_counter()
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            headers = {
                "Content-Type": "application/x-www-form-urlencoded",
                _TIMEOUT_HEADER: str(int(timeout_s) * 1000),
            }
            if self._use_iam_auth:
                headers = self._sign(body, headers)  # re-signed per attempt (fresh X-Amz-Date)
            if self._send_url != self._url:
                headers["Host"] = self._host_header  # the name that was signed
            try:
                resp = self._session.post(self._send_url, data=body, headers=headers, timeout=timeout_s + 5)
            except Exception as e:  # network / timeout
                return QueryResult(
                    error=f"Neptune request failed: {e}",
                    elapsed_ms=(time.perf_counter() - t0) * 1000,
                    query_text=query,
                )
            if resp.status_code == 200:
                break
            retryable = resp.status_code in (429, 500, 503) and any(c in resp.text for c in _RETRYABLE_CODES)
            if not retryable or attempt == _MAX_ATTEMPTS:
                return QueryResult(
                    error=f"Neptune HTTP {resp.status_code}: {resp.text[:500]}",
                    elapsed_ms=(time.perf_counter() - t0) * 1000,
                    query_text=query,
                )
            code = next(c for c in _RETRYABLE_CODES if c in resp.text)
            logger.warning("Neptune %s (attempt %d/%d) — retrying with backoff", code, attempt, _MAX_ATTEMPTS)
            time.sleep(_BACKOFF_S * (2 ** (attempt - 1)) * (0.5 + random.random()))

        elapsed = (time.perf_counter() - t0) * 1000

        payload = resp.json()
        records_raw = payload.get("results", [])
        # ensure_row_limit over-fetched by one; trim it and flag real truncation.
        truncated = len(records_raw) > row_limit
        if truncated:
            records_raw = records_raw[:row_limit]
        records = [_unwrap(rec) for rec in records_raw]
        columns = list(records[0].keys()) if records else []
        return QueryResult(
            records=records,
            columns=columns,
            row_count=len(records),
            truncated=truncated,
            elapsed_ms=elapsed,
            query_text=query,
        )

    def health(self) -> bool:
        try:
            r = self.run_cypher("MATCH (n) RETURN n LIMIT 1", row_limit=1)
            return not r.error
        except Exception:
            return False

    def close(self) -> None:
        self._session.close()
