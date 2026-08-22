"""MCP client — agent ke tools MCP server se aayein (Part 10.2).

Flow (doc): LLM function calling se tay karta hai "get_order_status chahiye"
-> agent MCP client ke zariye MCP server se tool chalwata hai -> MCP server
andar se maujooda REST API call karta hai -> nateeja model tak.

Transport: JSON-RPC over HTTP. Yahan minimal implementation hai taaki project
bina extra dependency chale; official `mcp` SDK (stdio/SSE) drop-in replacement hai.
MCP_ENABLED=false rakhein to agent seedha local registry istemaal karta hai —
yahi doc ki salaah hai jab tools sirf ek hi app ke liye hon.
"""

from __future__ import annotations

import httpx

from app.config import Settings, get_settings
from app.logging_setup import get_logger
from app.tools.registry import ToolResult

log = get_logger("mcp")


class MCPClient:
    def __init__(self, settings: Settings | None = None) -> None:
        self.s = settings or get_settings()
        self._client = httpx.AsyncClient(timeout=self.s.tool_timeout_seconds)
        self._id = 0
        self._tools_cache: list[dict] | None = None

    async def _rpc(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        payload = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}}
        resp = await self._client.post(self.s.mcp_server_url, json=payload)
        resp.raise_for_status()
        body = resp.json()
        if "error" in body:
            raise RuntimeError(body["error"].get("message", "mcp error"))
        return body.get("result", {})

    async def list_tools(self, *, refresh: bool = False) -> list[dict]:
        """Runtime discovery — REST/function-calling se yahi asli farak hai."""
        if self._tools_cache is None or refresh:
            result = await self._rpc("tools/list")
            self._tools_cache = result.get("tools", [])
        return self._tools_cache

    async def list_resources(self) -> list[dict]:
        return (await self._rpc("resources/list")).get("resources", [])

    async def read_resource(self, uri: str) -> str:
        result = await self._rpc("resources/read", {"uri": uri})
        contents = result.get("contents", [])
        return contents[0].get("text", "") if contents else ""

    async def call_tool(self, name: str, args: dict, *, request_id: str = "-") -> ToolResult:
        try:
            result = await self._rpc("tools/call", {"name": name, "arguments": args})
        except Exception as exc:  # noqa: BLE001
            log.warning("mcp_call_failed", fields={"tool": name, "error": str(exc)})
            return ToolResult(ok=False, tool=name, error_code="MCP_ERROR", message=str(exc))
        if result.get("isError"):
            return ToolResult(
                ok=False,
                tool=name,
                error_code="TOOL_ERROR",
                message=str(result.get("content", "")),
            )
        return ToolResult(ok=True, tool=name, data=result.get("structuredContent", {}))

    async def aclose(self) -> None:
        await self._client.aclose()
