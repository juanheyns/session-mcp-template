"""The MCP server: every registered tool, over stdio.

    claude mcp add myservice -- myservice-mcp

Write tools are only offered when writes are on when the server starts.
Each call runs in a worker thread, so a slow request or a silent refresh does not block
other calls.
"""
import asyncio
import functools

from mcp.server.fastmcp import FastMCP

from . import settings
from . import builtin as _builtin  # noqa: F401 - registers whoami and list_accounts (first, so they list first)
from .. import tools as _service_tools  # noqa: F401 - registers the service's tools
from . import state
from .registry import TOOLS


def _async(fn):
    @functools.wraps(fn)  # FastMCP reads the signature and the docstring through __wrapped__
    async def call(*args, **kwargs):
        return await asyncio.to_thread(fn, *args, **kwargs)
    return call


def build() -> FastMCP:
    writes = state.writes_enabled()
    instructions = settings.INSTRUCTIONS + ("" if writes else " Writes are off: no tool here changes anything.")
    mcp = FastMCP(settings.NAME, instructions=instructions, log_level="WARNING")
    for name, fn in TOOLS.items():
        if fn.write and not writes:
            continue
        mcp.tool(name=name)(_async(fn))
    return mcp


def main():
    build().run()


if __name__ == "__main__":
    main()
