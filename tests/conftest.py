"""Test fixtures — mock backend in-process, agent bina network.

Poora system offline chalta hai: LLM/STT/TTS mock, embeddings local,
backend REST in-process ASGI transport par. Isliye CI mein koi key nahi chahiye.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# ---------------------------------------------------------------------------
# Tests hermetic hone chahiye: developer ki .env ya machine par chal rahi Redis
# se nateeja nahi badalna chahiye. 6399 jaanbujhkar band port hai — isliye
# checkpointer MemorySaver par girta hai aur har run saaf state se shuru hota hai.
#
# Yeh block app imports se PEHLE chalna zaroori hai, kyunki Settings env padhti
# hai aur get_settings() lru_cache'd hai. Bina iske asli Redis mein pichhle run
# ki conversation reh jaati hai aur loop-detection jaise checks trigger ho jaate
# hain — yani test flaky nahi, jhoote ho jaate hain.
# ---------------------------------------------------------------------------
os.environ["REDIS_URL"] = "redis://127.0.0.1:6399/15"
os.environ["API_KEYS"] = "dev-key"
os.environ["LLM_PROVIDER"] = "mock"
os.environ["STT_PROVIDER"] = "mock"
os.environ["TTS_PROVIDER"] = "mock"
os.environ["EMBEDDING_PROVIDER"] = "local"
os.environ["MCP_ENABLED"] = "false"
# Retrieval knobs bhi pin — developer ki .env mein RETRIEVAL_TOP_K ya
# RERANK_ENABLED_* badla ho to test ka nateeja badal jaata hai. Tests ko
# default behaviour par assert karna chahiye, machine ke config par nahi.
os.environ["RETRIEVAL_TOP_K"] = "3"
os.environ["RERANK_ENABLED_VOICE"] = "false"
os.environ["RERANK_ENABLED_TEXT"] = "true"
os.environ["MIN_RELEVANCE_SCORE"] = "0.25"

from app.agent.graph import VoiceAgent
from app.config import Settings
from app.rag.embeddings import build_embedder
from app.rag.ingest import load_kb
from app.rag.retriever import HybridRetriever
from app.rag.store import VectorStore
from app.tools import business
from app.tools.registry import registry


@pytest.fixture
def settings() -> Settings:
    return Settings(
        env="local",
        llm_provider="mock",
        stt_provider="mock",
        tts_provider="mock",
        embedding_provider="local",
        kb_dir="data/kb",
        tool_timeout_seconds=2.0,
        filler_after_ms=200,
    )


@pytest.fixture
def store(settings) -> VectorStore:
    s = VectorStore(build_embedder(settings))
    load_kb(s, settings.kb_dir, settings)
    return s


@pytest.fixture
def retriever(store, settings) -> HybridRetriever:
    return HybridRetriever(store, settings)


@pytest_asyncio.fixture
async def backend_client(monkeypatch):
    """Mock enterprise backend ko in-process chalao — koi port nahi."""
    from mock_backend.main import app as backend_app

    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=backend_app), base_url="http://backend"
    )
    monkeypatch.setattr(business, "http", lambda: client)
    yield client
    await client.aclose()


@pytest_asyncio.fixture
async def agent(retriever, settings, backend_client) -> VoiceAgent:
    a = VoiceAgent(retriever=retriever, tools=registry, settings=settings)
    await a.start()
    return a
