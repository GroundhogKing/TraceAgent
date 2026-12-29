"""MCP tool discovery and lazy, per-run sessions. No connection at app startup."""

import hashlib
import json
import re
from contextlib import AsyncExitStack
from datetime import timedelta
from urllib.parse import urlsplit

import httpx


def validate_server(server):
    target = server["target"]
    if not server["name"] or not target:
        raise ValueError("请填写服务名称和连接目标。")
    if server["transport"] == "stdio":
        if not isinstance(server["args"], list) or not all(
            isinstance(arg, str) for arg in server["args"]
        ):
            raise ValueError("启动参数应为 JSON 字符串数组。")
        return
    url = urlsplit(target)
    if (
        server["transport"] != "http"
        or not url.hostname
        or url.port == 0
        or url.username is not None
        or url.query
        or url.fragment
        or any(c.isspace() or c in "\\@" for c in target)
        or not (
            url.scheme == "https"
            or (url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"})
        )
    ):
        raise ValueError("请填写无凭据、无查询参数的 HTTPS 地址。本机可用 HTTP。")


def connection_error(exc, fallback):
    if isinstance(exc, BaseExceptionGroup):
        for child in exc.exceptions:
            reason = connection_error(child, None)
            if reason:
                return reason
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        return {
            401: "MCP 认证失败（401），请检查凭据。",
            403: "MCP 拒绝访问（403），请检查权限。",
            404: "MCP 地址不存在（404）。",
        }.get(code, f"MCP 请求失败（HTTP {code}）。")
    return fallback


async def connect(stack, server, credentials=None):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from mcp.client.streamable_http import streamable_http_client

    validate_server(server)
    if server.get("credential_id") and credentials is None:
        raise ValueError("缺少 MCP 认证管理器。")
    headers = credentials.headers(server) if credentials else {}
    if server["transport"] == "stdio":
        transport = stdio_client(StdioServerParameters(command=server["target"], args=server["args"]))
    else:

        async def check_target(request):
            if request.url != httpx.URL(server["target"]):
                raise ValueError("认证地址不允许重定向。")

        http = await stack.enter_async_context(
            httpx.AsyncClient(
                timeout=30,
                follow_redirects=False,
                headers=headers,
                event_hooks={"request": [check_target]} if headers else None,
            )
        )
        transport = streamable_http_client(server["target"], http_client=http)
    streams = await stack.enter_async_context(transport)
    session = await stack.enter_async_context(
        ClientSession(*streams[:2], read_timeout_seconds=timedelta(seconds=30))
    )
    await session.initialize()
    return session


async def catalog(session):
    from mcp.types import PaginatedRequestParams

    tools = {}
    cursor = None
    seen = set()
    while True:
        page = (
            await session.list_tools(params=PaginatedRequestParams(cursor=cursor))
            if cursor
            else await session.list_tools()
        )
        for item in page.tools:
            if item.name in tools:
                raise ValueError("MCP 服务返回重名工具。")
            tools[item.name] = {
                "name": item.name,
                "description": item.description or item.name,
                "schema": item.inputSchema,
            }
        cursor = page.nextCursor
        if not cursor:
            return tools
        if cursor in seen:
            raise ValueError("MCP 工具列表分页异常。")
        seen.add(cursor)


async def discover(server, credentials=None):
    validate_server(server)
    if server.get("credential_id"):
        if not credentials:
            raise ValueError("缺少 MCP 认证管理器。")
        credentials.headers(server)
    try:
        async with AsyncExitStack() as stack:
            session = await connect(stack, server, credentials)
            tools = list((await catalog(session)).values())
            if credentials and server.get("credential_id"):
                payload = json.dumps(tools, ensure_ascii=False)
                if credentials.redact(server, payload) != payload:
                    raise ValueError("服务返回了认证凭据。")
            return tools
    except Exception as exc:
        raise ValueError(
            connection_error(exc, "MCP 连接或工具发现失败，请检查服务路径、参数和协议。")
        ) from exc


def alias(server, tool):
    # Changing a tool definition invalidates its previous agent grants.
    payload = json.dumps([server["id"], tool], sort_keys=True).encode()
    suffix = hashlib.sha256(payload).hexdigest()[:16]
    return "mcp_" + re.sub("[^a-zA-Z0-9_-]", "_", tool["name"])[:42] + "_" + suffix


class ToolSessions:
    def __init__(self, servers, allowed, credentials=None):
        self.credentials = credentials
        self.keep_full = False
        self.stack = AsyncExitStack()
        self.sessions = {}
        self.entries = {}
        self.schemas = []
        for server in servers:
            if not server["enabled"]:
                continue
            for tool in server["tools"]:
                name = alias(server, tool)
                if name not in allowed:
                    continue
                self.entries[name] = (server, tool)
                self.schemas.append(
                    {
                        "type": "function",
                        "function": {
                            "name": name,
                            "description": f"{server['name']} / {tool['name']} · {tool['description']}",
                            "parameters": tool["schema"],
                        },
                    }
                )
        self.names = self.entries.keys()

    def label(self, name):
        server, tool = self.entries[name]
        return server["name"] + " / " + tool["name"]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        try:
            await self.stack.aclose()
        except ExceptionGroup as exc:
            # Streamable HTTP can surface POST failures only when the task group exits.
            reason = connection_error(exc, None)
            if reason:
                raise ValueError(reason) from exc
            raise

    async def call(self, name, raw):
        from jsonschema import Draft202012Validator
        from referencing import Registry

        if name not in self.entries:
            return "工具错误：未授权此 MCP 工具"
        server, tool = self.entries[name]
        try:
            args = json.loads(raw)
            if not isinstance(args, dict) or not Draft202012Validator(
                tool["schema"], registry=Registry()
            ).is_valid(args):
                return "工具错误：MCP 参数与定义不符"
        except Exception:  # noqa: BLE001 - invalid or unsupported external schemas
            return "工具错误：无法解析 MCP 参数或定义"
        try:
            key = server["id"]
            if key not in self.sessions:
                session = await connect(self.stack, server, self.credentials)
                self.sessions[key] = (session, await catalog(session))
            session, current = self.sessions[key]
            if current.get(tool["name"]) != tool:
                raise ValueError("MCP 工具已变更，请在工具中心重新发现并授权。")
            response = await session.call_tool(tool["name"], args)
            text = "\n".join(item.text for item in response.content if item.type == "text")
            if not text and response.structuredContent is not None:
                text = json.dumps(response.structuredContent, ensure_ascii=False)
            if self.credentials:
                text = self.credentials.redact(server, text)
            return ("工具错误：" if response.isError else "") + (text or "未返回文本或结构化内容")[
                : None if self.keep_full else 20000
            ]
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(connection_error(exc, "MCP 调用失败，请检查服务及工具配置。")) from exc
