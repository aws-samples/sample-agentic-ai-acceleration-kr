"""Check an answer against the knowledge-base text it was built from.

The stack's guardrail screens what goes into and out of the model. It cannot
judge whether an answer is supported by the documents the agent retrieved: a
contextual grounding check needs the documents and the question marked as such
in the request, and neither the agent runtime (Strands) nor a harness sends
them that way — retrieved text reaches the model as a tool result, which the
Converse API does not let a caller qualify.

The server sees all three, though: the retrieve results and the answer pass
through the stream, and the question is the turn's own message. So when a turn
that used a knowledge base ends, this hands them to a second guardrail that
holds nothing but the grounding check (ApplyGuardrail), and the result becomes a
verification note under the answer.

Advisory, never a gate. The answer has streamed by the time it can be checked,
so a low score is shown, stored with the message and left for the reader to
weigh. A check that fails says nothing: a missing note must not read as "passed".

Measured on ap-northeast-1 (2026-12-13, Korean, threshold 0.7, eight answers over
a short travel policy, Standard tier): restated, paraphrased, inferred and "the
policy does not say" answers scored 1.0; a wrong number, an invented rule and a
correct sentence followed by an invented one scored 0. The guardrail follows the
stack's tier (guardrail_tier, STANDARD by default), which Terraform sets through
the API because the provider cannot (infra/modules/bedrock_guardrail).
"""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# Service limits (Bedrock Guardrails, contextual grounding check).
MAX_SOURCE_CHARS = 100_000
MAX_QUERY_CHARS = 1_000
MAX_ANSWER_CHARS = 5_000

# The AgentCore knowledge-base connector exposes one tool, `Retrieve`; behind a
# gateway its name is `<target>___Retrieve` (services/knowledge_provisioner.py).
_KNOWLEDGE_TOOL = "Retrieve"


def is_knowledge_tool(name: Any) -> bool:
    return isinstance(name, str) and name.rsplit("___", 1)[-1] == _KNOWLEDGE_TOOL


def result_text(result: Any) -> str:
    """The text of a tool result, whichever shape the runtime sent it in."""
    if result is None:
        return ""
    if isinstance(result, str):
        return result
    if isinstance(result, dict):
        if "content" in result:
            return result_text(result["content"])
        if isinstance(result.get("text"), str):
            return result["text"]
        if "json" in result:
            return json.dumps(result["json"], ensure_ascii=False)
        return ""
    if isinstance(result, (list, tuple)):
        return "\n".join(part for part in (result_text(item) for item in result) if part)
    return str(result)


def source_text(result: Any) -> str:
    """The passages of a knowledge-base result, without what travels with them.

    The connector answers with a JSON string, `{"retrievalResults": [{"content":
    {"text": …}, "location": …, "score": …}]}` (read from stored bst turns,
    2026-12-13). Scored whole, the scores and S3 locations count as text the
    answer should match: the same real answer scored 0.8 against the raw string
    and 1.0 against its passages. Anything in another shape is kept as it came.
    """
    text = result_text(result)
    try:
        passages = [item["content"]["text"] for item in json.loads(text)["retrievalResults"]]
    except (ValueError, TypeError, KeyError):
        return text
    kept = [p.strip() for p in passages if isinstance(p, str) and p.strip()]
    return "\n\n".join(kept) if kept else text


class GroundingService:
    def __init__(self, guardrail_id: str = "", guardrail_version: str = "DRAFT", client: Any = None):
        self._guardrail_id = (guardrail_id or "").strip()
        self._guardrail_version = guardrail_version or "DRAFT"
        self._client = client

    @property
    def configured(self) -> bool:
        return bool(self._guardrail_id)

    def _bedrock(self):
        if self._client is None:
            import boto3
            from botocore.config import Config

            from core import config

            # One short attempt. The turn waits on this before it can end, and a
            # note that arrives late is worth less than a thread that is free.
            self._client = boto3.client(
                "bedrock-runtime",
                region_name=config.AWS_REGION,
                config=Config(connect_timeout=3, read_timeout=8, retries={"total_max_attempts": 1}),
            )
        return self._client

    def check(self, query: str, sources: List[str], answer: str) -> Optional[Dict[str, Any]]:
        """A verification note for this answer, or None when there is nothing to
        compare or the check could not run."""
        if not self.configured:
            return None
        source = "\n\n".join(s.strip() for s in sources if isinstance(s, str) and s.strip())
        answer = (answer or "").strip()
        query = (query or "").strip()
        if not source or not answer:
            return None
        # A cut question still steers the check; only cut documents or a cut
        # answer mean part of what was said went unread.
        partial = len(source) > MAX_SOURCE_CHARS or len(answer) > MAX_ANSWER_CHARS
        content = [{"text": {"text": source[:MAX_SOURCE_CHARS], "qualifiers": ["grounding_source"]}}]
        if query:
            content.append({"text": {"text": query[:MAX_QUERY_CHARS], "qualifiers": ["query"]}})
        content.append({"text": {"text": answer[:MAX_ANSWER_CHARS], "qualifiers": ["guard_content"]}})
        try:
            response = self._bedrock().apply_guardrail(
                guardrailIdentifier=self._guardrail_id,
                guardrailVersion=self._guardrail_version,
                source="OUTPUT",
                content=content,
            )
            found = _grounding_filter(response)
        except Exception:
            logger.warning("Grounding check failed; the answer carries no note", exc_info=True)
            return None
        if found is None:
            logger.warning("Grounding check returned no GROUNDING filter; is the guardrail the grounding one?")
            return None
        note: Dict[str, Any] = {
            "method": "grounding",
            "verdict": "WARN" if found["detected"] else "PASS",
            "score": found["score"],
            "threshold": found["threshold"],
        }
        if partial:
            # Longer than the service reads: the verdict covers the first part only.
            note["partial"] = True
        return note


def _grounding_filter(response: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    for assessment in response.get("assessments") or []:
        for item in ((assessment.get("contextualGroundingPolicy") or {}).get("filters") or []):
            if item.get("type") == "GROUNDING":
                score, threshold = float(item["score"]), float(item["threshold"])
                detected = bool(item.get("detected")) or item.get("action") == "BLOCKED" or score < threshold
                return {"score": score, "threshold": threshold, "detected": detected}
    return None
