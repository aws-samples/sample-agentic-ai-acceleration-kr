"""Who is this tool call for, and may it run? The decisions of the identity gate.

Every Gateway tool call arrives under an agent's role, which says nothing about
the person in the chat. The platform server writes a short-lived pass for each
running turn (session → person, what that person may reach) and the gate reads it
here. Nothing in this file touches AWS: it turns a Gateway interceptor request
and a pass row into a reason code, a response and a log line.

Standard library only: the same file ships in the gate Lambda and in the
built-in tools interceptor.
"""
import hashlib
import hmac
from typing import Any, Dict, NamedTuple, Optional
from urllib.parse import unquote

SESSION_HEADER = "x-agent-session-scope"
PASS_HEADER = "x-platform-pass"

# Reason code → the one sentence the model and the person read.
REASONS: Dict[str, str] = {
    "no_pass": "이 호출이 어느 대화에서 왔는지 확인할 수 없습니다.",
    "expired": "대화의 사용자 확인이 만료되었습니다.",
    "bad_key": "대화의 사용자 확인 정보가 일치하지 않습니다.",
    "wrong_caller": "이 대화의 에이전트가 아닌 곳에서 온 호출입니다.",
    "gateway_not_allowed": "이 사용자는 이 게이트웨이의 도구를 사용할 권한이 없습니다.",
    "tool_not_allowed": "이 사용자의 팀에 허용되지 않은 도구입니다.",
    "grant_required": "상태를 바꾸는 도구라 승인된 권한이 필요합니다. 채팅의 도구 목록에서 권한을 요청할 수 있습니다.",
    "error": "사용자를 확인하는 중 문제가 생겨 도구를 실행하지 않았습니다.",
}


class MalformedCall(Exception):
    """The body cannot be read as one MCP request, so nobody can say which tool
    it would run."""


class Caller(NamedTuple):
    role_name: str
    session_id: str
    pass_key: str
    harness_id: str
    gateway_id: str


def parse_baggage(value: Optional[str]) -> Dict[str, str]:
    """W3C baggage (`k=v,k2=v2;prop`) as a dict. Tolerant: a harness call must
    not be refused over spacing or encoding. The first value of a key wins, so a
    later entry cannot replace the one AgentCore put first."""
    out: Dict[str, str] = {}
    for member in (value or "").split(","):
        entry = member.split(";", 1)[0]
        if "=" not in entry:
            continue
        key, raw = entry.split("=", 1)
        key = key.strip()
        if key and key not in out:
            out[key] = unquote(raw.strip())
    return out


def _header(headers: Any, name: str) -> str:
    if not isinstance(headers, dict):
        return ""
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == name and isinstance(value, str):
            return value.strip()
    return ""


def role_name_of(arn: Any, function_arn: str) -> str:
    """The caller's role name in the interceptor's own account and partition.

    `arn:aws:iam::<acct>:role/<path>/<name>` names the role last;
    `arn:aws:sts::<acct>:assumed-role/<name>/<session>` names it before the
    session, which the caller chooses and must never be compared. A user, the
    root account or a bare name is no role.
    """
    if not isinstance(arn, str):
        return ""
    parts = arn.split(":", 5)
    local = function_arn.split(":", 5)
    if len(parts) != 6 or len(local) != 6 or local[2] != "lambda":
        return ""
    if parts[0] != "arn" or parts[1] != local[1] or not local[4] or parts[4] != local[4]:
        return ""
    service, resource = parts[2], parts[5]
    if service == "iam" and resource.startswith("role/"):
        return resource.rsplit("/", 1)[-1]
    if service == "sts" and resource.startswith("assumed-role/"):
        pieces = resource.split("/")
        return pieces[1] if len(pieces) == 3 else ""
    return ""


def session_of(headers: Any, baggage: Optional[Dict[str, str]] = None) -> str:
    if baggage is None:
        baggage = parse_baggage(_header(headers, "baggage"))
    return _header(headers, SESSION_HEADER) or baggage.get("session.id", "")


def caller_of(gateway_request: Dict[str, Any], function_arn: str) -> Caller:
    """What the request says about itself. Missing values are ""."""
    headers = gateway_request.get("headers")
    baggage = parse_baggage(_header(headers, "baggage"))
    identity = ((gateway_request.get("context") or {}).get("identity") or {})
    arn = identity.get("awsPrincipalArn") or ""
    return Caller(
        # The name, not the ARN: team roles live under a path, and a role name
        # is unique in the account either way.
        role_name=role_name_of(arn, function_arn),
        session_id=session_of(headers, baggage),
        pass_key=_header(headers, PASS_HEADER) or baggage.get("platform.pass", ""),
        harness_id=baggage.get("harness.id", ""),
        gateway_id=_header(headers, "host").split(".", 1)[0],
    )


