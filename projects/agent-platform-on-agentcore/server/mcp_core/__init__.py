"""
MCP (Model Context Protocol) core utilities shared by API routes and services.

There is deliberately no client built from a caller-supplied server config
here: the stdio client that ran a config's `command`/`args` was removed along
with the MCP inspector. Sessions go through app_session against registry records.
"""
from .utils import MCPUtils

__all__ = ["MCPUtils"]
