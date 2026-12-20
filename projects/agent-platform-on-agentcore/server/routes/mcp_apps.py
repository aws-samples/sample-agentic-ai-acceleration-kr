"""MCP Apps(SEP-1865) 릴레이 라우트.

`current_user`로 게이트한다 — 앱 안의 버튼 클릭은 채팅하는 사람의 것이고,
`routes/ui_actions.py`가 같은 이유로 그랬다.

이 라우트는 레지스트리 레코드에서만 엔드포인트를 얻으므로 일반 사용자에게 열 수 있다.
요청 본문의 설정으로 접속하는 경로(예전 MCP 인스펙터)는 임의 명령 실행이라 삭제됐다.
"""
import logging
import traceback

from fastapi import APIRouter, Depends, HTTPException

from core.auth import AuthUser, current_user
from mcp_core.app_session import UiResourcePayload  # noqa: F401  (테스트가 참조)
from mcp_core.errors import root_causes as _root_causes
from mcp_core.ui_meta import UI_URI_SCHEME
from models.mcp_apps import (
    McpAppRecordRequest,
    McpAppResourceReadRequest,
    McpAppResourceReadResponse,
    McpAppToolCallRequest,
    McpAppToolCallResponse,
    McpAppToolDescribeRequest,
    McpAppToolDescribeResponse,
)
from services.mcp_apps_service import McpAppsRelay, app_record_revision, shared_relay
from services.thread_service import ThreadForbidden, ThreadNotFound
from services.turn_pass_service import PassUnavailable
from mcp_core.app_session import _is_agentcore_gateway_url

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/mcp-apps", tags=["mcp-apps"])

def _relay() -> McpAppsRelay:
    return shared_relay()


