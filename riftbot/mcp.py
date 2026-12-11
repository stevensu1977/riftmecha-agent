"""Rift Mecha uses JSON-RPC over POST and a separate game event stream."""

import itertools
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx


class McpError(Exception):
    """An HTTP or protocol failure."""


class TransientError(McpError):
    """A read can be tried again after a connection or upstream failure."""


class ToolError(McpError):
    """The MCP server rejected a tool call."""


class McpClient:
    def __init__(self, http: httpx.AsyncClient, room: str, commander: str):
        self.http = http
        self.params = {"room": room, "commander": commander}
        self.ids = itertools.count(1)

    @staticmethod
    def check_http(response: httpx.Response) -> None:
        status = response.status_code
        if status in (502, 503, 504):
            raise TransientError(f"HTTP {status}，检查 Rift Mecha hub 是否运行")
        if status in (401, 403):
            raise McpError(f"HTTP {status}，请检查 /account 的 MCP 令牌")
        if not response.is_success:
            raise McpError(f"HTTP {status}（{response.request.url.path}）")

    async def rpc(
        self, method: str, params: dict | None = None, *, notify: bool = False
    ) -> dict:
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        if not notify:
            message["id"] = next(self.ids)
        try:
            response = await self.http.post("/mcp", params=self.params, json=message)
        except httpx.TransportError as error:
            raise TransientError(
                f"{method} 连接失败（{type(error).__name__}）"
            ) from error
        self.check_http(response)
        if notify:
            return {}
        try:
            reply = response.json()
        except ValueError as error:
            raise McpError(f"{method} 返回了非 JSON 的响应") from error
        if (
            not isinstance(reply, dict)
            or reply.get("jsonrpc") != "2.0"
            or reply.get("id") != message["id"]
        ):
            raise McpError(f"{method} 的 JSON-RPC 响应格式不正确")
        if "error" in reply:
            raise McpError(
                f"{method}: {reply['error'].get('message', 'JSON-RPC error')}"
            )
        if not isinstance(reply.get("result"), dict):
            raise McpError(f"{method} 缺少 result 对象")
        return reply["result"]

    async def initialize(self) -> dict:
        info = await self.rpc(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "riftmecha-agent", "version": "0.1.0"},
            },
        )
        await self.rpc("notifications/initialized", notify=True)
        return info

    async def call(self, name: str, arguments: dict | None = None) -> dict:
        result = await self.rpc(
            "tools/call", {"name": name, "arguments": arguments or {}}
        )
        content = result.get("structuredContent")
        if not isinstance(content, dict):
            # The current hub puts a JSON object inside the MCP text block.
            body = "\n".join(
                block.get("text", "")
                for block in result.get("content", [])
                if block.get("type") == "text"
            )
            try:
                content = json.loads(body)
            except ValueError:
                content = {"error": body} if result.get("isError") else None
        if not isinstance(content, dict):
            raise McpError(f"{name} 的工具结果缺少 JSON 对象")
        if result.get("isError") or "error" in content:
            raise ToolError(f"{name}: {content.get('error') or 'tool error'}")
        return content

    async def events(self, path: str) -> AsyncIterator[tuple[str, dict]]:
        timeout = httpx.Timeout(5.0, read=35.0)  # The hub sends a heartbeat every 15 s.
        async with self.http.stream(
            "GET",
            path,
            params=self.params,
            headers={"Accept": "text/event-stream"},
            timeout=timeout,
        ) as response:
            self.check_http(response)
            if not response.headers.get("content-type", "").startswith(
                "text/event-stream"
            ):
                raise McpError("事件流没有返回 text/event-stream")
            name, lines = "message", []
            async for line in response.aiter_lines():
                if not line:
                    if lines:
                        try:
                            data = json.loads("\n".join(lines))
                        except ValueError as error:
                            raise McpError("事件流返回了无效的 JSON") from error
                        if isinstance(data, dict):
                            yield name, data
                    name, lines = "message", []
                else:
                    field, _, value = line.partition(":")
                    if field == "event":
                        name = value.removeprefix(" ")
                    elif field == "data":
                        lines.append(value.removeprefix(" "))
