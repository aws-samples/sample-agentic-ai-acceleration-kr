"""
MCP-related Pydantic models for API requests and responses
"""
from pydantic import BaseModel
from typing import Dict, Any, Optional, List


class MCPToolInfo(BaseModel):
    """Information about an MCP tool"""
    name: str
    description: Optional[str] = None
    input_schema: Optional[Dict[str, Any]] = None
    # MCP Apps(_meta.ui.resourceUri)가 여기로 흐른다. 이 필드가 없어서 UI 메타가
    # 조용히 유실됐고 앱이 렌더링되지 않았다.
    meta: Optional[Dict[str, Any]] = None


class MCPToolCallResponse(BaseModel):
    """Response model for MCP tool call"""
    success: bool
    result: Optional[Any] = None
    error: Optional[str] = None


class MCPRecordToolsResponse(BaseModel):
    """Tools served by a registered MCP record.

    `endpoint` is echoed so an admin can see which server answered; the caller
    never supplies it, since the record id is the only input (see routes/mcp.py
    for why that matters and why the route is still admin-gated).
    """
    record_id: str
    endpoint: str
    tools: List[MCPToolInfo] = []


class MCPRecordToolCallRequest(BaseModel):
    """Call a tool on a registered MCP record. No server_config, by design."""
    record_id: str
    tool_name: str
    arguments: Dict[str, Any] = {}
