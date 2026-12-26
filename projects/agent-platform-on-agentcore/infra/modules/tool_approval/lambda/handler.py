"""Harness `before_tool_call` hook: ask the person in the chat before a marked
tool runs.

The hook and the platform server never call each other. They meet in one
DynamoDB table (`APPROVAL_TABLE`):

    HARNESS#<harnessArn> / CONFIG          patterns the builder marked (server writes)
    SESSION#<sessionId>  / LISTENING       a chat turn is running there (server writes)
    SESSION#<sessionId>  / GRANT#<tool>    "allow for this conversation" (server writes)
    SESSION#<sessionId>  / CALL#<toolUseId> one question: this function writes it
                                           PENDING, the server writes the answer

Every SESSION# row carries the `harness_arn` it was written for, and counts
only for a call from that harness: the event's sessionId is not proof of whose
conversation it is, since any holder of a harness role can invoke this function.

For a marked tool this function writes the question and reads the row once a
second until it is answered or time runs out. The harness waits on the return
value, so the tool the person saw is the one that runs.

Anything that goes wrong is a refusal (the hook's `failureMode` is `deny` too).
"""
import logging
import os
import time
import traceback
from typing import Any, Callable, Dict, Optional

from approval_core import (
    REASONS, bound_to, deadline, display_input, first_step, input_digest, same_question, settle,
)

logger = logging.getLogger()
logger.setLevel(logging.INFO)

POLL_SECONDS = 1
# How long a finished question stays readable (the chat shows its outcome from
# its own saved message; this is only for a reattaching client).
CALL_TTL_SECONDS = 24 * 3600


def _deny(key: str) -> Dict[str, str]:
    return {"decision": "deny", "reason": REASONS[key]}


_ALLOW = {"decision": "allow"}


def decide(
    event: Dict[str, Any],
    table: Any,
    clock: Callable[[], int],
    sleep: Callable[[float], None],
    remaining_ms: int,
) -> Dict[str, str]:
    """The hook's answer. `table` offers `get(pk, sk)`, `put_if_absent(item)`
    and `set_status_if(pk, sk, expected, new)` (see `_Table`)."""
    if event.get("event") != "before_tool_call":
        return dict(_ALLOW)
    try:
        return _decide(event, table, clock, sleep, remaining_ms)
    except Exception:
        logger.error("tool confirmation failed, refusing the call: %s", traceback.format_exc())
        return _deny("deny_no_config")


def _decide(event, table, clock, sleep, remaining_ms) -> Dict[str, str]:
    context = event.get("context") or {}
    tool_name = context.get("toolName") or ""
    tool_type = context.get("toolType") or ""
    tool_use_id = context.get("toolUseId")
    session = f"SESSION#{event['sessionId']}"
    now = clock()

    harness_arn = event["harnessArn"]
    config = table.get(f"HARNESS#{harness_arn}", "CONFIG")
    # The session's rows count only for the harness the server bound them to.
    # The event's ids are not proof of anything: whoever holds a harness role
    # can invoke this function with any sessionId, and without the binding
    # could put a question on another person's conversation or ride their grant.
    granted = table.get(session, f"GRANT#{tool_name}")
    marker = table.get(session, "LISTENING")
    listening = bound_to(marker, harness_arn) and int(marker.get("expires_at") or 0) > now

    # The server vouched for the current conversation owner on this marker.
    # Old grants without an owner prompt again on their next use.
    grant = (listening and bound_to(granted, harness_arn) and bool(marker.get("owner_sub"))
             and marker["owner_sub"] == granted.get("owner_sub") and int(granted.get("expires_at") or 0) > now)
    step = first_step(config, grant, listening, tool_name, tool_type)
    if step.startswith("allow"):
        return dict(_ALLOW)
    if step != "wait":
        return _deny(step)
    if not tool_use_id:
        return _deny("deny_no_config")

    call = f"CALL#{tool_use_id}"
    deadline_at = deadline(now, remaining_ms)
    text, truncated = display_input(context.get("toolInput"))
    digest = input_digest(context.get("toolInput"))
    created = table.put_if_absent({
        "pk": session,
        "sk": call,
        "status": "PENDING",
        "tool_name": tool_name,
        "tool_type": tool_type,
        "tool_input": text,
        "input_truncated": truncated,
        "input_digest": digest,
        "harness_arn": harness_arn,
        **({"run_id": marker["run_id"]} if marker.get("run_id") else {}),
        "created_at": now,
        "deadline": deadline_at,
        "expires_at": deadline_at + CALL_TTL_SECONDS,
    })
    if not created:
        # A retried hook for the same call keeps the question already asked.
        # Anything else under this id is a different call: refuse it.
        existing = table.get(session, call)
        if (not bound_to(existing, harness_arn) or existing.get("run_id") != marker.get("run_id")
                or not same_question(existing, tool_name, digest, truncated, now)):
            return _deny("deny_repeat")
        deadline_at = min(deadline_at, int(existing["deadline"]))

    while True:
        row = table.get(session, call)
        outcome = settle((row or {}).get("status"), clock(), deadline_at)
        if outcome == "deny_expired" and (row or {}).get("status") == "PENDING":
            if not table.set_status_if(session, call, "PENDING", "EXPIRED"):
                # Answered in the same instant: the stored answer stands.
                row = table.get(session, call)
                outcome = settle((row or {}).get("status"), clock(), deadline_at) or "deny_expired"
        if outcome is None and marker.get("run_id"):
            # A Stop may finish scanning before this hook inserts its question.
            # Release that late waiter when its own turn has stopped listening.
            current = table.get(session, "LISTENING") or {}
            if current.get("run_id") != marker["run_id"] or int(current.get("expires_at", 0)) <= clock():
                if table.set_status_if(session, call, "PENDING", "DENIED"):
                    return _deny("deny_user")
                continue
        if outcome == "allow":
            return dict(_ALLOW)
        if outcome:
            return _deny(outcome)
        sleep(POLL_SECONDS)


class _Table:
    """The three table operations `decide` needs, on a boto3 Table."""

    def __init__(self, table: Any):
        self._table = table

    def get(self, pk: str, sk: str) -> Optional[Dict[str, Any]]:
        return self._table.get_item(Key={"pk": pk, "sk": sk}, ConsistentRead=True).get("Item")

    def put_if_absent(self, item: Dict[str, Any]) -> bool:
        from botocore.exceptions import ClientError

        try:
            self._table.put_item(Item=item, ConditionExpression="attribute_not_exists(sk)")
            return True
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise

    def set_status_if(self, pk: str, sk: str, expected: str, new: str) -> bool:
        from botocore.exceptions import ClientError

        try:
            self._table.update_item(
                Key={"pk": pk, "sk": sk},
                UpdateExpression="SET #s = :new",
                ConditionExpression="#s = :expected",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":new": new, ":expected": expected},
            )
            return True
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise


_table: Optional[_Table] = None


def lambda_handler(event, context):
    global _table
    try:
        if _table is None:
            import boto3

            _table = _Table(boto3.resource("dynamodb").Table(os.environ["APPROVAL_TABLE"]))
        remaining = context.get_remaining_time_in_millis()
    except Exception:
        logger.error("tool confirmation could not start, refusing the call: %s", traceback.format_exc())
        return _deny("deny_no_config") if event.get("event") == "before_tool_call" else dict(_ALLOW)
    result = decide(event, _table, lambda: int(time.time()), time.sleep, remaining)
    ctx = event.get("context") or {}
    logger.info("tool=%s type=%s session=%s decision=%s", ctx.get("toolName"), ctx.get("toolType"),
                event.get("sessionId"), result.get("decision"))
    return result
