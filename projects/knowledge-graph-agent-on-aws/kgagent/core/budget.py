"""ToolBudgetHook — a deterministic ceiling on tool calls per user turn.

Why: tool-call counts on graph QA are heavily right-skewed. Most questions
take 2-5 calls, but a small tail runs away — the agent re-derives,
second-guesses and re-queries — and those runaway turns cost several times the
median without getting better answers. A prompt nudge ("stop when you have
enough") suppresses genuinely needed calls as often as wasteful ones; a hook is
a harder mechanism: the model calls tools freely up to the budget, then is made
to answer with what it has.

Mechanism (Strands ``BeforeToolCallEvent``): count tool calls in one
invocation; past the budget, set ``event.cancel_tool`` to a stop instruction.
Strands returns it as an error tool result the model reads on its next turn, so
it stops calling tools and answers. The counter resets on every new user turn
(``BeforeInvocationEvent``), so a multi-turn chat gets a fresh budget per turn.
"""

from __future__ import annotations

import logging

from strands.hooks import BeforeInvocationEvent, BeforeToolCallEvent, HookProvider, HookRegistry

logger = logging.getLogger(__name__)

_STOP_MESSAGE = (
    "Tool-call budget of {budget} reached. Do NOT call any more tools. Answer the user "
    "now, in the language of their question, using only the information already gathered, "
    "and say briefly if anything could not be checked."
)


class ToolBudgetHook(HookProvider):
    """Cap tool calls per invocation, then make the model answer.

    Args:
        max_tool_calls: hard ceiling. Calls beyond this are cancelled with an
            instruction to stop and answer. A value <= 0 disables the hook.
    """

    def __init__(self, max_tool_calls: int):
        self._budget = int(max_tool_calls)
        self._count = 0

    def register_hooks(self, registry: HookRegistry, **_: object) -> None:
        registry.add_callback(BeforeInvocationEvent, self._on_invocation_start)
        registry.add_callback(BeforeToolCallEvent, self._on_before_tool_call)

    def _on_invocation_start(self, _event: BeforeInvocationEvent) -> None:
        self._count = 0

    def _on_before_tool_call(self, event: BeforeToolCallEvent) -> None:
        if self._budget <= 0:
            return
        self._count += 1
        if self._count > self._budget:
            event.cancel_tool = _STOP_MESSAGE.format(budget=self._budget)
            logger.info(
                "[ToolBudget] call #%d exceeds budget %d — cancelling %r, forcing an answer.",
                self._count,
                self._budget,
                event.tool_use.get("name", "?"),
            )
