"""Tool confirmation: ask the person in the chat before a harness runs a tool
its builder marked.

The harness calls a hook Lambda before every tool call
(infra/modules/tool_approval/lambda). For a marked tool the Lambda writes a
question to a table and waits on it; this service is the server's half of that
table. It stores which tools a harness's builder marked, says "a chat turn is
running here" so the Lambda knows someone can answer, shows the open question
to the turn's stream, and writes the person's answer.

The server and the Lambda never call each other, so any server task can take
the answer: the turn's own task only has to notice the row change.

Off (`configured` False) unless both the table and the hook's ARN are set; then
nothing here does I/O and a harness cannot be given confirm patterns.
"""
import logging
import time
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

HOOK_NAME = "tool_confirmation"
# What a harness hook may wait, and what happens when the hook itself fails.
HOOK_TIMEOUT_SECONDS = 900
HOOK_FAILURE_MODE = "deny"

DECISIONS = ("allow_once", "allow_for_thread", "deny")

# A grant must outlive the harness session it belongs to (8 h by default,
# models/harness.DEFAULT_SESSION_MAX_LIFETIME); the conversation's session id
# never changes, so this is "until the conversation has been idle for a week".
GRANT_TTL_SECONDS = 7 * 24 * 3600
LISTEN_TTL_SECONDS = 60


class NoSuchCall(Exception):
    """No question was asked for this tool call."""


class AlreadyDecided(Exception):
    """The question was answered, or lapsed, before this answer arrived."""


def hook_block(lambda_arn: str) -> Dict[str, Any]:
    """The `hooks` entry a harness with confirm patterns carries."""
    return {
        "beforeToolCall": {
            "name": HOOK_NAME,
            "target": {
                "lambda": {
                    "arn": lambda_arn,
                    "timeoutSeconds": HOOK_TIMEOUT_SECONDS,
                    "failureMode": HOOK_FAILURE_MODE,
                }
            },
        }
    }


def _harness(harness_arn: str) -> str:
    return f"HARNESS#{harness_arn}"


def _session(session_id: str) -> str:
    return f"SESSION#{session_id}"


def _outcome(row: Optional[Dict[str, Any]]) -> Optional[str]:
    status = (row or {}).get("status")
    if status == "ALLOWED":
        return "allowed_for_thread" if row.get("scope") == "thread" else "allowed"
    if status == "DENIED":
        return "denied"
    if status == "EXPIRED":
        return "expired"
    return None


