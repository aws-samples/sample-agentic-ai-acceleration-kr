"""Production entrypoint — Amazon Bedrock AgentCore Runtime.

The builder (and the graph spec) is created once at container start; the
session (agent + graph backend connection pool) is built lazily on the first
request and reused, so requests do not reconnect to the graph.

Payload: ``{"prompt": "..."}``. Streams a small JSON event protocol:

    {"type": "text", "text": "..."}                        answer text, as generated
    {"type": "tool_use", "name": "...", "input": {...}}     each tool call the agent makes
    {"type": "result", "text": "...", "usage": {...}}       final answer + token usage
    {"type": "error", "error": "..."}

Raw Strands events are NOT forwarded: they carry Python object reprs, metrics,
traces and the full tool results (graph data) — hundreds of KB for a one-line
answer, and internals a caller should not see.

Run locally without AgentCore via ``kgagent ask`` / ``kgagent chat`` instead.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from bedrock_agentcore.runtime import BedrockAgentCoreApp

from .core.builder import SessionBuilder
from .core.config import AgentConfig
from .core.session import Session

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

_builder: SessionBuilder | None = None
_session: Session | None = None


@asynccontextmanager
async def lifespan(app):
    global _builder, _session
    _builder = SessionBuilder(AgentConfig.from_env())
    _ = _builder.spec  # fail fast on a bad graph.yaml, before taking traffic
    logger.info("Container ready (graph spec %r).", _builder.spec.name)
    yield
    if _session is not None:
        _session.close()


app = BedrockAgentCoreApp(lifespan=lifespan)


def to_client_events(event: dict):
    """Map one Strands stream event to zero or more client events."""
    if not isinstance(event, dict):
        return
    text = event.get("data")
    if isinstance(text, str) and text:
        yield {"type": "text", "text": text}
    message = event.get("message")
    if isinstance(message, dict) and message.get("role") == "assistant":
        for block in message.get("content") or []:
            tool_use = block.get("toolUse") if isinstance(block, dict) else None
            if tool_use:
                yield {"type": "tool_use", "name": tool_use.get("name"), "input": tool_use.get("input")}
    result = event.get("result")
    if result is not None:
        metrics = getattr(result, "metrics", None)
        usage = dict(getattr(metrics, "accumulated_usage", None) or {})
        yield {"type": "result", "text": str(result), "usage": usage}


@app.entrypoint
async def agent_invocation(payload, context):
    global _session
    prompt = ((payload or {}).get("prompt") or "").strip()
    if not prompt:
        yield {"type": "error", "error": "No prompt provided"}
        return
    if _session is None:
        assert _builder is not None, "lifespan did not initialize the builder"
        _session = _builder.build()
    try:
        async for event in _session.stream_async(prompt):
            for out in to_client_events(event):
                yield out
    except Exception as e:  # surface a clean error instead of a broken stream
        logger.exception("invocation failed")
        yield {"type": "error", "error": f"{type(e).__name__}: {e}"}


if __name__ == "__main__":
    app.run()
