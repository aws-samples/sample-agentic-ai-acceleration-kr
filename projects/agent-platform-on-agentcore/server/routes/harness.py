"""AgentCore Managed Agent Harness routes."""
import logging
import traceback

from botocore.exceptions import ClientError
from fastapi import APIRouter, Depends, HTTPException

from core.auth import AuthUser, current_user, require_admin
from core.aws_errors import client_error_http
from models.harness import (
    ComposeHarnessRequest,
    ComposeHarnessResponse,
    HarnessSummary,
    UpdateHarnessRequest,
)
from models.llm_endpoint import CreateLlmEndpointRequest, LlmEndpoint
from routes.edit_ledger import begin_edit, fail_edit
from services.harness_service import HarnessNotConfigured, HarnessService
from services.llm_endpoint_service import LlmEndpointNotFound
from services import review_access
from services.registry_service import RegistryNotConfigured, registry_enabled
from services.audit_service import audit

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/harnesses", tags=["harness"])


_service = HarnessService()

from core.dependencies import team_service, tool_approval_service  # noqa: E402 — after the singleton, like routes/registry.py

_service.teams = team_service
_service.tool_approval = tool_approval_service


def _readable_gateways(user: AuthUser) -> list:
    """Gateways the caller may attach by ARN: their readable knowledge bases'."""
    from core.dependencies import knowledge_service  # lazy: optional feature

    try:
        return [kb.gateway_arn for kb in knowledge_service.list_visible(user) if kb.gateway_arn]
    except Exception as exc:  # noqa: BLE001 — unconfigured or unreadable: offer nothing
        logger.warning("Could not list knowledge bases for a compose check: %s", exc)
        return []


_service.allowed_gateway_arns = _readable_gateways


def _composition(req) -> dict:
    """What an agent was composed from, for the ledger. The prompt itself is not
    stored — only that one was set, and how long it is."""
    body = req.model_dump(exclude_none=True)
    prompt = body.pop("system_prompt", None)
    if prompt is not None:
        body["system_prompt_chars"] = len(prompt)
    return body


def _harness() -> HarnessService:
    return _service


def _fail(exc: Exception) -> None:
    if isinstance(exc, (HarnessNotConfigured, RegistryNotConfigured)):
        raise HTTPException(status_code=503, detail=str(exc))
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, ClientError):
        raise client_error_http(exc)
    logger.error("Harness route error: %s", exc)
    logger.error(traceback.format_exc())
    raise HTTPException(status_code=500, detail=str(exc))


@router.get("/catalog")
def get_catalog(user: AuthUser = Depends(current_user)):
    try:
        return _harness().catalog(caller=user)
    except Exception as exc:
        _fail(exc)


# ── LLM endpoints ──────────────────────────────────────────────────────────
# Declared before `/{harness_id}`, which would otherwise match the path.


@router.get("/llm-endpoints")
def list_llm_endpoints(_: AuthUser = Depends(current_user)):
    try:
        return {"endpoints": _harness().llm_endpoints.list(fresh=True)}
    except Exception as exc:
        _fail(exc)


@router.post("/llm-endpoints", response_model=LlmEndpoint)
def create_llm_endpoint(req: CreateLlmEndpointRequest, user: AuthUser = Depends(require_admin)):
    """Admin-only: the endpoint decides where a harness sends the stored key,
    and which model answers people using it."""
    try:
        endpoint = _harness().llm_endpoints.create(req)
    except Exception as exc:
        _fail(exc)
    # The key itself never reaches the ledger.
    audit(user, "llm_endpoint.create", endpoint.name, after=endpoint.model_dump(exclude={"created_at"}))
    return endpoint


@router.delete("/llm-endpoints/{name}")
def delete_llm_endpoint(name: str, user: AuthUser = Depends(require_admin)):
    """Refused while a harness still calls it: deleting the key would fail
    every turn of that agent at its first model call."""
    service = _harness()
    try:
        users = [
            h.harness_name
            for h in service.list_harnesses(with_tools=True)
            if h.model_endpoint == name
        ]
        if users:
            raise HTTPException(
                status_code=409,
                detail="이 엔드포인트를 쓰는 하네스가 있습니다: " + ", ".join(sorted(users)),
            )
        service.llm_endpoints.delete(name)
    except HTTPException:
        raise
    except LlmEndpointNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        _fail(exc)
    audit(user, "llm_endpoint.delete", name)
    return {"deleted": name}


