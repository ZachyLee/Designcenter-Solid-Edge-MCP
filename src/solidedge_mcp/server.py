"""Solid Edge MCP Server entry point."""

from __future__ import annotations

import contextlib
import weakref
from collections.abc import AsyncIterator
from importlib.metadata import PackageNotFoundError, version

from fastmcp import FastMCP
from fastmcp.server.dependencies import _current_server

from solidedge_mcp.backends.logging import configure_logging
from solidedge_mcp.prompts import SERVER_INSTRUCTIONS
from solidedge_mcp.tools import register_tools


def _package_version() -> str:
    try:
        return version("solidedge-mcp")
    except PackageNotFoundError:  # running from a source tree without install
        return "0.0.0"


class QuietFastMCP(FastMCP):
    """FastMCP without its background task worker, which no tool here uses.

    The worker wakes about 200 times a second. Next to a long Solid Edge step it fought the
    COM thread for the Python lock: reading a tree of 6,067 parts took over 60 s, not 33 s.
    """

    @contextlib.asynccontextmanager
    async def _docket_lifespan(self) -> AsyncIterator[None]:
        token = _current_server.set(weakref.ref(self))
        try:
            yield
        finally:
            _current_server.reset(token)


def create_server() -> FastMCP:
    """Build a fully registered server instance (used by main() and tests)."""
    configure_logging()
    server = QuietFastMCP(
        "Solid Edge MCP Server",
        instructions=SERVER_INSTRUCTIONS,
        version=_package_version(),
        website_url="https://github.com/ZachyLee/Designcenter-Solid-Edge-MCP",
    )
    register_tools(server)
    return server


mcp = create_server()


def main() -> None:
    """Entry point for the MCP server (stdio transport)."""
    mcp.run()


if __name__ == "__main__":
    main()
