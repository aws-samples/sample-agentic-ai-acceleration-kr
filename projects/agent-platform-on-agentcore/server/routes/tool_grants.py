"""A person's own side of personal tool grants: ask for one, see them, withdraw a request.

The admin side (list, approve, reject, revoke, direct grant) lives in routes/org.py
next to the rest of the Organization page; both share `service()` and `run()` here
so a service error maps to the same status wherever it surfaces.

Needs only a session: asking for access is not administration. 501 without the
teams table, like the Organization page, since a request could not be stored.
"""
import logging
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from core.auth import AuthUser, current_user
from core.dependencies import (
    audit_service, gateway_tool_catalog, streaming_service, team_service, tool_grant_service, turn_pass_service,
)
from models.tool_grant import ToolGrant
from services.agent_access import AgentTargetMismatch, bind_execution
from services.gateway_tool_catalog import CatalogUnavailable
from services.streaming_service import turn_principal
from services.tool_access import decide, role_may
from services.tool_attribute_service import ToolAttributesUnavailable
from services.tool_grant_service import GrantConflict, GrantInvalid, GrantNotFound
from services.turn_pass_service import role_name

logger = logging.getLogger(__name__)

# Tests replace these.
_service_override = _audit_override = _configured_override = _access_override = None
# The clock for the agent cache below; tests advance it.
_clock: Callable[[], float] = time.monotonic
AGENT_CACHE_SECONDS = 60
# (record id, harness arn, runtime arn, qualifier) -> (cached at, role name, attached gateway ids).
# Holds only which agent a record is, never a person's decisions: reading a
# harness is a control-plane call, but a grant must show the moment it is made.
_agents: Dict[Tuple[str, str, str, str], Tuple[float, str, List[str]]] = {}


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
def cancel_request(tool: str, request_id: str, version: int, user: AuthUser = Depends(current_user)) -> None:
    run(lambda: service().cancel(user, tool, expected=(request_id, version)))


class _LiveAccess:
    """What the endpoint needs from the running platform; tests replace it."""

    passes = turn_pass_service
    catalog = gateway_tool_catalog

    def bind(self, config: Dict[str, Any], user: AuthUser) -> Dict[str, Any]:
        """The same record resolution and visibility check a chat turn on this record gets."""
        bound, _ = bind_execution(
            config, registry_service=streaming_service.registry_service,
            default_client=streaming_service.agentcore_client, caller=user,
            team_service=getattr(streaming_service, "team_service", None),
        )
        return bound

    def principal(self, config: Dict[str, Any]) -> Tuple[Dict[str, str], str, List[str]]:
        return turn_principal(streaming_service._get_agent_client(config), config)


def _agent_of(access: Any, config: Dict[str, Any]) -> Tuple[str, List[str]]:
    key = (config["registry_record_id"], config.get("harness_arn") or "", config.get("agent_runtime_arn") or "",
           config.get("qualifier") or "")
    now = _clock()
    hit = _agents.get(key)
    if hit and now - hit[0] < AGENT_CACHE_SECONDS:
        return hit[1], list(hit[2])
    _, role, attached = access.principal(config)
    _agents[key] = (now, role_name(role), list(attached))
    return _agents[key][1], list(attached)


@router.get("/access")
def access(record_id: str = Query(..., min_length=1), user: AuthUser = Depends(current_user)) -> dict:
    """Which managed-gateway tools this person may use on an agent, and why.

    Computed by the same functions that fill the turn pass, then capped by what
    the agent's role may call at all. Display only: the pass and the gate decide.
    """
    live = _access_override or _LiveAccess()
    try:
        config = live.bind({"registry_record_id": record_id}, user)
    except AgentTargetMismatch:
        raise HTTPException(status_code=404, detail="에이전트를 찾을 수 없습니다.")
    passes = live.passes
    unavailable = {"available": False}
    if passes.mode == "off" or not passes.managed_gateway:
        return unavailable
    if passes.policy_engine and not passes.platform_roles:
        # The platform roles' ceiling is unknown: do not claim every tool is beyond it.
        return unavailable
    try:
        role, attached = _agent_of(live, config)
        inputs = passes.access_inputs(user)
        rights = passes.rights(user, attached, principal_role=role)
        if passes.managed_gateway not in rights.gateways:
            return unavailable
        tools = live.catalog.names()
    except (ToolAttributesUnavailable, CatalogUnavailable):
        return unavailable
    except Exception as exc:  # noqa: BLE001 - a view, not a gate
        logger.warning("Could not work out the tool access on %s: %s", record_id, exc)
        return unavailable

    pending: Dict[str, ToolGrant] = {}
    try:
        pending = {g.tool: g for g in service().list_for(user.sub) if g.status == "requested"}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not read the tool requests of %s: %s", user.sub, exc)

    out: List[Dict[str, Any]] = []
    for tool, d in sorted(decide(user, role, tools, inputs).items()):
        allowed, basis, reason = d.allowed, d.basis, d.reason
        if not role_may(inputs, role, tool):
            allowed, basis, reason = False, "", "agent_role"
        requestable = (not allowed and reason != "agent_role" and not user.is_admin
                       and tool not in inputs.conditioned and tool not in inputs.shared)
        out.append({
            "tool": tool, "write": d.write, "allowed": allowed, "basis": basis, "reason": reason,
            "team": d.team if allowed else "", "expires_at": d.expires_at if allowed else None,
            "requestable": requestable,
            "request": {"status": "requested", "requested_at": pending[tool].requested_at,
                        "request_id": pending[tool].request_id, "version": pending[tool].version} if tool in pending else None,
        })
    return {"available": True, "mode": passes.mode, "allowed": sum(1 for t in out if t["allowed"]),
            "total": len(out), "tools": out}
