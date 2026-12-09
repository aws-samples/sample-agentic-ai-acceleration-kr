"""Access tokens issued before someone lost standing stop working at once.

A Cognito access token is verified offline: signature, issuer, expiry. So a
user an admin disabled, deleted, demoted or took out of a team kept every
right the token named until it expired — up to an hour. This keeps one
"not before" time per person in the users table; `core.auth` refuses a token
whose `iat` is not after it. The person signs in again (or their refresh
token mints a new access token) and gets the rights they have now.

Key: `pk = "revoked#<sub>"`, with no `sub`/`provider` attribute, so the
directory scans over the same table (UserRepository.labels / list_all) skip it.
"""
import logging
import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

# How long one task trusts its last read. A revocation written through another
# task takes effect here within this window.
CACHE_SECONDS = 15.0


class RevocationUnavailable(Exception):
    """The cut-off for a privileged token could not be read."""


class TokenRevocations:
    def __init__(self, table: Any, *, cache_seconds: float = CACHE_SECONDS,
                 clock: Callable[[], float] = time.monotonic,
                 now: Callable[[], float] = time.time):
        self._table = table
        self._cache_seconds, self._clock, self._now = cache_seconds, clock, now
        self._cache: Dict[str, Tuple[float, int]] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _key(sub: str) -> Dict[str, str]:
        return {"pk": f"revoked#{sub}"}

    def revoke(self, sub: str) -> int:
        """Refuse every token this person holds now. Returns the cut-off."""
        cutoff = int(self._now())
        self._table.put_item(Item={**self._key(sub), "not_before": cutoff})
        with self._lock:
            self._cache[sub] = (self._clock(), cutoff)
        return cutoff

    def not_before(self, sub: str, *, fail_closed: bool = False) -> int:
        """Epoch seconds; a token issued at or before it is refused. 0 = none.

        `fail_closed` is for a token that names admin rights: with the table
        down and no earlier answer for this person, it raises instead of
        letting a demoted admin's old token through."""
        with self._lock:
            hit = self._cache.get(sub)
            if hit and self._clock() - hit[0] < self._cache_seconds:
                return hit[1]
        try:
            item = self._table.get_item(Key=self._key(sub), ConsistentRead=True).get("Item") or {}
            cutoff = int(item.get("not_before") or 0)
        except Exception as exc:  # noqa: BLE001
            # The table is down: keep the last answer for this person if there
            # is one. With none, an ordinary token's own checks are all there is
            # — the same store backs every other request, so refusing here would
            # only turn its outage into a second one. A token that names admin
            # rights is refused instead (`fail_closed`).
            logger.warning("Could not read the revocation cut-off for %s: %s", sub, exc)
            if hit:
                return hit[1]
            if fail_closed:
                raise RevocationUnavailable(sub) from exc
            return 0
        with self._lock:
            self._cache[sub] = (self._clock(), cutoff)
        return cutoff

    def revoked(self, sub: str, issued_at: Optional[Any], *, fail_closed: bool = False) -> bool:
        cutoff = self.not_before(sub, fail_closed=fail_closed) if sub else 0
        if not cutoff:
            return False
        try:
            return int(issued_at) <= cutoff
        except (TypeError, ValueError):
            # A cut-off exists and the token cannot show it is newer.
            return True
