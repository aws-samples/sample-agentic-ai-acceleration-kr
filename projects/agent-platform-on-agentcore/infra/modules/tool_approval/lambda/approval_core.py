"""Decisions of the tool-confirmation hook, with no I/O.

A harness `before_tool_call` hook runs for every tool call. These functions say
what to do with one: let it through, refuse it, or wait for the person in the
chat. `handler.py` does the reading, writing and waiting around them.

Every doubtful case is refused. A confirmation asked once too often is an
annoyance; one skipped is the tool running without the person's say.
"""
import hashlib
import json
import re
from fnmatch import fnmatchcase
from typing import Any, List, Optional, Tuple

# Tool types whose tools come from a connected server. Everything else is one of
# the harness's own tools (`builtin`, `agentcore_code_interpreter`, ...).
_CONNECTED_TYPES = ("remote_mcp", "agentcore_gateway", "inline_function")
_BUILTIN_SERVER = "builtin"

# The card shows this much of an input; DynamoDB items stop at 400 KB and a
# person does not read past this anyway.
INPUT_DISPLAY_LIMIT = 32_000

# The hook may wait 900 s. Stop asking a little before both that and the
# function's own end, so the row is marked EXPIRED by us and not left PENDING.
WAIT_SECONDS = 870
LAMBDA_MARGIN_SECONDS = 10

# Read by the model, which relays them to the person: say what happened and
# that nothing ran.
REASONS = {
    "deny_no_config": "이 도구는 실행 전 확인이 필요하지만 확인 설정을 읽지 못해 실행하지 않았습니다.",
    "deny_no_listener": "이 도구는 실행 전 사용자의 확인이 필요한데, 확인할 사용자가 없어 실행하지 않았습니다.",
    "deny_user": "사용자가 이 도구의 실행을 거부했습니다. 실행되지 않았습니다.",
    "deny_expired": "사용자가 제한 시간 안에 확인하지 않아 이 도구를 실행하지 않았습니다.",
    "deny_repeat": "이 도구 호출은 사용자가 확인한 내용과 달라 실행하지 않았습니다.",
}


def _names(tool_name: str) -> List[str]:
    """The names a pattern's tool part may match. A gateway serves a tool as
    `<target>___<tool>`, and a builder writes the name the tool list shows, so
    the part after the prefix counts as well. Matching one name too many only
    asks once more."""
    names = [tool_name]
    for part in (tool_name.partition("___")[2], tool_name.rpartition("___")[2]):
        if part and part not in names:
            names.append(part)
    return names


def _flat(server: str) -> str:
    """A server name as it may appear inside a tool name."""
    return re.sub(r"[^A-Za-z0-9_*?\[\]]", "_", server)


def _matches_one(pattern: Any, tool_name: str, tool_type: str) -> bool:
    if not isinstance(pattern, str) or not pattern:
        return False
    if pattern == "*":
        return True
    names = _names(tool_name)
    connected = tool_type in _CONNECTED_TYPES
    if not pattern.startswith("@"):
        if any(fnmatchcase(name, pattern) for name in names):
            return True
        # A remote MCP tool arrives as `<server>_<tool>` (measured), and the
        # hook is not told where the server name ends.
        return connected and fnmatchcase(tool_name, f"*_{pattern}")
    server, _, tool = pattern[1:].partition("/")
    if not server:
        return False
    named = any(fnmatchcase(name, tool) for name in names) if tool else True
    if server == _BUILTIN_SERVER:
        return not connected and named
    if fnmatchcase(_BUILTIN_SERVER, server):  # a server glob such as `@*`
        return named or (connected and bool(tool) and fnmatchcase(tool_name, f"*_{tool}"))
    if not connected:
        return False
    if not tool:
        # The hook is not told which server a tool came from, so a server on
        # its own cannot narrow: every connected tool asks.
        return True
    # `@<server>/<tool>`: the tool under its own name (a gateway's
    # `<target>___<tool>` is covered by `_names`), or a remote MCP server's
    # `<server>_<tool>`.
    return named or any(fnmatchcase(tool_name, f"{s}_{tool}") for s in {server, _flat(server)})


