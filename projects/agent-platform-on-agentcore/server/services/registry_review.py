"""What an approver confirms before a registry record goes live.

An approved record is something every team's agents can call: an external MCP
server that sees the prompts routed to it, a skill whose instructions run inside
a harness, an agent that acts with its team's role. The second-approver rule
(routes/registry.py) says who decides; this says what they looked at.

The three items are the ones a security review of a third-party integration
asks first. They are confirmations by a person, not checks the platform runs:
the platform cannot know whether a vendor is who it claims to be. What it can
do is refuse an approval nobody vouched for, and keep who vouched for what in
the audit ledger.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, List

# key -> the short name used in messages. The web dialog carries the full
# wording (web/src/app/registry/reviewChecklist.mjs); a test pins the keys.
REVIEW_ITEMS = {
    "source": "출처",
    "permissions": "권한 범위",
    "network": "네트워크 접근",
}


# What an approver decides about. Not the status, dates or lookups that change
# while the record says the same thing (submitting it, for one).
_REVIEWED_FIELDS = {
    "name", "description", "descriptor_type", "version", "descriptors", "custom_metadata",
    "agent_runtime_arn", "harness_arn", "qualifier", "sync_config", "sync_source", "source_arn",
}


# What changes about a harness while it is defined the same.
_HARNESS_STATE = {"status", "failure_reason", "created_at", "updated_at", "runtime_arn"}


def content_digest(detail: Any, harness: Any = None) -> str:
    """A fingerprint of a record's content (RegistryRecordDetail), and of the
    harness it points at: the prompt and tools an approver reads are there, not
    in the record, and can be edited without touching it.

    The ticks say what somebody looked at; this ties them to it. Without it an
    edit between opening a record and approving it was approved unseen.
    """
    content = detail.model_dump(mode="json", include=_REVIEWED_FIELDS)
    if harness is not None:
        content["harness"] = harness.model_dump(mode="json", exclude=_HARNESS_STATE)
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def confirmed(review: Any) -> List[str]:
    """The known items in `review`, in checklist order, each once."""
    ticked = set(review) if isinstance(review, (list, tuple, set)) else set()
    return [key for key in REVIEW_ITEMS if key in ticked]


def missing(review: Any) -> List[str]:
    """Names of the items not confirmed. Empty means the review is complete."""
    done = set(confirmed(review))
    return [label for key, label in REVIEW_ITEMS.items() if key not in done]
