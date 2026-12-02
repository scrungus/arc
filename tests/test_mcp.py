import sys
import tempfile
import threading
import unittest

from arc_lab.core import Lab
from arc_lab.gateway import server

try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
except ImportError:
    ClientSession = None


@unittest.skipUnless(ClientSession, "optional MCP SDK is not installed")
class MCP(unittest.IsolatedAsyncioTestCase):
    async def test_stdio_to_scoped_gateway(self):
        with tempfile.TemporaryDirectory() as temp:
            lab = Lab(temp)
            try:
                c = lab.create(b"# MCP mock", "count")
                lab.configure(c, "count", 1, "mock")
                lab.action(c, "approve", lab.verify(c))
                token = "m" * 32
                gateway = server(temp, c, token, 0)
                threading.Thread(target=gateway.serve_forever, daemon=True).start()
                try:
                    params = StdioServerParameters(
                        command=sys.executable,
                        args=["-m", "arc_lab.mcp_server"],
                        env={
                            "ARC_MOCK_TOKEN": token,
                            "ARC_MOCK_PORT": str(gateway.server_port),
                        },
                    )
                    async with (
                        stdio_client(params) as (r, w),
                        ClientSession(r, w) as session,
                    ):
                        await session.initialize()
                        self.assertEqual(len((await session.list_tools()).tools), 6)
                        response = await session.call_tool("check", {"method": "index"})
                        self.assertFalse(response.isError)
                        self.assertIn("trial_units", response.content[0].text)
                finally:
                    gateway.shutdown()
                    gateway.server_close()
            finally:
                lab.db.close()
