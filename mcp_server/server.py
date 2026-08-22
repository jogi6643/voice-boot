"""MCP server — ek baar likho, sab clients istemaal karein (Part 10.2).

Yeh server wahi business tools expose karta hai jo voicebot ka agent istemaal
karta hai. Fayda: analytics assistant, IDE aur voicebot — teeno ek hi server se
jude, aur naya tool jodne par teeno ko apne aap mil jaata hai.

Security (doc ka checklist):
  * Read-only aur write server alag — yahan MCP_ROLE=read se write tools band
  * User identity/authorization MCP layer tak pass hoti hai (X-Actor header)
  * Har tool call audit log mein
  * Destructive tools (create_refund) par human approval — server manzoori
    ke bina chalne nahi deta

Chalayein:  uvicorn mcp_server.server:app --port 9200
Transport: JSON-RPC over HTTP (doc ka "HTTP/SSE" wala remote transport).
"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI, Header, Request

from app.config import get_settings
from app.logging_setup import get_logger, setup_logging
from app.tools import business  # noqa: F401 — import se tools register hote hain
from app.tools.registry import registry

setup_logging(get_settings().log_level)
log = get_logger("mcp.server")

ROLE = os.getenv("MCP_ROLE", "read")  # "read" | "write" — least privilege
KB_DIR = Path(get_settings().kb_dir)

app = FastAPI(title="voicebot-mcp-server", version="1.0.0")


def _visible_tools() -> list[dict]:
    if ROLE == "write":
        return registry.schemas()
    return registry.schemas(read_only=True)


def _resources() -> list[dict]:
    """Resources = padhne laayak data jise context mein daala ja sake."""
    if not KB_DIR.exists():
        return []
    return [
        {
            "uri": f"policy://{p.relative_to(KB_DIR).as_posix()}",
            "name": p.stem.replace("-", " "),
            "mimeType": "text/markdown",
        }
        for p in sorted(KB_DIR.rglob("*.md"))
    ]


PROMPTS = [
    {
        "name": "summarize_call",
        "description": "Call transcript ka 3-line saaransh — escalation note ke liye",
        "arguments": [{"name": "transcript", "required": True}],
    }
]


@app.post("/mcp")
async def rpc(request: Request, x_actor: str = Header(default="anonymous")) -> dict:
    body = await request.json()
    rpc_id, method, params = body.get("id"), body.get("method"), body.get("params") or {}

    def ok(result: dict) -> dict:
        return {"jsonrpc": "2.0", "id": rpc_id, "result": result}

    def err(code: int, message: str) -> dict:
        return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": code, "message": message}}

    if method == "initialize":
        return ok(
            {
                "protocolVersion": "2024-11-05",
                "serverInfo": {"name": "voicebot-mcp", "version": "1.0.0", "role": ROLE},
                "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
            }
        )

    if method == "tools/list":
        return ok({"tools": _visible_tools()})

    if method == "resources/list":
        return ok({"resources": _resources()})

    if method == "resources/read":
        uri = params.get("uri", "")
        rel = uri.replace("policy://", "")
        path = (KB_DIR / rel).resolve()
        if not str(path).startswith(str(KB_DIR.resolve())) or not path.exists():
            return err(-32602, "resource nahi mila")
        return ok(
            {"contents": [{"uri": uri, "mimeType": "text/markdown", "text": path.read_text()}]}
        )

    if method == "prompts/list":
        return ok({"prompts": PROMPTS})

    if method == "tools/call":
        name = params.get("name", "")
        args = params.get("arguments") or {}
        tool = registry.get(name)
        if tool is None or (ROLE != "write" and not tool.read_only):
            return err(-32601, f"tool '{name}' is server par uplabdh nahi (role={ROLE})")
        approved = params.get("_approved", False)
        result = await registry.call(name, args, actor=x_actor, approved=approved)
        return ok(
            {
                "content": [{"type": "text", "text": result.message or "ok"}],
                "structuredContent": result.data if result.ok else result.to_dict(),
                "isError": not result.ok,
            }
        )

    return err(-32601, f"method '{method}' support nahi hai")


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "role": ROLE, "tools": len(_visible_tools())}
