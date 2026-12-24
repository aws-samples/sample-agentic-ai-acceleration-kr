"""The gateway's tool names, cached.

Listing them takes a paginated control-plane walk plus an MCP round trip, so the
turn path cannot afford one per call. The cache serves the last good list when a
refresh fails: the names only decide which tools exist, and a stale list is
better than refusing every turn. With no good list yet there is nothing honest
to serve, so `CatalogUnavailable` is raised and the caller decides (fail closed).
"""
import logging
import threading
import time
from typing import Callable, List, Optional

logger = logging.getLogger(__name__)


class CatalogUnavailable(RuntimeError):
    """The gateway's tools could not be listed and no earlier list exists."""


class GatewayToolCatalog:
    def __init__(self, fetch: Callable[[], List[str]], clock: Callable[[], float] = time.monotonic,
                 ttl_seconds: float = 300):
        self._fetch = fetch
        self._clock = clock
        self._ttl = ttl_seconds
        self._names: Optional[List[str]] = None
        self._loaded_at = 0.0
        self._lock = threading.Lock()

    def names(self, fresh: bool = False) -> List[str]:
        with self._lock:
            if fresh or self._names is None or self._clock() - self._loaded_at >= self._ttl:
                try:
                    self._names = list(self._fetch())
                    self._loaded_at = self._clock()
                except Exception as exc:
                    if self._names is None:
                        raise CatalogUnavailable(str(exc)) from exc
                    logger.warning("gateway tool list refresh failed, serving the last good one: %s", exc)
            return list(self._names)

    def known(self, tool: str) -> bool:
        return tool in self.names()
