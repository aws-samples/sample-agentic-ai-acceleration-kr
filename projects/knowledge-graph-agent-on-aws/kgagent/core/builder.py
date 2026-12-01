"""SessionBuilder — assembles the graph agent with overridable steps.

Each ``_build_*`` method handles one concern and can be overridden in a
subclass without rewriting the pipeline (the eval harness subclasses it to add
OTEL trace attributes).

Extension points:
    _build_spec                  — load the graph spec (graph.yaml)
    _build_backend               — construct the pluggable GraphBackend
    _build_tools                 — generic + hierarchy + spec-defined tools
    _build_system_prompt         — role + tool guide + schema, rendered from the spec
    _build_model                 — Bedrock model with prompt caching
    _build_conversation_manager  — context pressure management strategy
    _build_hooks                 — HookProvider instances (e.g. HITL gates)
    _install_middleware          — stage middleware (e.g. the max-tokens retry)
    _build_agent                 — assemble the Strands Agent
"""

from __future__ import annotations

import hashlib
import logging
import os

from strands import Agent
from strands.models.bedrock import BedrockModel, CacheConfig

from ..backend import GraphBackend, make_backend
from ..prompts.system import build_system_prompt
from ..spec import GraphSpec, load_spec
from ..tools import QueryCache, QueryCacheHook, make_tools
from .config import AgentConfig
from .conversation import CacheSafeConversationManager, ContextManagerConfig
from .session import Session

logger = logging.getLogger(__name__)


class SessionBuilder:
    """Constructs a :class:`Session` with all dependencies wired up."""

    def __init__(self, config: AgentConfig, spec: GraphSpec | None = None):
        self.config = config
        self._spec = spec
        self._query_cache: QueryCache | None = None

    @property
    def spec(self) -> GraphSpec:
        if self._spec is None:
            self._spec = self._build_spec()
        return self._spec

    def build(self) -> Session:
        backend = self._build_backend()
        tools = self._build_tools(backend)
        agent = self._build_agent(tools=tools, hooks=self._build_hooks())
        self._install_middleware(agent)
        logger.info("Graph agent session created for spec %r (%d tools).", self.spec.name, len(tools))
        return Session(agent, backend)

    # ── overridable steps ───────────────────────────────────────────

    def _build_spec(self) -> GraphSpec:
        return load_spec(self.config.spec_path)

    def _build_backend(self) -> GraphBackend:
        """Neptune when NEPTUNE_ENDPOINT / GRAPH_BACKEND=neptune is set, else Neo4j."""
        return make_backend()

    def _build_tools(self, backend: GraphBackend) -> list:
        """Generic + hierarchy + spec query tools, sharing a per-request query cache
        (``KGAGENT_QUERY_CACHE=0`` to disable)."""
        if os.environ.get("KGAGENT_QUERY_CACHE", "1") == "1":
            self._query_cache = QueryCache()
        return make_tools(backend, self.spec, self.config, self._query_cache)

    def _build_system_prompt(self, tools: list) -> str:
        names = [getattr(t, "tool_name", None) or getattr(t, "__name__", "") for t in tools]
        return build_system_prompt(self.spec, tool_names=names)

    def _build_model(self) -> BedrockModel:
        """Bedrock model with automatic prompt caching.

        ``CacheConfig(strategy="auto")`` caches the longest stable prefix (tool
        definitions + system prompt). The boto client uses **adaptive** retries:
        a bare client does not retry transient connection drops / read timeouts
        inside one invocation, and adaptive mode also rate-limits client-side
        under throttling, which matters when an eval runs cases in parallel.
        """
        from botocore.config import Config as BotocoreConfig

        boto_cfg = BotocoreConfig(
            retries={"max_attempts": int(os.environ.get("KGAGENT_BEDROCK_RETRIES", "8")), "mode": "adaptive"},
            connect_timeout=10,
            read_timeout=300,
        )
        kwargs: dict = {
            "model_id": self.config.model_id,
            "region_name": self.config.region,
            "max_tokens": self.config.max_tokens,
            "boto_client_config": boto_cfg,
        }
        strategy = cache_strategy(self.config.model_id, os.environ.get("LLM_CACHE_STRATEGY", ""))
        if strategy != "off":
            kwargs["cache_config"] = CacheConfig(strategy=strategy)
        if self.config.temperature is not None:
            kwargs["temperature"] = self.config.temperature
        return BedrockModel(**kwargs)

    def _build_conversation_manager(self) -> CacheSafeConversationManager | None:
        """Three-tier context pressure manager. Return None for Strands' default."""
        return CacheSafeConversationManager(
            ContextManagerConfig(cache_ttl_minutes=5.0, keep_recent=5, trigger_threshold=15)
        )

    def _build_hooks(self) -> list:
        """``ToolBudgetHook`` caps runaway tool loops (``KGAGENT_TOOL_BUDGET=1`` to enable)."""
        from .budget import ToolBudgetHook

        hooks: list = []
        if self._query_cache is not None:
            hooks.append(QueryCacheHook(self._query_cache))
        if os.environ.get("KGAGENT_TOOL_BUDGET", "0") == "1":
            hooks.append(ToolBudgetHook(self.config.max_tool_calls))
        return hooks

    def _install_middleware(self, agent: Agent) -> None:
        """Concise retry on max_tokens truncation (``KGAGENT_MAXTOKEN_RETRY=0`` to disable)."""
        if os.environ.get("KGAGENT_MAXTOKEN_RETRY", "1") == "1":
            from .recovery import install_max_tokens_retry

            install_max_tokens_retry(agent)

    def _build_agent(self, tools: list, hooks: list) -> Agent:
        system_prompt = self._build_system_prompt(tools)
        kwargs: dict = {
            "model": self._build_model(),
            "tools": tools,
            "system_prompt": system_prompt,
            "callback_handler": None,
            # Tag every span with the spec and a prompt version, so traces (and
            # evals) can be split by prompt revision when you change it.
            "trace_attributes": {
                "kgagent.spec": self.spec.name,
                "llm.prompt_template.version": prompt_version(system_prompt),
                "llm.model_id": self.config.model_id,
            },
        }
        if hooks:
            kwargs["hooks"] = hooks
        conversation_mgr = self._build_conversation_manager()
        if conversation_mgr:
            kwargs["conversation_manager"] = conversation_mgr
        return Agent(**kwargs)


def prompt_version(system_prompt: str) -> str:
    """Short content hash of the rendered system prompt — changes iff the prompt does."""
    return hashlib.sha256(system_prompt.encode("utf-8")).hexdigest()[:12]


def cache_strategy(model_id: str, override: str = "") -> str:
    """Prompt-cache strategy for *model_id*: ``auto`` | ``anthropic`` | ``off``.

    Strands' ``auto`` strategy enables caching only when it recognizes a Claude
    model from the model ID. An **application inference profile ARN** (used for
    cost allocation) does not contain the model name, so ``auto`` silently turns
    caching OFF and every request pays full price for the long, static prompt
    prefix. For ARNs we assume Claude and use the explicit ``anthropic`` strategy;
    set ``LLM_CACHE_STRATEGY=off`` if the profile points at a non-Claude model.
    """
    override = override.strip().lower()
    if override in ("auto", "anthropic", "off"):
        return override
    low = model_id.lower()
    if "claude" in low or "anthropic" in low:
        return "auto"
    if low.startswith("arn:"):
        logger.info("Model %s is an ARN; using explicit 'anthropic' cache strategy.", model_id)
        return "anthropic"
    return "auto"
