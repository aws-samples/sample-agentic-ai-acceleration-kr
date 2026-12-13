"""Streamable-HTTP MCP transport on the mcp 2.x API.

mcp 2.x replaced `streamablehttp_client(url, headers=..., httpx_client_factory=...)`
with `streamable_http_client(url, http_client=...)`, and its HTTP stack is httpx2.
Callers keep the 1.x call shape through this one function, so only this module
knows the 2.x names.
"""

from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Callable, Dict, Optional

from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client


@asynccontextmanager
async def streamablehttp_client(
    url: str,
    headers: Optional[Dict[str, str]] = None,
    httpx_client_factory: Optional[Callable[..., Any]] = None,
) -> AsyncIterator[Any]:
    """Open a streamable-HTTP transport and yield its (read, write) streams.

    `httpx_client_factory(headers=...)` builds the httpx2 client (the SigV4 factory
    passes its own signing hook). Without one, the MCP default timeouts apply.
    The client is entered here, not by `streamable_http_client`: a caller-provided
    client is never closed by the transport, so this context owns its lifetime.
    """
    client = (
        httpx_client_factory(headers=headers)
        if httpx_client_factory is not None
        else create_mcp_http_client(headers=headers)
    )
    async with client, streamable_http_client(url, http_client=client) as streams:
        yield streams
