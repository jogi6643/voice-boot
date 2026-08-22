"""Tool registry — schema-validated, timeout-bound, audit-logged (Part 7.2, 7.3).

Achha tool kaise design karein (doc se):
  * Ek tool = ek kaam. Naam aur description model ke liye likha jaaye.
  * Arguments typed aur validated — galat args andar pahunchne hi na paayein.
  * Timeout hamesha. Anant prateeksha voice mein call drop hai.
  * Error ko exception ki tarah nahi, data ki tarah lautao — taaki agent
    usko padhkar agla faisla le sake (retry, poochho, ya escalate).
  * Destructive tools (refund, disconnect) par human approval — registry
    khud batati hai kaunsa tool approval maangta hai.
  * Har call audit log mein: kaun, kya args, kya nateeja, kitna samay.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from pydantic import BaseModel, ValidationError

from app.config import get_settings
from app.logging_setup import get_logger, redact
from app.observability import tool_calls, tool_latency

log = get_logger("tools")


class ToolError(Exception):
    pass


@dataclass
class ToolResult:
    """Nateeja hamesha yahi shape — success ho ya fail."""

    ok: bool
    tool: str
    data: dict = field(default_factory=dict)
    error_code: str | None = None
    message: str = ""
    latency_ms: float = 0.0
    needs_approval: bool = False

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "tool": self.tool,
            "data": self.data,
            "error_code": self.error_code,
            "message": self.message,
            "latency_ms": round(self.latency_ms, 1),
        }


@dataclass
class Tool:
    name: str
    description: str  # model ise padhkar tay karta hai — insaan ke liye nahi
    args_model: type[BaseModel]
    fn: Callable[..., Awaitable[dict]]
    read_only: bool = True
    timeout_s: float | None = None

    def json_schema(self) -> dict:
        """Function calling / MCP tools/list — dono isi schema ko istemaal karte hain."""
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.args_model.model_json_schema(),
            "read_only": self.read_only,
        }


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}
        self.audit: list[dict] = []

    def register(self, tool: Tool) -> Tool:
        self._tools[tool.name] = tool
        return tool

    def tool(self, **kwargs):
        def deco(fn):
            self.register(Tool(fn=fn, **kwargs))
            return fn

        return deco

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def schemas(self, *, read_only: bool | None = None) -> list[dict]:
        return [
            t.json_schema()
            for t in self._tools.values()
            if read_only is None or t.read_only == read_only
        ]

    def requires_approval(self, name: str) -> bool:
        return name in get_settings().approval_tools

    async def call(
        self,
        name: str,
        args: dict,
        *,
        actor: str = "system",
        request_id: str = "-",
        approved: bool = False,
    ) -> ToolResult:
        s = get_settings()
        tool = self.get(name)
        if tool is None:
            return ToolResult(
                ok=False, tool=name, error_code="UNKNOWN_TOOL", message=f"{name} maujood nahi"
            )

        # Part 7.3 — sensitive action bina manzoori nahi
        if self.requires_approval(name) and not approved:
            return ToolResult(
                ok=False,
                tool=name,
                error_code="APPROVAL_REQUIRED",
                message="Is action ke liye insaan ki manzoori chahiye",
                needs_approval=True,
            )

        try:
            validated = tool.args_model(**args)
        except ValidationError as exc:
            tool_calls.labels(tool=name, outcome="bad_args").inc()
            return ToolResult(
                ok=False,
                tool=name,
                error_code="BAD_ARGS",
                message=str(exc.errors()[:2]),
            )

        timeout = tool.timeout_s or s.tool_timeout_seconds
        attempts = s.tool_max_retries + 1
        started = time.perf_counter()
        result = ToolResult(ok=False, tool=name, error_code="UNKNOWN")

        for attempt in range(attempts):
            try:
                data = await asyncio.wait_for(
                    tool.fn(**validated.model_dump()), timeout=timeout
                )
                result = ToolResult(ok=True, tool=name, data=data)
                break
            except asyncio.TimeoutError:
                result = ToolResult(
                    ok=False,
                    tool=name,
                    error_code="TOOL_TIMEOUT",
                    message=f"{name} {timeout}s mein jawab nahi diya",
                )
            except ToolError as exc:
                result = ToolResult(
                    ok=False, tool=name, error_code="TOOL_ERROR", message=str(exc)
                )
                break  # business error — retry bekaar
            except Exception as exc:  # noqa: BLE001 — kachcha error kabhi bahar nahi
                result = ToolResult(
                    ok=False, tool=name, error_code="TOOL_EXCEPTION", message=str(exc)
                )
            if attempt + 1 < attempts:
                await asyncio.sleep(0.15 * (attempt + 1))  # backoff

        result.latency_ms = (time.perf_counter() - started) * 1000
        tool_latency.labels(tool=name).observe(result.latency_ms / 1000)
        tool_calls.labels(tool=name, outcome="ok" if result.ok else (result.error_code or "err")).inc()

        entry = {
            "tool": name,
            "actor": actor,
            "request_id": request_id,
            "args": redact(str(validated.model_dump())),
            "ok": result.ok,
            "error_code": result.error_code,
            "latency_ms": round(result.latency_ms, 1),
            "read_only": tool.read_only,
        }
        self.audit.append(entry)
        log.info("tool_call", fields=entry)
        return result


registry = ToolRegistry()
