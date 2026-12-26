"""Gateway REQUEST interceptor: every tool call is checked against the pass the
platform server wrote for the person in the chat (see gate_core.py).

Environment: PASS_TABLE (the pass table), GATE_MODE (`log_only` or `enforce`),
SERVICE_ROLES (comma-separated role names that may call without a person).
"""
import os
import time

import gate
import gate_core

_reader = None
_emit = gate.print_line


def _no_table(session_id):
    raise RuntimeError("PASS_TABLE is not set")


def lambda_handler(event, context):
    global _reader
    mode = os.environ.get("GATE_MODE", "enforce")
    request = ((event or {}).get("mcp") or {}).get("gatewayRequest") or {}
    try:
        if _reader is None:
            name = os.environ.get("PASS_TABLE")
            # Not cached when missing, so a fixed configuration is picked up.
            reader = gate.table_reader(name) if name else _no_table
            if name:
                _reader = reader
        else:
            reader = _reader
        roles = frozenset(r.strip() for r in os.environ.get("SERVICE_ROLES", "").split(",") if r.strip())
        refusal = gate.check(event, reader, int(time.time()), mode, roles, _emit,
                             function_arn=context.invoked_function_arn)
    except Exception:
        refusal = gate_core.deny_response(request, "error") if mode != "log_only" else None
    return refusal if refusal is not None else gate_core.pass_response(request)
