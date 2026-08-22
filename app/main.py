"""FastAPI app — AI service ka darwaza (Part 10.1, Part 11 probes, Part 14 metrics).

Endpoints (doc ki list ke hisaab se):
  POST /chat                  conversation turn
  POST /chat/stream           SSE streaming
  POST /agent/run             multi-step task with tools
  POST /agent/approve         human-in-the-loop approval (interrupt ke baad)
  POST /rag/query             retrieve + scores (debugging ke liye bhi)
  POST /rag/ingest            async ingest job
  WS   /voice/stream          realtime audio in/out (dev protocol)
  WS   /voice/twilio/stream   asli telephony media stream
  POST /voice/transcribe      batch STT
  POST /voice/synthesize      TTS
  GET  /health  /ready        liveness aur readiness — alag-alag
  GET  /metrics               Prometheus
"""

from __future__ import annotations

import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app import __version__
from app.api import chat, rag, telephony, voice_ws
from app.config import get_settings
from app.logging_setup import get_logger, new_request_id, request_id_var, setup_logging
from app.observability import http_latency, http_requests
from app.runtime import runtime
from app.schemas import HealthResponse, ReadyResponse

settings = get_settings()
setup_logging(settings.log_level)
log = get_logger("main")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Model/KB/Redis sab yahan connect hote hain — /ready tabhi true hoti hai
    await runtime.start()
    yield
    await runtime.stop()


app = FastAPI(
    title="Voice AI Service",
    version=__version__,
    description="Production voicebot — STT -> VAD -> LangGraph agent (RAG + tools) -> TTS",
    lifespan=lifespan,
)


@app.middleware("http")
async def observability_middleware(request: Request, call_next):
    """Correlation ID + metrics. Yahi har request ki kahani ka pehla panna hai."""
    rid = request.headers.get("X-Request-ID") or new_request_id()
    request_id_var.set(rid)
    started = time.perf_counter()
    route = request.url.path
    try:
        response = await call_next(request)
    except Exception as exc:  # noqa: BLE001 — kachcha stack trace kabhi bahar nahi
        log.error("unhandled_error", fields={"route": route, "error": str(exc)})
        http_requests.labels(route=route, method=request.method, status="500").inc()
        return JSONResponse(
            status_code=500,
            content={"code": "INTERNAL", "message": "kuch galat ho gaya", "request_id": rid},
        )
    elapsed = time.perf_counter() - started
    http_latency.labels(route=route).observe(elapsed)
    http_requests.labels(route=route, method=request.method, status=str(response.status_code)).inc()
    response.headers["X-Request-ID"] = rid
    return response


app.include_router(chat.router)
app.include_router(rag.router)
app.include_router(voice_ws.router)
app.include_router(telephony.router)


@app.get("/health", response_model=HealthResponse, tags=["ops"])
async def health() -> HealthResponse:
    """Liveness — process zinda hai? Ismein bahari dependency check NAHI hoti,
    warna Redis blip par Kubernetes aapke saare pods maar dega."""
    return HealthResponse(status="ok", version=__version__, env=settings.env)


@app.get("/ready", response_model=ReadyResponse, tags=["ops"])
async def ready() -> JSONResponse:
    """Readiness — traffic lene laayak hai? Tabhi true jab KB, agent aur tools
    taiyaar hon (Part 11 probes)."""
    body = ReadyResponse(
        ready=runtime.ready,
        checks={k: bool(v) for k, v in runtime.ready_checks.items()},
        detail={
            "chunks": str(len(runtime.store) if runtime.store else 0),
            "llm_provider": settings.llm_provider,
            "stt_provider": settings.stt_provider,
            "tts_provider": settings.tts_provider,
        },
    )
    return JSONResponse(status_code=200 if body.ready else 503, content=body.model_dump())


@app.get("/metrics", tags=["ops"])
async def metrics() -> PlainTextResponse:
    return PlainTextResponse(generate_latest().decode(), media_type=CONTENT_TYPE_LATEST)


@app.get("/", tags=["ops"])
async def root() -> dict:
    return {
        "service": "voice-ai-voicebot",
        "version": __version__,
        "docs": "/docs",
        "architecture": "telephony -> VAD -> STT -> LangGraph(RAG+tools+memory) -> LLM -> TTS",
    }
