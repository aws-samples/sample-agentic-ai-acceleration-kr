"""Concise retry when a response is truncated at ``max_tokens``.

The defect it fixes: when a model call stops on ``max_tokens``, the Strands
event loop raises ``MaxTokensReachedException`` and the caller gets no answer
at all — an eval records a null output that zeroes every evaluator, and a user
sees an error. The truncated text is usually tool-call preamble, so salvaging
it is worthless; the answer was never generated.

Fix: an ``InvokeModelStage`` middleware (Strands' supported mechanism for
retrying a stage). It passes the model stream through untouched; if the call
ends on ``max_tokens``, it swallows that result and re-runs the call ONCE with
a short, content-neutral instruction — you hit the length limit, answer
concisely within ~N words using what you already have — added both to the
system prompt (after the cached prefix, so the cache still hits) and to the
last user message. A user-turn note alone is not enough: measured on a
"explain thoroughly, with a table" question it was ignored and the retry
truncated again; the system-prompt copy plus an explicit word cap is what makes
the model shorten. The instruction exists only in that retried request — it is
never written into the agent's conversation history — and a second truncation
is passed through unchanged so the retry cannot loop.

Cost: neutral to lower. It replaces a discarded truncated response with one
concise answer and does nothing on calls that end normally.
"""

from __future__ import annotations

import copy
import logging

from strands.middleware import InvokeModelStage, ModelStopReason

logger = logging.getLogger(__name__)

RETRY_INSTRUCTION = (
    "Your previous response was cut off at the maximum output length. Do not call more "
    "tools. Answer the original question again, concisely, in at most {words} words "
    "(key facts, numbers and names only; no long tables), in the language of the user's "
    "question, using what you already gathered. This length limit overrides any request "
    "for a long or exhaustive answer."
)


def _word_cap(model) -> int:
    """A word budget that fits comfortably inside the model's max_tokens."""
    try:
        max_tokens = int((model.get_config() or {}).get("max_tokens") or 4000)
    except Exception:
        max_tokens = 4000
    # Leave room for thinking and tokenization overhead (~1.3 tokens/word).
    return max(60, int(max_tokens * 0.3))


def _with_instruction(messages: list, instruction: str) -> list:
    """Copy *messages* with the retry instruction appended to the last user turn.

    Appended as an extra text block (not a new message) because the Bedrock
    Converse API requires user/assistant turns to alternate.
    """
    out = copy.deepcopy(messages)
    if out and out[-1].get("role") == "user":
        out[-1].setdefault("content", []).append({"text": instruction})
    else:
        out.append({"role": "user", "content": [{"text": instruction}]})
    return out


def _system_with_instruction(system_prompt, instruction: str):
    """Append the instruction AFTER the existing system blocks (cache prefix intact)."""
    if isinstance(system_prompt, list):
        return [*copy.deepcopy(system_prompt), {"text": instruction}]
    if isinstance(system_prompt, str) and system_prompt:
        return f"{system_prompt}\n\n{instruction}"
    return instruction


async def concise_retry_on_max_tokens(context, next_fn):
    """Wrap-phase middleware for :data:`InvokeModelStage`."""
    async for event in next_fn(context):
        if isinstance(event, ModelStopReason) and event.stop_reason == "max_tokens":
            logger.info("[MaxTokensRetry] response truncated at max_tokens — retrying once, concise mode.")
            instruction = RETRY_INSTRUCTION.format(words=_word_cap(context.model))
            retry_ctx = context.replace(
                messages=_with_instruction(context.messages, instruction),
                system_prompt=_system_with_instruction(context.system_prompt, instruction),
            )
            async for retry_event in next_fn(retry_ctx):
                yield retry_event
            return
        yield event


def install_max_tokens_retry(agent) -> None:
    """Register the retry middleware on *agent*."""
    agent.add_middleware(InvokeModelStage, concise_retry_on_max_tokens)
