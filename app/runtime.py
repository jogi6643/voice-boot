"""Ek jagah bana hua application runtime — DI container jaisa.

Kyun: FastAPI routes, WebSocket gateway, eval scripts aur tests — sabko wahi
agent, retriever aur store chahiye. Ek hi jagah banane se readiness probe
sach bolti hai (Part 11: ready tabhi jab model/vector DB connection ban chuka ho).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from app.agent.graph import VoiceAgent
from app.agent.memory import SessionMemory
from app.config import Settings, get_settings
from app.llm.client import BaseLLM, build_llm
from app.logging_setup import get_logger
from app.rag.embeddings import build_embedder
from app.rag.ingest import load_kb
from app.rag.retriever import HybridRetriever
from app.rag.store import VectorStore
from app.tools import business  # noqa: F401 — import se tools register hote hain
from app.tools.mcp_client import MCPClient
from app.tools.registry import registry
from app.agent.prompts import FALLBACKS
from app.voice.stt import BaseSTT, build_stt
from app.voice.tts import BaseTTS, TTSCache, build_tts

log = get_logger("runtime")


@dataclass
class Runtime:
    settings: Settings = field(default_factory=get_settings)
    store: VectorStore | None = None
    retriever: HybridRetriever | None = None
    agent: VoiceAgent | None = None
    memory: SessionMemory | None = None
    llm: BaseLLM | None = None
    mcp: MCPClient | None = None
    jobs: dict = field(default_factory=dict)
    ready_checks: dict = field(default_factory=dict)
    # Process-wide TTS cache — pod start par bhar jaata hai (Part 9.4)
    tts_cache: TTSCache = field(default_factory=TTSCache)

    async def start(self) -> None:
        s = self.settings

        # 1. knowledge base — vector DB connection banna "ready" ki shart hai
        embedder = build_embedder(s)
        self.store = VectorStore(embedder)
        stats = await asyncio.to_thread(load_kb, self.store, s.kb_dir, s)
        self.retriever = HybridRetriever(self.store, s)
        self.ready_checks["vector_store"] = len(self.store) > 0

        # 2. LLM
        self.llm = build_llm(s)
        self.ready_checks["llm"] = True

        # 3. tools (MCP optional)
        self.mcp = MCPClient(s) if s.mcp_enabled else None
        self.ready_checks["tools"] = len(registry.names()) > 0

        # 4. agent + checkpointer (Redis)
        self.agent = VoiceAgent(
            retriever=self.retriever, tools=registry, llm=self.llm, settings=s, mcp=self.mcp
        )
        await self.agent.start()
        self.ready_checks["agent"] = self.agent.graph is not None

        # 5. session memory
        self.memory = SessionMemory(s)
        self.ready_checks["redis"] = await self.memory.connect()

        # 6. Baar-baar bole jaane wale vaakya pod start par cache — greeting,
        # filler, hold, error. Per-call prewarm greeting ko block kar deta hai.
        warm = build_tts(s, self.tts_cache)
        await warm.prewarm(
            [
                FALLBACKS["greeting"],
                FALLBACKS["filler"],
                FALLBACKS["handoff"],
                FALLBACKS["silence"],
                FALLBACKS["goodbye"],
                FALLBACKS["stt_unclear"],
                FALLBACKS["out_of_scope"],
            ]
        )
        self.ready_checks["tts_cache"] = len(self.tts_cache) > 0

        log.info(
            "runtime_started",
            fields={
                **stats,
                "llm_provider": s.llm_provider,
                "stt_provider": s.stt_provider,
                "tts_provider": s.tts_provider,
                "mcp_enabled": s.mcp_enabled,
                "tools": registry.names(),
            },
        )

    async def stop(self) -> None:
        from app.tools.business import close_http

        if self.memory:
            await self.memory.close()
        if self.mcp:
            await self.mcp.aclose()
        await close_http()

    # Har call ko apna STT/TTS instance milta hai (streaming session stateful hai)
    def new_stt(self) -> BaseSTT:
        return build_stt(self.settings)

    def new_tts(self) -> BaseTTS:
        # Cache share hoti hai, TTS session nahi
        return build_tts(self.settings, self.tts_cache)

    @property
    def ready(self) -> bool:
        # Redis prod mein zaroori hai par local demo block nahi karta
        required = ("vector_store", "llm", "agent", "tools")
        return all(self.ready_checks.get(k) for k in required)


runtime = Runtime()
