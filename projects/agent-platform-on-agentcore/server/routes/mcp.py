"""
MCP routes for inspecting registered MCP records: a live tools/list and a raw
tool call.

Both take a registry record id and resolve the endpoint server-side, so nothing
the caller sends decides what gets connected to or executed. There used to be
an inspector here that took a hand-written server config (stdio `command`/`args`
included) and ran it on the server; it was removed because that is arbitrary
command execution and SSRF with the server task role behind one admin session.
Do not add a route that accepts a server config back.

They could be opened to any user (that is what /api/mcp-apps/* does with the
same resolution), and are kept admin because they are an operator's inspection
surface — a raw tool call with hand-written arguments skips the model that would
normally decide them. Non-admins still see the descriptor's static tool list in
the registry panel.
"""
import logging
import traceback

from fastapi import APIRouter, Depends, HTTPException

from core.auth import AuthUser, require_admin
from mcp_core.errors import root_causes
from models.mcp import (
    MCPRecordToolCallRequest,
    MCPRecordToolsResponse,
    MCPToolCallResponse,
    MCPToolInfo,
)
from services.audit_service import audit
from services.mcp_apps_service import shared_relay

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/mcp", tags=["mcp"])


def _explain(cause: str) -> str:
    """Add the reason behind a 401/403 from an AgentCore endpoint.

    The platform signs these with SigV4 from the server's own credentials. Two
    different failures land here and they need different fixes, so don't assert
    one: (1) an AWS_IAM gateway rejects the SigV4 caller because the server task
    role is missing `bedrock-agentcore:InvokeGateway`; or (2) a CUSTOM_JWT gateway
    ignores the signature entirely and wants a bearer token issued for its
    authorizer, which the server has no way to mint. Without this note the reply
    is a bare "403 Forbidden" that reads like a broken deployment.
    """
    if "401" in cause or "403" in cause:
        # Explanation first: the raw cause carries an MDN link and a URL-encoded
        # ARN, so leading with it buries the one sentence that helps.
        return (
            "인증이 거부되었습니다. 서버가 SigV4로 서명해 호출했는데 거부됐습니다 — "
            "AWS_IAM 게이트웨이라면 서버 역할에 bedrock-agentcore:InvokeGateway 권한이 "
            "없는 것이고, CUSTOM_JWT 게이트웨이라면 서명 대신 발급된 bearer 토큰을 "
            f"요구하는데 이 화면에서는 발급할 수 없습니다.\n\n{cause}"
        )
    return cause


@router.get("/records/{record_id:path}/tools", response_model=MCPRecordToolsResponse)
def list_record_tools(record_id: str, _: AuthUser = Depends(require_admin)):
    """Live tools/list against a registered MCP record.

    Goes through the MCP Apps relay rather than MCPClientManager because that is
    the only session path that signs AgentCore endpoints with SigV4 — a gateway
    or MCP-protocol runtime record answers 403 without it, and most records here
    are exactly that. The endpoint comes from the record's descriptor, never from
    the request.
    """
    try:
        endpoint, tools = shared_relay().list_tools(record_id)
    except ValueError as exc:
        # No such record, or an MCP record with no endpoint URL registered.
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.error("Live tools/list failed for record %s: %s", record_id, exc)
        logger.error(traceback.format_exc())
        raise HTTPException(status_code=502, detail=_explain(root_causes(exc)))

    return MCPRecordToolsResponse(
        record_id=record_id,
        endpoint=endpoint,
        tools=[MCPToolInfo(**tool) for tool in tools],
    )


@router.post("/records/tools/call", response_model=MCPToolCallResponse)
def call_record_tool(
    request: MCPRecordToolCallRequest, user: AuthUser = Depends(require_admin)
):
    """Call one tool on a registered MCP record.

    There is no server_config, so nothing the caller sends decides what gets
    connected to or executed.

    Errors come back as a 200 with success=False — the UI renders a failed tool
    call as a result, not as a page-level failure.
    """
    # The call runs as this server, not as the admin: the ledger is the only
    # place that says who made it.
    audit(user, "mcp.tool_call", request.record_id, after={"tool": request.tool_name})
    try:
        result = shared_relay().call_tool(
            request.record_id, request.tool_name, request.arguments, user=user
        )
    except ValueError as exc:
        return MCPToolCallResponse(success=False, error=str(exc))
    except Exception as exc:
        logger.error(
            "Tool call %s failed on record %s: %s",
            request.tool_name,
            request.record_id,
            exc,
        )
        logger.error(traceback.format_exc())
        return MCPToolCallResponse(success=False, error=_explain(root_causes(exc)))

    return MCPToolCallResponse(success=True, result=result)