class ToolApprovalService:
    def __init__(self, repository: Any = None, lambda_arn: str = "",
                 clock: Callable[[], float] = time.time):
        self._repo = repository
        self.lambda_arn = (lambda_arn or "").strip()
        self._clock = clock

    @property
    def configured(self) -> bool:
        return self._repo is not None and bool(self.lambda_arn)

    def _now(self) -> int:
        return int(self._clock())

    # ── what a builder marked ────────────────────────────────────────────
    def patterns(self, harness_arn: str) -> List[str]:
        if not self.configured or not harness_arn:
            return []
        row = self._repo.get(_harness(harness_arn), "CONFIG") or {}
        return [p for p in row.get("patterns") or [] if isinstance(p, str)]

    def set_patterns(self, harness_arn: str, patterns: List[str]) -> None:
        self._repo.put({"pk": _harness(harness_arn), "sk": "CONFIG", "patterns": list(patterns)})

    def clear_patterns(self, harness_arn: str) -> None:
        if self.configured and harness_arn:
            self._repo.delete(_harness(harness_arn), "CONFIG")

    # ── a turn in progress ───────────────────────────────────────────────
    def listen(self, session_id: str, harness_arn: str, *, owner_sub: str, run_id: str, ttl_seconds: int = LISTEN_TTL_SECONDS) -> None:
        """Say that a chat turn is running on this session, so the hook waits
        for an answer instead of refusing at once. Renewed while the turn runs;
        whether a browser is attached does not matter — the person may return.

        Bound to the turn's harness: the hook takes the marker only from a call
        that names the same one, so a hook invoked with someone else's session
        id from another harness cannot put a card on this conversation."""
        if self.configured:
            self._repo.put_listener({"pk": _session(session_id), "sk": "LISTENING", "run_id": run_id,
                            "harness_arn": harness_arn or "", "owner_sub": owner_sub,
                            "expires_at": self._now() + ttl_seconds})

    def stop_listening(self, session_id: str, *, run_id: str) -> None:
        if self.configured:
            self._repo.delete(_session(session_id), "LISTENING", run_id=run_id)

    def pending(self, session_id: str, harness_arn: str, verified_only: bool = True, *,
                run_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Open questions on the session from this harness, as the chat card
        needs them. A row naming another harness (or none) is not shown.

        A question counts only once the turn's stream has carried a tool call
        with its id (`verify`): the hook can be invoked by whoever holds a
        harness role, so a row alone is not proof the harness asked. Only the
        stream itself reads the unverified ones (`verified_only=False`), to
        decide which to verify."""
        if not self.configured:
            return []
        now = self._now()
        out = []
        for row in self._repo.query(_session(session_id), "CALL#", status="PENDING"):
            if row.get("status") != "PENDING" or int(row.get("deadline") or 0) <= now:
                continue
            if not harness_arn or row.get("harness_arn") != harness_arn:
                continue
            if run_id and row.get("run_id") not in (None, run_id):
                continue
            if verified_only and row.get("verified") is not True:
                continue
            out.append({
                "toolCallId": row["sk"][len("CALL#"):],
                "toolName": row.get("tool_name") or "",
                "toolType": row.get("tool_type") or "",
                "input": row.get("tool_input") or "",
                "inputTruncated": bool(row.get("input_truncated")),
                "expiresAt": int(row.get("deadline") or 0),
            })
        return out

    def verify(self, session_id: str, tool_call_id: str, owner_sub: str, *, run_id: str) -> bool:
        """The turn's stream carried a tool call with this id: mark its open
        question as the harness's own. False when there is no open question
        (never asked, or answered meanwhile); never creates one."""
        if not self.configured:
            return False
        return self._repo.set_status_if(_session(session_id), f"CALL#{tool_call_id}",
                                        "PENDING", "PENDING", {"verified": True, "owner_sub": owner_sub, "run_id": run_id},
                                        run_id=run_id, legacy=True)

    def outcome(self, session_id: str, tool_call_id: str) -> Optional[str]:
        """`allowed` | `allowed_for_thread` | `denied` | `expired`, or None
        while the question is open (or was never asked)."""
        if not self.configured:
            return None
        return _outcome(self._repo.get(_session(session_id), f"CALL#{tool_call_id}"))

    def tool_of(self, session_id: str, tool_call_id: str) -> Optional[str]:
        if not self.configured:
            return None
        row = self._repo.get(_session(session_id), f"CALL#{tool_call_id}")
        return (row or {}).get("tool_name")

    # ── the person's answer ──────────────────────────────────────────────
    def decide(self, session_id: str, tool_call_id: str, decision: str, actor_sub: str) -> str:
        if decision not in DECISIONS:
            raise ValueError(f"unknown decision: {decision}")
        pk, sk = _session(session_id), f"CALL#{tool_call_id}"
        row = self._repo.get(pk, sk)
        # A question the turn's stream never announced was not shown to anyone,
        # so nobody can be answering it: the same as no question at all.
        if not actor_sub or not row or row.get("verified") is not True or row.get("owner_sub") != actor_sub:
            raise NoSuchCall(tool_call_id)
        if row.get("status") == "PENDING" and self._now() >= int(row.get("deadline") or 0):
            # The hook has stopped waiting, so no answer can run or stop this
            # call any more. Say so instead of recording a decision (and, for
            # "allow for this conversation", a grant) about nothing.
            self._repo.set_status_if(pk, sk, "PENDING", "EXPIRED",
                                     {"decided_by": "deadline", "decided_at": self._now()})
            raise AlreadyDecided(tool_call_id)
        extra: Dict[str, Any] = {"decided_by": actor_sub or "", "decided_at": self._now()}
        if decision == "deny":
            new = "DENIED"
        else:
            new = "ALLOWED"
            extra["scope"] = "thread" if decision == "allow_for_thread" else "once"
        if not self._repo.set_status_if(pk, sk, "PENDING", new, extra):
            raise AlreadyDecided(tool_call_id)
        if decision == "allow_for_thread":
            # After the answer, so a grant never exists for a question that was
            # in fact refused or had lapsed.
            # Bound to the harness that asked, like the question itself.
            self._repo.put({"pk": pk, "sk": f"GRANT#{row.get('tool_name') or ''}",
                            "harness_arn": row.get("harness_arn") or "", "owner_sub": actor_sub,
                            "expires_at": self._now() + GRANT_TTL_SECONDS})
        return _outcome({"status": new, **extra}) or "denied"

    def _close_pending(self, session_id: str, status: str, by: str, run_id: str) -> None:
        if not self.configured:
            return
        pk = _session(session_id)
        for row in self._repo.query(pk, "CALL#", status="PENDING"):
            if row.get("status") == "PENDING" and row.get("run_id") == run_id:
                self._repo.set_status_if(pk, row["sk"], "PENDING", status,
                                         {"decided_by": by, "decided_at": self._now()}, run_id=run_id)

    def deny_all_pending(self, session_id: str, *, run_id: str) -> None:
        """Stop pressed: release a hook that is still waiting, as a refusal."""
        self._close_pending(session_id, "DENIED", "stop", run_id)

    def expire_pending(self, session_id: str, *, run_id: str) -> None:
        """The turn's own time limit has passed: an answer now would run
        nothing, so the open questions lapse instead of staying answerable."""
        self._close_pending(session_id, "EXPIRED", "turn_limit", run_id)