def _authorize(record_id: str, user: AuthUser, revision: str):
    """The caller must be someone chat would have served this record to."""
    from core.dependencies import team_service  # lazy: avoids an import cycle

    try:
        detail = _relay().authorize(
            record_id, user, teams_enabled=bool(getattr(team_service, "enabled", False))
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        # Cannot tell whose record this is: refuse rather than relay.
        logger.error("MCP record 권한 확인 실패: %s", exc)
        raise HTTPException(status_code=502, detail="MCP 서버 정보를 확인할 수 없습니다.")

    if detail.status != "APPROVED":
        raise HTTPException(status_code=403, detail="승인되지 않은 MCP 서버입니다.")
    if app_record_revision(detail) != revision:
        raise HTTPException(status_code=409, detail="도구 실행 이후 MCP 서버 레코드가 변경되었습니다.")
    return detail


def _bound_records(request: McpAppRecordRequest, user: AuthUser):
    """Resolve both destinations from the server-stored call on the caller's thread."""
    from core.dependencies import thread_service

    try:
        thread = thread_service.require_owned(request.thread_id, user.sub, is_admin=user.is_admin)
    except ThreadForbidden as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ThreadNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    apps = (thread.values or {}).get("mcpApps") or []
    matches = [a for a in apps if isinstance(a, dict) and a.get("toolCallId") == request.tool_call_id
               and a.get("messageId") == request.message_id]
    if len(matches) != 1:
        raise HTTPException(status_code=409, detail="이 도구 호출의 앱 출처를 확인할 수 없습니다.")
    app = matches[0]
    if (app.get("recordId") != request.record_id or app.get("recordRevision") != request.record_revision
            or not app.get("executionRecordId") or not app.get("executionRevision")):
        raise HTTPException(status_code=409, detail="저장된 앱의 실행 출처와 일치하지 않습니다.")
    resource = _authorize(request.record_id, user, request.record_revision)
    target = app.get("gatewayTarget")
    if target:
        execution = _authorize(app["executionRecordId"], user, app["executionRevision"])
        gateway_url = _relay().resolve_endpoint(app["executionRecordId"], execution)
        resource_url = _relay().resolve_endpoint(request.record_id, resource)
        if (not _is_agentcore_gateway_url(gateway_url) or _is_agentcore_gateway_url(resource_url)
                or app.get("toolName") != f"{target}___{app.get('serverToolName')}"):
            raise HTTPException(status_code=409, detail="게이트웨이 도구 출처를 확인할 수 없습니다.")
        try:
            current = _relay().gateway_target_endpoint(gateway_url, target)
        except Exception as exc:
            logger.warning("Could not verify the gateway target", exc_info=True)
            raise HTTPException(status_code=502, detail="게이트웨이 타깃을 확인할 수 없습니다.") from exc
        if current != resource_url:
            raise HTTPException(status_code=409, detail="도구 실행 이후 게이트웨이 타깃이 변경되었습니다.")
    else:
        if (app["executionRecordId"] != request.record_id or app["executionRevision"] != request.record_revision
                or _is_agentcore_gateway_url(_relay().resolve_endpoint(request.record_id, resource))):
            raise HTTPException(status_code=409, detail="이 도구 호출의 실행 경로를 확인할 수 없습니다.")
        execution = resource
    return app, resource, execution


# 이 라우트들은 일부러 `def`(동기)다. `async def`가 아니다.
#
# 릴레이 메서드는 동기 워커 안에서 시간 제한이 있는 MCP 세션을 실행한다.
# `async def` 라우트는 이벤트 루프 스레드에서 실행되므로, 그 블로킹이 곧 이벤트 루프
# 정지다 — 그 시간 동안 서버 전체가 응답을 멈춘다(헬스 체크 포함). 실측으로 확인했다:
# 갓 배포된 런타임의 콜드 스타트로 tools/call 하나가 AgentCore에서 60초 걸리자, 그
# 호출이 루프를 잡았고 재시도가 쌓이면서 단일 워커 서버가 완전히 얼어붙었다.
#
# `def`로 두면 FastAPI가 이 핸들러를 스레드풀에서 돌린다. 느린 AgentCore invoke는
# MCP 세션의 전체 제한 시간에 도달하면 워커도 풀린다.
@router.post("/resources/read", response_model=McpAppResourceReadResponse)
def read_ui_resource(
    request: McpAppResourceReadRequest, user: AuthUser = Depends(current_user)
):
    """ui:// 리소스를 릴레이한다."""
    _, detail, _ = _bound_records(request, user)
    if not request.uri.startswith(UI_URI_SCHEME):
        # 임의 URL을 호스트가 가져오게 하면 안 된다.
        raise HTTPException(
            status_code=400, detail=f"{UI_URI_SCHEME} 스킴만 허용됩니다."
        )

    try:
        payload = _relay().read_ui_resource(request.record_id, request.uri, detail=detail)
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail="MCP 서버의 응답 시간이 초과되었습니다.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.error("resources/read 릴레이 실패: %s", exc)
        logger.error(traceback.format_exc())
        raise HTTPException(status_code=502, detail=_root_causes(exc))

    return McpAppResourceReadResponse(
        success=True,
        uri=payload.uri,
        mime_type=payload.mime_type,
        text=payload.text,
        ui_meta=payload.ui_meta,
    )


@router.post("/tools/call", response_model=McpAppToolCallResponse)
def call_app_tool(
    request: McpAppToolCallRequest, user: AuthUser = Depends(current_user)
):
    """앱 발신 tools/call. visibility에 "app"이 없으면 거부한다 (규격 MUST).

    검사와 호출이 한 MCP 세션 안에서 일어난다 — 따로 열면 세션이 두 번 생기고, 그
    사이에 서버가 visibility를 바꾸면 검사한 것과 호출한 것이 달라진다.
    """
    binding, _, execution = _bound_records(request, user)
    tool_name = request.tool_name
    target = binding.get("gatewayTarget")
    if target:
        prefix = target + "___"
        if "___" in tool_name:
            if not tool_name.startswith(prefix):
                raise HTTPException(status_code=403, detail="다른 게이트웨이 타깃의 도구를 호출할 수 없습니다.")
        else:
            tool_name = prefix + tool_name

    try:
        result = _relay().call_app_tool_checked(
            binding["executionRecordId"], tool_name, request.arguments, user=user, detail=execution,
            require_pass=bool(target),
        )
    except PassUnavailable as exc:
        raise HTTPException(status_code=503, detail="사용자 게이트웨이 통행증을 발급할 수 없습니다.") from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail="MCP 서버의 응답 시간이 초과되었습니다.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.error("tools/call 릴레이 실패: %s", exc)
        logger.error(traceback.format_exc())
        raise HTTPException(status_code=502, detail=_root_causes(exc))

    return McpAppToolCallResponse(success=True, result=result)


@router.post("/tools/describe", response_model=McpAppToolDescribeResponse)
def describe_app_tool(
    request: McpAppToolDescribeRequest, user: AuthUser = Depends(current_user)
):
    """앱을 띄운 툴의 정의를 돌려준다 — 호스트가 `hostContext.toolInfo` 로 View 에 넘긴다.

    visibility 를 보지 않는다: 이 툴은 모델이 이미 호출해 앱을 띄운 진입점이고, 정의를
    읽는 것은 호출이 아니다. 호출은 여전히 /tools/call 의 검사를 거친다.
    """
    _, detail, _ = _bound_records(request, user)
    try:
        tool = _relay().describe_tool(request.record_id, request.tool_name, detail=detail)
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail="MCP 서버의 응답 시간이 초과되었습니다.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.error("tools/describe 릴레이 실패: %s", exc)
        logger.error(traceback.format_exc())
        raise HTTPException(status_code=502, detail=_root_causes(exc))

    return McpAppToolDescribeResponse(success=True, tool=tool)
