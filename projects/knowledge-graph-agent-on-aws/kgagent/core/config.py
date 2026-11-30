"""Immutable agent configuration — loaded once at startup.

A frozen dataclass so configuration cannot drift after creation. Every value
comes from an environment variable, giving one deployment-time override
surface. Backend selection lives in ``backend.factory`` (``GRAPH_BACKEND`` /
``NEPTUNE_ENDPOINT``); the graph spec path is ``GRAPH_SPEC``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

DEFAULT_MODEL_ID = "global.anthropic.claude-opus-5-5"


def _optional_float(name: str) -> float | None:
    raw = os.environ.get(name, "").strip()
    return float(raw) if raw else None


@dataclass(frozen=True)
class AgentConfig:
    # Graph spec (graph.yaml) describing the data the agent answers over.
    spec_path: str

    # Model (Amazon Bedrock)
    model_id: str
    region: str
    max_tokens: int
    # None = do not send. Recent Claude models reject sampling parameters
    # (temperature/top_p) outright, so it is only sent when explicitly set.
    temperature: float | None

    # Query safety limits (applied by the tools and the backend)
    row_limit: int
    cypher_timeout_s: int
    max_tool_calls: int

    @classmethod
    def from_env(cls, spec_path: str | None = None) -> "AgentConfig":
        return cls(
            spec_path=spec_path or os.environ.get("GRAPH_SPEC", "graph.yaml"),
            model_id=os.environ.get("LLM_MODEL_ID", DEFAULT_MODEL_ID),
            region=os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1",
            max_tokens=int(os.environ.get("LLM_MAX_TOKENS", "16000")),
            temperature=_optional_float("LLM_TEMPERATURE"),
            row_limit=int(os.environ.get("GRAPH_ROW_LIMIT", "200")),
            cypher_timeout_s=int(os.environ.get("GRAPH_CYPHER_TIMEOUT_S", "30")),
            max_tool_calls=int(os.environ.get("AGENT_MAX_TOOL_CALLS", "20")),
        )
