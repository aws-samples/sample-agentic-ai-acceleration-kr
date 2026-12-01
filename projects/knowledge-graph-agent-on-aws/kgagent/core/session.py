"""Session — thin runtime container.

Holds the constructed Strands Agent and its backend. Does NOT create its own
dependencies — it receives them from :class:`SessionBuilder`. Closing the
session closes the graph backend.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from strands import Agent

from ..backend.base import GraphBackend


class Session:
    __slots__ = ("agent", "backend")

    def __init__(self, agent: Agent, backend: GraphBackend):
        self.agent = agent
        self.backend = backend

    def invoke(self, message: str, **kwargs) -> str:
        """Invoke the agent and return the full response text (blocking).

        Extra kwargs are passed as invocation_state, accessible in tools via
        tool_context.invocation_state.
        """
        return str(self.agent(message, **kwargs))

    def invoke_result(self, message: str, **kwargs):
        """Invoke the agent and return the full ``AgentResult``.

        Unlike :meth:`invoke` (which stringifies to just the text), this exposes
        ``result.metrics`` — including ``accumulated_usage`` (real input/output/
        total token counts, and cache read/write on Bedrock) — so callers can
        record true token cost instead of estimating it.
        """
        return self.agent(message, **kwargs)

    async def stream_async(self, message: str, **kwargs) -> AsyncIterator[Any]:
        """Yield all agent events (text chunks, tool calls, tool results)."""
        async for event in self.agent.stream_async(message, **kwargs):
            yield event

    def close(self) -> None:
        self.backend.close()
