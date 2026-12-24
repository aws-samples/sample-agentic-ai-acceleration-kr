"""Common helpers for sample agents.

Every sample agent exposes a ``build(config, model, system_prompt, mcp_manager=None,
session_scope=None)`` function that
returns a *runner*: an object with ``async def stream(prompt) -> AsyncIterator[dict]``
yielding Strands-shaped ``{"event": {...}}`` dicts. ``main.py`` consumes runners
uniformly, so every sample shares one streaming path.
"""
import copy
import json
import re
import logging
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Protocol, Union

from strands import Agent
from strands.models import BedrockModel

logger = logging.getLogger(__name__)

# Claude 5 (Sonnet 5, Opus 5.x, Haiku 5) rejects the budgeted thinking block —
# ConverseStream answers '"thinking.type.enabled" is not supported for this model.
# Use "thinking.type.adaptive"' — so those models get adaptive thinking instead.
# Matched on the model id because the switch is per model, not per deployment:
# basic chat picks the model per turn on a runtime whose REASONING_BUDGET is set.
_ADAPTIVE_THINKING_MODELS = re.compile(r"claude-(?:opus|sonnet|haiku)-5(?:[-.]|$)")


# Models that bind each thinking block's signature to the conversation that
# produced it ("preserved thinking"), and think whether or not a budget is set.
_PRESERVED_THINKING_MODELS = re.compile(
    r"claude-(?:(?:opus|sonnet|haiku)-5-5|(?:fable|mythos)-5-[12])(?![0-9])"
)

# The runner keeps one Agent across a session's turns, and Strands' sliding
# window drops the oldest messages past 40 (as does a context-overflow retry).
# The thinking blocks that remain were produced with those messages in front of
# them, so on an account where the check is enforced (created on or after
# 2026-08-31) the next call is a 400: `Invalid signature in thinking block. The
# block is bound to a different conversation`. Ask the API to drop such a block
# and continue; the model re-derives that reasoning. Measured 2026-11-14 on
# Claude Sonnet 5.5: the oldest turn removed is a 400 under "error" and a 200
# under "drop_block". Same setting as the harness path
# (server/models/harness.py, PRESERVED_THINKING_PARAMS).
PRESERVED_THINKING_FIELDS = {
    "thinking": {
        "type": "adaptive",
        "block_binding": {"prefix_mismatch_behavior": "drop_block"},
    },
    "anthropic_beta": ["thinking-binding-controls-2026-08-01"],
}


def thinking_fields(model_id: str, budget: int) -> dict:
    """The additionalModelRequestFields that turn reasoning on for `model_id`."""
    if _ADAPTIVE_THINKING_MODELS.search(model_id or ""):
        return {"thinking": {"type": "adaptive"}}
    return {"thinking": {"type": "enabled", "budget_tokens": budget}}


# Anthropic's floor for an extended-thinking budget; a smaller value is rejected.
# Also the answer headroom kept when a configured budget crowds max_tokens.
MIN_REASONING_BUDGET = 1024


class AgentRunner(Protocol):
    """Uniform streaming interface consumed by main.py."""

    async def stream(self, prompt: Union[str, List[Dict[str, Any]]]) -> AsyncIterator[Dict[str, Any]]:
        ...


class SingleAgentRunner:
    """Wraps a Strands ``Agent`` and forwards its native events unchanged."""

    def __init__(self, agent: Agent, mcp_client=None, mcp_endpoint=None):
        self.agent = agent
        self._mcp_client = mcp_client
        self._mcp_endpoint = mcp_endpoint

    def source_for_tool(self, tool) -> Optional[str]:
        if self._mcp_client is not None and getattr(tool, "mcp_client", None) is self._mcp_client:
            return self._mcp_endpoint
        return None

    def close(self) -> None:
        client, self._mcp_client = self._mcp_client, None
        if client is not None:
            client.__exit__(None, None, None)

    def get_agent(self) -> Agent:
        """Return the underlying Strands Agent for tool introspection."""
        return self.agent

    async def stream(self, prompt: Union[str, List[Dict[str, Any]]]) -> AsyncIterator[Dict[str, Any]]:
        pending = set()
        async for event in self.agent.stream_async(prompt):
            native = event.get("event")
            if isinstance(native, dict):
                start = native.get("contentBlockStart", {}).get("start", {}).get("toolUse", {})
                if start.get("toolUseId"):
                    pending.add(start["toolUseId"])
                if "toolResult" in native:
                    pending.discard(native["toolResult"].get("toolUseId"))
                yield event
                continue
            # Strands emits completed tools as user message blocks, after the
            # model's tool_use messageStop. Only relay results of this invocation.
            message = event.get("message")
            if not isinstance(message, dict) or message.get("role") != "user":
                continue
            for block in message.get("content") or []:
                result = block.get("toolResult") if isinstance(block, dict) else None
                if not isinstance(result, dict) or result.get("toolUseId") not in pending:
                    continue
                tool_id = result["toolUseId"]
                pending.remove(tool_id)
                content = []
                for item in result.get("content") or []:
                    if not isinstance(item, dict):
                        continue
                    if isinstance(item.get("text"), str):
                        content.append({"text": item["text"]})
                    elif "json" in item:
                        try:
                            json.dumps(item["json"], allow_nan=False)
                        except (TypeError, ValueError):
                            continue
                        content.append({"json": item["json"]})
                yield {"event": {"toolResult": {"toolUseId": tool_id, "status": result["status"],
                                               "result": content}}}


