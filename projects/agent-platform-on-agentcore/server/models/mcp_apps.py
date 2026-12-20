"""MCP Apps 릴레이 요청/응답 모델.

여기에 `server_config`가 없는 것이 의도다. 브라우저가 보낸 설정으로 접속하면 임의
명령 실행·SSRF가 열린다(그래서 MCP 인스펙터를 삭제했다). 앱 발신 호출은 일반 사용자가
발생시키므로, 엔드포인트는 레지스트리 record_id로만 지정한다.
"""
from typing import Any, Dict, Optional

from pydantic import BaseModel


class McpAppRecordRequest(BaseModel):
    thread_id: str
    tool_call_id: str
    message_id: Optional[str] = None
    record_id: str
    record_revision: str


class McpAppResourceReadRequest(McpAppRecordRequest):
    uri: str


class McpAppResourceReadResponse(BaseModel):
    success: bool
    uri: Optional[str] = None
    mime_type: Optional[str] = None
    text: Optional[str] = None
    ui_meta: Dict[str, Any] = {}
    error: Optional[str] = None


class McpAppToolCallRequest(McpAppRecordRequest):
    tool_name: str
    arguments: Dict[str, Any] = {}


class McpAppToolCallResponse(BaseModel):
    success: bool
    result: Optional[Any] = None
    error: Optional[str] = None


class McpAppToolDescribeRequest(McpAppRecordRequest):
    tool_name: str


class McpAppToolDescribeResponse(BaseModel):
    success: bool
    tool: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
