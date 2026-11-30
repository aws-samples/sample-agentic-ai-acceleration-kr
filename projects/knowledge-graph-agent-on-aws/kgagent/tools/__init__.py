"""Tool registry — assembles the agent's tool set from the graph spec.

Topology: one agent, a small set of GENERIC tools that mirror the graph's
structure (find, inspect, expand, chain, connect, count), the hierarchy tools
when the spec declares a hierarchy, the spec's own query tools, and a read-only
Cypher fallback. That is 7-9 built-in tools plus whatever the spec adds — well
under the ~15-20 where tool selection degrades and deferred loading would be
needed. Keep spec query tools few and sharply described.

Tools are built with closure factories so the backend, spec and config are
captured once and never appear in model-facing signatures.
"""

from __future__ import annotations

from strands.hooks import BeforeInvocationEvent, HookProvider, HookRegistry

from ..backend.base import GraphBackend
from ..core.config import AgentConfig
from ..spec import GraphSpec, SpecError
from ._common import Ctx, QueryCache
from .aggregate import make_aggregate_tool
from .cypher_tool import make_cypher_tool
from .explore import make_explore_tools
from .hierarchy import make_hierarchy_tools
from .query_tools import make_query_tools
from .search import make_search_tool

BUILTIN_TOOL_NAMES = (
    "search_nodes",
    "get_node",
    "get_neighbors",
    "traverse",
    "find_paths",
    "count_nodes",
    "navigate",
    "get_subtree",
    "run_readonly_cypher",
)


class QueryCacheHook(HookProvider):
    """Clears the per-request query cache at the start of every user request."""

    def __init__(self, cache: QueryCache):
        self.cache = cache

    def register_hooks(self, registry: HookRegistry, **_: object) -> None:
        registry.add_callback(BeforeInvocationEvent, lambda _event: self.cache.clear())


def make_tools(backend: GraphBackend, spec: GraphSpec, config: AgentConfig, cache: QueryCache | None = None) -> list:
    """Return the full tool list bound to *backend*, *spec* and *config*.

    Pass a :class:`QueryCache` (and register :class:`QueryCacheHook` on the agent)
    to serve repeated identical queries within one request from memory.
    """
    clash = [t.name for t in spec.query_tools if t.name in BUILTIN_TOOL_NAMES]
    if clash:
        raise SpecError(f"query tool names collide with built-in tools: {clash}")
    ctx = Ctx(backend, spec, config, cache)
    tools: list = [make_search_tool(ctx), *make_explore_tools(ctx), make_aggregate_tool(ctx)]
    if spec.hierarchy:
        tools += make_hierarchy_tools(ctx)
    tools += make_query_tools(ctx)
    tools.append(make_cypher_tool(backend, config, cache))
    return tools


__all__ = ["make_tools", "BUILTIN_TOOL_NAMES", "QueryCache", "QueryCacheHook"]