def matches(patterns: List[Any], tool_name: str, tool_type: str) -> bool:
    """Whether the builder marked this tool. Same pattern forms as a harness's
    `allowedTools` (`*`, `@builtin`, `@builtin/<tool>`, `@<server>/<tool>`,
    `@<server>`, a bare tool name; globs in either part)."""
    return any(_matches_one(p, tool_name or "", tool_type or "") for p in patterns or [])


def bound_to(row: Optional[dict], harness_arn: str) -> bool:
    """Whether a session row exists and was written for this harness.

    A row without the field (written before rows were bound) does not count:
    the hook then asks again, or refuses, which is the safe side.
    """
    return bool(row) and bool(harness_arn) and row.get("harness_arn") == harness_arn


def first_step(config: Optional[dict], grant: bool, listening: bool, tool_name: str, tool_type: str) -> str:
    """What to do before any waiting.

    The hook is attached only to a harness that has patterns, so a missing or
    empty config is a broken state, not "nothing to confirm".
    """
    patterns = (config or {}).get("patterns")
    if not patterns:
        return "deny_no_config"
    if not matches(patterns, tool_name, tool_type):
        return "allow_unlisted"
    if grant:
        return "allow_granted"
    if not listening:
        return "deny_no_listener"
    return "wait"


def settle(status: Optional[str], now: int, deadline_at: int) -> Optional[str]:
    """The outcome a call row stands for, or None to keep waiting."""
    if status == "ALLOWED":
        return "allow"
    if status == "EXPIRED":
        return "deny_expired"
    if status == "PENDING":
        return "deny_expired" if now >= deadline_at else None
    return "deny_user"  # DENIED, a row that vanished, anything unexpected


def input_digest(tool_input: Any) -> str:
    """SHA-256 of the whole input, taken before the card's cut.

    `same_question` compares this, not the shown text: two inputs that share
    their first INPUT_DISPLAY_LIMIT characters are different calls.
    """
    serial = json.dumps(tool_input, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(serial.encode("utf-8")).hexdigest()


def same_question(
    row: Optional[dict], tool_name: str, digest: str, truncated: bool, now: int
) -> bool:
    """Whether a row already stored under this call id is this very call.

    A hook retried for one call finds its own row. A model provider that repeats
    call ids (`call_0`) finds an older call's row, and that answer was given for
    another tool or input: it must not run this one.

    An input the hook saw only in part (`truncated`) is never matched: its
    digest covers the part, so two calls that differ past it would look alike.
    """
    row = row or {}
    return (
        not truncated
        and not row.get("input_truncated")
        and row.get("tool_name") == tool_name
        and bool(row.get("input_digest"))
        and row.get("input_digest") == digest
        and now < int(row.get("deadline") or 0)
    )


def deadline(now: int, remaining_ms: int) -> int:
    """Epoch second after which the question lapses."""
    return min(now + WAIT_SECONDS, now + remaining_ms // 1000 - LAMBDA_MARGIN_SECONDS)


def display_input(tool_input: Any) -> Tuple[str, bool]:
    """The input as the card shows it, and whether part of it is missing.

    A hook context over 64 KiB arrives with its large fields replaced by
    `{"truncated": true, "preview": ...}`. The model writes tool inputs, so it
    can write those two keys itself, beside the ones that matter. Only that exact
    pair is read as the marker; with anything else in it the whole input is
    shown, and still counted as incomplete.
    """
    marked = isinstance(tool_input, dict) and tool_input.get("truncated") is True and "preview" in tool_input
    if marked and set(tool_input) == {"truncated", "preview"}:
        text, cut = str(tool_input.get("preview") or ""), True
    else:
        text, cut = json.dumps(tool_input, ensure_ascii=False, default=str), marked
    if len(text) > INPUT_DISPLAY_LIMIT:
        text, cut = text[:INPUT_DISPLAY_LIMIT], True
    return text, cut
