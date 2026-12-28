import asyncio
import json
import socket
import sys
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent_studio.credentials import CredentialManager
from agent_studio.desktop import new_agent
from agent_studio.mcp_tools import ToolSessions, alias, discover
from agent_studio.runtime import REACT, REFLECTION, Runtime

CONFIG = {"code": "custom", "model": "mock", "url": "http://localhost/v1", "key": "", "stream": True}
SERVER = """
from mcp.server.fastmcp import FastMCP
app=FastMCP("fixture",log_level="ERROR")
@app.tool()
def double(value: int) -> int:
    return value*2
app.run()
"""


class StrategyTests(unittest.IsolatedAsyncioTestCase):
    async def test_reflection(self):
        responses = iter(["初稿", "修正数字", "最终答案"])
        seen = []
        events = []

        async def ask(model, messages, tools=None, token=None):
            seen.append((messages[-1]["content"], tools))
            answer = next(responses)
            if token:
                token(answer)
            return {"role": "assistant", "content": answer}

        runtime = Runtime(new_agent("测试", REFLECTION), CONFIG, ["clock"], lambda *e: events.append(e))
        with patch("agent_studio.runtime.ChatModel.ask", ask):
            self.assertEqual(await runtime.run([], "测试"), "最终答案")
        self.assertEqual([bool(t) for _, t in seen], [True, False, False])
        self.assertEqual([v for k, v in events if k == "token"], ["最终答案"])
        self.assertEqual(len(seen), 3)

    async def test_mcp_stdio(self):
        server = {
            "name": "本地",
            "transport": "stdio",
            "target": sys.executable,
            "args": ["-c", SERVER],
            "enabled": True,
            "id": "a",
        }
        server["tools"] = await discover(server)
        self.assertEqual(server["tools"][0]["name"], "double")
        key = alias(server, server["tools"][0])
        self.assertFalse(ToolSessions([server], []).schemas)
        self.assertFalse(ToolSessions([{**server, "enabled": False}], [key]).schemas)
        agent = new_agent("测试", REACT)
        agent["tools"] = [key]
        events = []

        async def ask(model, messages, tools=None, token=None):
            self.assertEqual(tools[0]["function"]["name"], key)
            if messages[-1]["role"] == "tool":
                self.assertEqual(messages[-1]["content"], "42")
                return {"role": "assistant", "content": "42"}
            return {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "t",
                        "type": "function",
                        "function": {"name": key, "arguments": json.dumps({"value": 21})},
                    }
                ],
            }

        runtime = Runtime(agent, CONFIG, [], lambda *event: events.append(event), [server])
        with patch("agent_studio.runtime.ChatModel.ask", ask):
            self.assertEqual(await runtime.run([], "double 21"), "42")
        self.assertTrue(any("MCP" in v for _, v in events))

    async def test_mcp_http(self):
        import uvicorn
        from mcp.server.fastmcp import FastMCP

        app = FastMCP("fixture", log_level="ERROR", stateless_http=True)

        @app.tool()
        def double(value: int) -> int:
            return value * 2

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            server = {
                "id": "b",
                "name": "HTTP",
                "transport": "http",
                "target": f"http://127.0.0.1:{port}/mcp",
                "args": [],
                "enabled": True,
            }
            endpoint = app.streamable_http_app()
            expected = {}

            async def protected(scope, receive, send):
                if scope["type"] == "http":
                    headers = dict(scope["headers"])
                    if any(headers.get(k) != v for k, v in expected.items()):
                        from starlette.responses import Response

                        return await Response(status_code=401)(scope, receive, send)
                return await endpoint(scope, receive, send)

            svc = uvicorn.Server(uvicorn.Config(protected, log_level="error", ws="none"))
            task = asyncio.create_task(svc.serve(sockets=[sock]))
            try:
                async with asyncio.timeout(15):
                    while not svc.started:
                        if task.done():
                            await task
                            self.fail("HTTP fixture stopped")
                        await asyncio.sleep(0.05)
                    server["tools"] = await discover(server)
                    key = alias(server, server["tools"][0])
                    async with ToolSessions([server], [key]) as tools:
                        self.assertIn("参数", await tools.call(key, "{}"))
                        self.assertEqual(await tools.call(key, '{"value":9}'), "18")
                        self.assertEqual(await tools.call(key, '{"value":8}'), "16")
                    with TemporaryDirectory() as folder:
                        mgr = CredentialManager(folder, {"mcp_servers": [server]}, lambda: True)
                        for mode, header, value in [
                            ("bearer", b"authorization", b"Bearer fixture"),
                            ("api_key", b"x-api-key", b"fixture"),
                        ]:
                            expected.clear()
                            expected[header] = value
                            cid = mgr.put(None, mode, mode, "X-API-Key", "fixture")
                            server.update(credential_id=cid, credential_target=server["target"])
                            server["tools"] = await discover(server, mgr)
                            async with ToolSessions([server], [key], mgr) as tools:
                                self.assertEqual(await tools.call(key, '{"value":7}'), "14")
                        mgr.secrets[cid] = "wrong"
                        with self.assertRaisesRegex(ValueError, "401"):
                            await discover(server, mgr)
                        with self.assertRaisesRegex(ValueError, "401"):
                            async with ToolSessions([server], [key], mgr) as tools:
                                await tools.call(key, '{"value":7}')
            finally:
                svc.should_exit = True
                await task
