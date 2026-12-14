"""One Gateway request through the identity gate: read the pass, decide, log.

Shared by the gate Lambda (`handler.py`) and the built-in tools interceptor,
which runs this before its own work because a Gateway takes one REQUEST
interceptor.
"""
import datetime
import json
from typing import Any, Callable, Dict, FrozenSet, Optional

import gate_core

MODES = ("log_only", "enforce")


def print_line(line: Dict[str, Any]) -> None:
    print(json.dumps(line, ensure_ascii=False))


def check(
    event: Dict[str, Any],
    get_pass: Callable[[str], Optional[Dict[str, Any]]],
    now: int,
    mode: str,
    service_roles: FrozenSet[str] = frozenset(),
    emit: Callable[[Dict[str, Any]], None] = print_line,
    *,
    function_arn: str,
) -> Optional[Dict[str, Any]]:
    """The refusal to return to the Gateway, or None when the request goes on.

    Only `tools/call` is judged and logged. Under `enforce` anything that goes
    wrong is a refusal; under `log_only` every call goes on and the log says
    what `enforce` would have done. Any mode other than `log_only` enforces.
    """
    found = ((event or {}).get("mcp") or {}).get("gatewayRequest") if isinstance(event, dict) else None
    request = found if isinstance(found, dict) else {}
    enforcing = mode != "log_only"
    caller = gate_core.Caller("", "", "", "", "")
    tool_name = ""
    row = None
    try:
        if not request:
            # An event in a shape this function does not know may hold a call
            # it cannot see: it is judged, not waved through.
            raise gate_core.MalformedCall("no gateway request in the event")
        caller = gate_core.caller_of(request, function_arn)
        name = gate_core.tool_call(request)
        if name is None:
            return None
        tool_name = name
        if caller.role_name and caller.role_name in service_roles:
            reason, decision = "", "service"
        else:
            row = get_pass(caller.session_id) if caller.session_id else None
            reason = gate_core.judge(row, caller, tool_name, now)
            decision = "allow"
    except Exception:
        # Nothing about the failure is logged beyond its code: the exception
        # text could carry the request.
        reason, decision = "error", "allow"
    if reason:
        decision = "deny" if enforcing else "would_deny"
    at = datetime.datetime.fromtimestamp(now, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    body = request.get("body") if isinstance(request, dict) else None
    request_id = str(body.get("id")) if isinstance(body, dict) and body.get("id") is not None else ""
    try:
        emit(gate_core.log_line(decision, reason, "enforce" if enforcing else "log_only",
                                row if isinstance(row, dict) else None, caller, tool_name, at, request_id))
    except Exception:
        if enforcing:
            # A call nobody can account for does not run.
            return gate_core.deny_response(request, "error")
    return gate_core.deny_response(request, reason) if decision == "deny" else None


def table_reader(table_name: str) -> Callable[[str], Optional[Dict[str, Any]]]:
    """Reads `PASS#<session>` from the pass table. Short timeouts: the Gateway
    is waiting on this function for every tool call."""
    import boto3
    from botocore.config import Config

    table = boto3.resource(
        "dynamodb",
        # One try, well inside the function's 5 seconds: a function that times
        # out fails the tool call even in log_only, which must never block.
        config=Config(connect_timeout=1, read_timeout=1.5, retries={"total_max_attempts": 1, "mode": "standard"}),
    ).Table(table_name)

    def get_pass(session_id: str) -> Optional[Dict[str, Any]]:
        return table.get_item(Key={"pk": f"PASS#{session_id}", "sk": "PASS"}, ConsistentRead=True).get("Item")

    return get_pass