def _shown(harnesses: list, user: AuthUser) -> list:
    """Without its prompt and tools, a harness no approved record points at."""
    if user is None or user.is_admin or not registry_enabled():
        return harnesses
    readable = review_access.readable_deployments(_harness().registry, user)
    return [h if {h.harness_arn, h.runtime_arn} & readable else review_access.harness_card(h) for h in harnesses]


@router.get("")
def list_harnesses(user: AuthUser = Depends(current_user)):
    """The harnesses the caller's teams (or nobody's) own; all of them for an admin."""
    try:
        harnesses = _shown(_harness().visible_harnesses(_harness().list_harnesses(), user), user)
        return {"harnesses": harnesses, "count": len(harnesses)}
    except Exception as exc:
        _fail(exc)


@router.get("/{harness_id}", response_model=HarnessSummary)
def get_harness(harness_id: str, user: AuthUser = Depends(current_user)):
    try:
        summary = _harness().get_harness(harness_id)
    except Exception as exc:
        _fail(exc)
    if not _harness().visible_to(summary, user):
        # 404, not 403: the list does not show another team's harness either,
        # and a 403 would confirm an id the caller only guessed.
        raise HTTPException(status_code=404, detail=f"Harness not found: {harness_id}")
    return _shown([summary], user)[0]


@router.post("", response_model=ComposeHarnessResponse)
def compose_harness(
    req: ComposeHarnessRequest, user: AuthUser = Depends(current_user)
):
    """Composing an agent is open to any signed-in user; deleting one is not.

    Registry publication runs server-side under this process's own credentials
    (`_spawn_registration`), so a non-admin's create still completes end to end
    without `POST /api/registry/sync`, which stays admin-only because it writes
    records for every unregistered runtime in the account, not just this one.

    The team (and so the execution role) is decided server-side from the
    caller's groups; see HarnessService.resolve_team.
    """
    try:
        response = _harness().compose_and_register(req, caller=user)
    except Exception as exc:
        _fail(exc)
    audit(user, "agent.compose", response.harness.harness_id, after=_composition(req))
    return response


@router.put("/{harness_id}", response_model=HarnessSummary)
def update_harness(
    harness_id: str,
    req: UpdateHarnessRequest,
    user: AuthUser = Depends(require_admin),
):
    """Edit in place. Admin-only, like delete and for the same reason: harnesses
    carry no owner, so any caller could rewrite anyone's system prompt or tool
    set — and unlike compose, that changes an agent other people already use.
    The harness ARN does not change, so the registry record
    bound to it stays valid; AgentCore versions the definition and moves the
    DEFAULT endpoint once the new version is READY (about two minutes,
    measured). The response is the UPDATING summary; the client polls GET.
    """
    # The second-approver rule for the record that points here reads this entry.
    op = begin_edit(user, "agent.update", harness_id)
    try:
        updated = _harness().update_harness(harness_id, req)
    except Exception as exc:
        # Only a refused request surely changed nothing. AWS may have taken the
        # update and a later step failed, so any other failure still counts.
        refused = isinstance(exc, (ValueError, HarnessNotConfigured))
        fail_edit(user, "agent.update", harness_id, op if refused else None, exc)
        _fail(exc)
    # What changed behind an ARN people already chat with, and who changed it.
    audit(user, "agent.update", harness_id, after=_composition(req))
    return updated


@router.delete("/{harness_id}")
def delete_harness(harness_id: str, user: AuthUser = Depends(require_admin)):
    """Admin-only: harnesses carry no owner, so any caller could delete anyone's."""
    try:
        deprecated = _harness().delete_harness(harness_id)
    except Exception as exc:
        _fail(exc)
    audit(user, "agent.delete", harness_id, after={"deprecated_records": deprecated})
    return {"deleted": harness_id, "deprecated_records": deprecated}