def build_bedrock_model(config, model_id: Optional[str], region_name: Optional[str]) -> BedrockModel:
    """Construct a BedrockModel from explicit args with config fallbacks."""
    final_model_id = model_id or config.model_id
    final_region = region_name or getattr(config, "region_name", None)

    kwargs: Dict[str, Any] = {"model_id": final_model_id}
    if final_region:
        kwargs["region_name"] = final_region

    # Raise the output ceiling above Strands' ~4096 default, which cuts long
    # answers off mid-sentence. Per runtime via MAX_TOKENS; 8192 is within every
    # supported model's ceiling.
    max_tokens = getattr(config, "max_tokens", 0)
    if max_tokens:
        kwargs["max_tokens"] = max_tokens

    # Attach a Bedrock Guardrail only when one is configured, so unconfigured
    # runs build the model exactly as before. Strands applies guardrailConfig on
    # every Converse call (and detects blocks / redacts mid-stream on its own)
    # whenever both id and version are set; redact behaviour is left at the
    # Strands defaults (input redacted, output blocked via the guardrail's own
    # blockedMessaging). guardrail_trace stays enabled so blocks are logged.
    guardrail_id = getattr(config, "guardrail_id", "")
    if guardrail_id:
        kwargs["guardrail_id"] = guardrail_id
        kwargs["guardrail_version"] = getattr(config, "guardrail_version", "DRAFT")
        kwargs["guardrail_trace"] = "enabled"
        # Input screening on the newest user message only (config.py says why).
        # Measured on Converse: a benign question after a turn the filter flags
        # came back `guardrail_intervened` with the whole history screened and
        # `end_turn` with only the newest message.
        kwargs["guardrail_latest_message"] = getattr(config, "guardrail_latest_message", True)
        # async, not Bedrock's default sync. In sync mode the guardrail buffers the
        # model's output in scan windows and only releases after each scan, which
        # held the first visible token back ~9s for a long answer (measured raw:
        # sync TTFT 9.4s vs async 1.8s on Haiku) and made the reply arrive in
        # bursts — the "한참 침묵 후 한꺼번에" the user saw. async streams tokens
        # immediately and scans in parallel; Strands still redacts mid-stream on a
        # block. The tradeoff is a brief window where flagged output can appear
        # before redaction, which is acceptable for this platform's guardrail use.
        kwargs["guardrail_stream_processing_mode"] = "async"

    # Prompt caching for the static prefix. The system prompt and the tool schemas
    # repeat verbatim on every turn, so a cachePoint after each lets Bedrock read
    # them back at ~1/10 the input rate instead of re-billing them — which is the
    # whole point of the cache-read tier the insights page counts
    # (`cacheReadInputTokens`), and why it was reading 0 until now: nothing put a
    # cachePoint in the request. Strands inserts those markers from these two
    # fields (`strands.models.bedrock`).
    #
    # Gated to Anthropic models on purpose. A cachePoint on a model that does not
    # support prompt caching is a Converse *validation error*, not a no-op — so we
    # only enable it where we know it is accepted (every model this platform runs is
    # Claude). When the prefix is below the model's per-checkpoint minimum
    # (Haiku 4.5: 4,096 tokens; Sonnet 4.5: 1,024) Bedrock silently skips the cache
    # and the call still succeeds, so there is nothing to size-check here — a small
    # agent simply gets no caching, a large one does.
    if getattr(config, "prompt_cache", False) and "anthropic" in final_model_id.lower():
        kwargs["cache_prompt"] = "default"
        kwargs["cache_tools"] = "default"

    # Anthropic extended thinking, off unless a budget is set (REASONING_BUDGET).
    # Strands has no dedicated thinking field, so it rides additional_request_fields
    # into Converse's additionalModelRequestFields, which is where Claude reads
    # {"thinking": {...}}. The model then streams its reasoning before the answer:
    # the frontend already renders those reasoningContent deltas, so the formerly
    # silent pre-first-token wait becomes visible thinking. It adds tokens and can
    # raise total latency — it does not lower it.
    reasoning_budget = getattr(config, "reasoning_budget", 0) or 0
    if reasoning_budget > 0:
        budget = max(reasoning_budget, MIN_REASONING_BUDGET)
        # budget_tokens must be strictly below max_tokens (thinking and the answer
        # share the output budget); keep room for the answer if they collide.
        ceiling = kwargs.get("max_tokens") or 8192
        if budget >= ceiling:
            budget = max(MIN_REASONING_BUDGET, ceiling - MIN_REASONING_BUDGET)
            kwargs["max_tokens"] = budget + MIN_REASONING_BUDGET
        kwargs["additional_request_fields"] = thinking_fields(final_model_id, budget)
        # Extended thinking requires temperature 1.0; top_p must be left unset
        # (this builder never sets it), so nothing else needs changing.
        kwargs["temperature"] = 1.0

    # After the budget block so it also replaces the plain adaptive form: these
    # models think by default, so this is needed with no budget set as well, and
    # naming adaptive thinking here asks for nothing they were not already doing.
    if _PRESERVED_THINKING_MODELS.search(final_model_id or ""):
        kwargs["additional_request_fields"] = copy.deepcopy(PRESERVED_THINKING_FIELDS)

    return BedrockModel(**kwargs)


# A builder takes (config, model, system_prompt, mcp_manager=, session_scope=) and
# returns an AgentRunner.
AgentBuilder = Callable[..., AgentRunner]
