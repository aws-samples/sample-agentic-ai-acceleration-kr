"""Core agent assembly: config, builder, session, conversation manager, guardrails.

Exports are resolved lazily so that importing ``kgagent.core.config`` (which the
tools do) does not import the builder, which itself imports the tools.
"""

from importlib import import_module

_EXPORTS = {
    "AgentConfig": ".config",
    "SessionBuilder": ".builder",
    "Session": ".session",
    "CacheSafeConversationManager": ".conversation",
    "ContextManagerConfig": ".conversation",
}

__all__ = list(_EXPORTS)


def __getattr__(name: str):
    if name in _EXPORTS:
        return getattr(import_module(_EXPORTS[name], __name__), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
