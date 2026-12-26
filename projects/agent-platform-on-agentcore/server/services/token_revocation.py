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

from botocore.exceptions import ClientError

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
        key = self._key(sub)
        try:
            self._table.put_item(
                Item={**key, "not_before": cutoff},
                ConditionExpression="attribute_not_exists(not_before) OR not_before <= :cutoff",
                ExpressionAttributeValues={":cutoff": cutoff},
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
            # A newer revoke reached DynamoDB first.
            cutoff = int(self._table.get_item(Key=key, ConsistentRead=True)["Item"]["not_before"])
        return self._remember(sub, cutoff)

    def _remember(self, sub: str, cutoff: int) -> int:
        with self._lock:
            cutoff = max(cutoff, self._cache.get(sub, (0, 0))[1])
            self._cache[sub] = (self._clock(), cutoff)
        return cutoff

    def not_before(self, sub: str, *, fail_closed: bool = False) -> int:
        """Epoch seconds; a token issued at or before it is refused. 0 = none.

        `fail_closed` is for a token that names admin rights or a running turn: with
        the table down and no fresh answer, it raises instead of
        letting a demoted admin's old token through."""
        with self._lock:
            hit = self._cache.get(sub)
            if not fail_closed and hit and self._clock() - hit[0] < self._cache_seconds:
                return hit[1]
        try:
            item = self._table.get_item(Key=self._key(sub), ConsistentRead=True).get("Item") or {}
            cutoff = int(item.get("not_before") or 0)
        except Exception as exc:  # noqa: BLE001
            # A stale cache entry cannot establish that a privileged token still
            # has its rights. Ordinary requests may use their last known cutoff.
            logger.warning("Could not read the revocation cut-off for %s: %s", sub, exc)
            if fail_closed:
                raise RevocationUnavailable(sub) from exc
            with self._lock:
                return self._cache.get(sub, (0, 0))[1]
        return self._remember(sub, cutoff)

    def revoked(self, sub: str, issued_at: Optional[Any], *, fail_closed: bool = False) -> bool:
        cutoff = self.not_before(sub, fail_closed=fail_closed) if sub else 0
        if not cutoff:
            return False
        try:
            return int(issued_at) <= cutoff
        except (TypeError, ValueError):
            # A cut-off exists and the token cannot show it is newer.
            return True
