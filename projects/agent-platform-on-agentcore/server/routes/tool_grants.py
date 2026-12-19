"""A person's own side of personal tool grants: ask for one, see them, withdraw a request.

The admin side (list, approve, reject, revoke, direct grant) lives in routes/org.py
next to the rest of the Organization page; both share `service()` and `run()` here
so a service error maps to the same status wherever it surfaces.

Needs only a session: asking for access is not administration. 501 without the
teams table, like the Organization page, since a request could not be stored.
"""
import logging
from typing import Any, Callable, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from core.auth import AuthUser, current_user
from core.dependencies import audit_service, team_service, tool_grant_service
from models.tool_grant import ToolGrant
from services.gateway_tool_catalog import CatalogUnavailable
from services.tool_grant_service import GrantConflict, GrantInvalid, GrantNotFound

logger = logging.getLogger(__name__)

# Tests replace these.
_service_override = _audit_override = _configured_override = None


def service():
    return _service_override or tool_grant_service


def _audit():
    return _audit_override or audit_service


def _require_table() -> None:
    configured = team_service.configured if _configured_override is None else _configured_override
    if _service_override is None and not configured:
        raise HTTPException(status_code=501, detail="TEAMS_TABLE 이 설정되지 않아 권한 요청을 쓸 수 없습니다.")


def run(call: Callable[[], Any]) -> Any:
    """Run a service call, turning its rule errors into HTTP ones."""
    try:
        return call()
    except GrantInvalid as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except GrantConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except GrantNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except CatalogUnavailable as exc:
        raise HTTPException(status_code=502, detail=f"게이트웨이 툴 목록을 읽지 못했습니다: {exc}")


def audit_grant(actor: AuthUser, action: str, grant: ToolGrant, **fields: Any) -> None:
    """Called only after the service succeeded, so a refused call leaves no entry."""
    after: Dict[str, Any] = {k: v for k, v in fields.items() if v not in ("", None)}
    _audit().record(actor, action, f"{grant.sub}:{grant.tool}", after=after)


router = APIRouter(prefix="/api/tool-grants", tags=["tool-grants"],
                   dependencies=[Depends(current_user), Depends(_require_table)])


class GrantRequest(BaseModel):
    tool: str
    reason: str
    days: int
    thread_id: str = ""
    record_id: str = ""


@router.get("/mine")
def mine(user: AuthUser = Depends(current_user)) -> dict:
    return {"grants": [g.model_dump() for g in service().list_for(user.sub)]}


@router.post("/requests", response_model=ToolGrant, status_code=201)
def request_grant(body: GrantRequest, user: AuthUser = Depends(current_user)) -> ToolGrant:
    grant = run(lambda: service().request(user, body.tool, body.reason, body.days,
                                          thread_id=body.thread_id, record_id=body.record_id))
    audit_grant(user, "tool_grant.request", grant, days=body.days, reason=grant.reason)
    return grant


@router.delete("/requests/{tool}", status_code=204)
def cancel_request(tool: str, user: AuthUser = Depends(current_user)) -> None:
    run(lambda: service().cancel(user, tool))
