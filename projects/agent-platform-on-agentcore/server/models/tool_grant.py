"""A time-limited right for one person to call one write / team-only gateway tool."""
from typing import Optional

from pydantic import BaseModel

GRANT_STATUSES = ("requested", "active", "rejected", "revoked")


class ToolGrant(BaseModel):
    sub: str
    tool: str
    request_id: str = ""  # Empty and version zero identify pre-versioning rows.
    version: int = 0
    # requested -> active | rejected; active -> revoked (or simply expires).
    status: str
    reason: str
    requested_by: str = ""
    requested_at: str = ""
    requested_days: Optional[int] = None
    decided_by: str = ""
    decided_at: str = ""
    decision_note: str = ""
    # Epoch seconds. Only an approved / direct grant has one.
    expires_at: Optional[int] = None
    # Chat the request came from, so the admin can read the context.
    thread_id: str = ""
    record_id: str = ""
    # DynamoDB TTL attribute (epoch seconds). Deliberately not `expires_at`: a
    # grant must stay readable for a while after it stops being valid.
    purge_at: Optional[int] = None

    def is_active(self, now: int) -> bool:
        """Valid while `expires_at > now`: at the expiry instant it is already off."""
        return self.status == "active" and self.expires_at is not None and self.expires_at > now
