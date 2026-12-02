"""Optional stdio MCP facade. Delegates all authorization to the HTTP gateway."""

import asyncio
import json
import os
import urllib.request
from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server
from .gateway import OPERATIONS, parameters

server = Server("arc-mock")


@server.list_tools()
async def tools():
    return [
        types.Tool(
            name=op,
            description=f"{op} a campaign-scoped synthetic CPU trial",
            inputSchema=parameters(op),
        )
        for op in OPERATIONS
    ]


@server.call_tool()
async def invoke(name, arguments):
    if name not in OPERATIONS:
        raise ValueError("unknown operation")
    port = int(os.environ.get("ARC_MOCK_PORT", "8766"))
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/{name}",
        data=json.dumps(arguments).encode(),
        headers={"Authorization": "Bearer " + os.environ["ARC_MOCK_TOKEN"]},
    )

    # Never send loopback authorization to an environment proxy or redirect.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(req, timeout=5) as reply:
        return [types.TextContent(type="text", text=reply.read(65536).decode())]


async def main():
    async with stdio_server() as (r, w):
        await server.run(r, w, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