def key_hash(pass_key: str) -> str:
    return hashlib.sha256(pass_key.encode("utf-8")).hexdigest()


def tool_call(gateway_request: Dict[str, Any]) -> Optional[str]:
    """The tool a `tools/call` names, or None for any other MCP message."""
    body = gateway_request.get("body")
    if body is None:
        method = gateway_request.get("httpMethod")
        if isinstance(method, str) and method.upper() in ("GET", "DELETE", "HEAD", "OPTIONS"):
            return None
        # A POST carries a message; one this function cannot see is not waved through.
        raise MalformedCall("no body")
    if not isinstance(body, dict):
        # A string or a JSON-RPC batch: it may hold a call this function cannot see.
        raise MalformedCall("body is not one JSON-RPC message")
    if body.get("method") != "tools/call":
        return None
    params = body.get("params")
    name = params.get("name") if isinstance(params, dict) else None
    if not isinstance(name, str) or not name:
        raise MalformedCall("tools/call without a tool name")
    return name


def judge(row: Optional[Dict[str, Any]], caller: Caller, tool_name: str, now: int) -> str:
    """"" when the call may run, else the reason code. Order matters: each check
    assumes the ones before it held."""
    if not caller.session_id or not row:
        return "no_pass"
    if now >= int(row.get("expires_at") or 0):
        return "expired"
    stored = row.get("key_hash") or ""
    if not caller.pass_key or not hmac.compare_digest(str(stored), key_hash(caller.pass_key)):
        return "bad_key"
    agent = row.get("agent") or {}
    if not caller.role_name or caller.role_name != row.get("principal_role"):
        return "wrong_caller"
    if agent.get("kind") == "harness" and not caller.harness_id:
        return "wrong_caller"
    if caller.harness_id and caller.harness_id != agent.get("id"):
        return "wrong_caller"
    if caller.gateway_id not in (row.get("gateways") or []):
        return "gateway_not_allowed"
    grants = row.get("tool_grants")
    if not isinstance(grants, dict):
        # A legacy pass has no explicit grants. Its next renewal upgrades it.
        return "tool_not_allowed"
    if caller.gateway_id in grants:
        allowed = grants[caller.gateway_id]
        if not isinstance(allowed, list) or tool_name not in allowed:
            # Older servers write no `grant_required`; a non-list value is
            # treated the same, so those passes keep the plain reason.
            needs_grant = row.get("grant_required")
            if isinstance(needs_grant, list) and tool_name in needs_grant:
                return "grant_required"
            return "tool_not_allowed"
    elif tool_name in (row.get("denied_tools") or []):
        return "tool_not_allowed"
    return ""


def deny_response(gateway_request: Dict[str, Any], code: str) -> Dict[str, Any]:
    """A tool error in place of the call: the target and the policy engine are
    never reached."""
    body = gateway_request.get("body")
    request_id = body.get("id") if isinstance(body, dict) else None
    text = f"[identity-gate:{code}] 권한 확인: {REASONS.get(code, REASONS['error'])}"
    return {
        "interceptorOutputVersion": "1.0",
        "mcp": {
            "transformedGatewayResponse": {
                "statusCode": 200,
                "body": {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": {"isError": True, "content": [{"type": "text", "text": text}]},
                },
            }
        },
    }


def pass_response(gateway_request: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "interceptorOutputVersion": "1.0",
        "mcp": {"transformedGatewayRequest": {"body": gateway_request.get("body")}},
    }


def log_line(decision: str, reason: str, mode: str, row: Optional[Dict[str, Any]], caller: Caller,
             tool_name: str, at: str, request_id: str) -> Dict[str, Any]:
    """One record per tool call. No e-mail, name, tool arguments or pass key."""
    row = row or {}
    agent = row.get("agent") or {}
    return {
        "at": at,
        "decision": decision,
        "reason": reason,
        "mode": mode,
        "sub": str(row.get("sub") or ""),
        "idp": str(row.get("idp") or ""),
        "teams": [str(t) for t in (row.get("teams") or [])],
        "admin": bool(row.get("admin") or False),
        "agent_kind": str(agent.get("kind") or ""),
        "agent_id": str(agent.get("id") or ""),
        "record_id": str(agent.get("record_id") or ""),
        "caller_role": caller.role_name,
        "gateway": caller.gateway_id,
        "tool": tool_name,
        "session": caller.session_id,
        "thread": str(row.get("thread_id") or ""),
        "turn": str(row.get("turn_id") or ""),
        "request_id": request_id,
    }
