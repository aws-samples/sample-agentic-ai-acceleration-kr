"""Who changed what waits for approval, written before the change is made."""
from typing import Optional

from fastapi import HTTPException

from core import config as cfg
from core.auth import AuthUser
from services.audit_service import audit


def begin_edit(user: AuthUser, action: str, record_id: str) -> Optional[str]:
    """Write who is about to change a record or a harness, before the change, and return the
    entry's id.

    The second-approver rule reads the editor from the ledger. Written after the
    change and best effort, a write that failed would leave an edit with no
    editor, and that editor free to approve it. So it goes first, and an edit
    that cannot be recorded does not happen (503). A change that then fails is
    marked with `fail_edit`, so it does not count against the person. With
    self-approval allowed the rule is off and nothing is required here.
    """
    if cfg.REGISTRY_ALLOW_SELF_APPROVAL:
        return None
    from core.dependencies import audit_service

    try:
        entry = audit_service.record(user, action, record_key(record_id), result="started")
    except Exception:  # noqa: BLE001
        entry = None
    if not entry:
        raise HTTPException(
            status_code=503,
            detail="감사 기록을 쓸 수 없어 수정할 수 없습니다. 잠시 후 다시 시도해 주세요.",
        )
    return str(entry["id"])


def fail_edit(user: AuthUser, action: str, record_id: str, op: Optional[str], exc: Exception) -> None:
    audit(user, action, record_key(record_id), result="error", after={"op": op}, message=str(exc)[:300])


def record_key(record_id: str) -> str:
    """One name per record in the audit ledger. The routes take a bare id or the
    record's ARN for the same record; written as sent, an edit made under one
    form would not be found by an approval made under the other."""
    return record_id.rsplit("/", 1)[-1] if record_id.startswith("arn:") else record_id
