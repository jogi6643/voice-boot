"""Teen partein: infra, AI pipeline, business (Part 14).

Yahan do cheezein hain —
 1. Prometheus metrics  : Part 14.1 ki table ka seedha code roop
 2. LatencyBudget       : Part 14.2 ka trace, per-call spans ke saath
"""

from __future__ import annotations

import time
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field

from prometheus_client import Counter, Gauge, Histogram

from app.logging_setup import get_logger

log = get_logger("obs")

# --- layer 1: infrastructure ---------------------------------------------
http_requests = Counter(
    "vb_http_requests_total", "HTTP requests", ["route", "method", "status"]
)
http_latency = Histogram(
    "vb_http_latency_seconds",
    "HTTP latency",
    ["route"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5),
)

# --- layer 2: AI pipeline ------------------------------------------------
stage_latency = Histogram(
    "vb_stage_latency_seconds",
    "Har pipeline stage ka latency (vad/stt/agent/rag/tool/llm/tts)",
    ["stage"],
    buckets=(0.05, 0.1, 0.2, 0.3, 0.5, 0.8, 1.2, 2, 5),
)
llm_tokens = Counter("vb_llm_tokens_total", "LLM tokens", ["direction", "model"])
llm_ttft = Histogram(
    "vb_llm_ttft_seconds",
    "Time to first token",
    buckets=(0.1, 0.2, 0.3, 0.5, 0.8, 1.5),
)
llm_cost_usd = Counter("vb_llm_cost_usd_total", "Anumanit LLM cost", ["model"])
rag_retrieved = Histogram(
    "vb_rag_chunks_retrieved", "Top-K chunks", buckets=(0, 1, 2, 3, 5, 10)
)
rag_no_context = Counter(
    "vb_rag_no_context_total", "Retrieval ne kuch relevant nahi diya"
)
rag_queries = Counter("vb_rag_queries_total", "RAG queries")
tool_calls = Counter("vb_tool_calls_total", "Tool calls", ["tool", "outcome"])
tool_latency = Histogram(
    "vb_tool_latency_seconds", "Tool latency", ["tool"], buckets=(0.1, 0.3, 0.5, 1, 2.5, 5)
)
agent_steps = Histogram(
    "vb_agent_steps", "Ek turn mein agent ke steps", buckets=(1, 2, 3, 4, 6, 10)
)
guardrail_blocks = Counter("vb_guardrail_blocks_total", "Guardrail ne jawab roka", ["reason"])

# --- layer 2b: voice specific (Part 9.2 latency budget) ------------------
time_to_first_audio = Histogram(
    "vb_time_to_first_audio_seconds",
    "User chup hone se pehli aawaz tak — sabse zaroori voice metric",
    buckets=(0.4, 0.6, 0.8, 1.0, 1.2, 1.5, 2.0, 3.0),
)
barge_ins = Counter("vb_barge_in_total", "User ne bot ko kaata")
stt_retries = Counter("vb_stt_retry_total", "Low confidence par dobara poochha")
active_calls = Gauge("vb_active_calls", "Is samay chal rahi calls")
call_duration = Histogram(
    "vb_call_duration_seconds", "Call ki lambai", buckets=(10, 30, 60, 120, 300, 600)
)

# --- layer 3: business (sabse keemti — Part 14.1) ------------------------
calls_total = Counter("vb_calls_total", "Kul calls")
calls_contained = Counter("vb_calls_contained_total", "Bot ne bina insaan hal ki")
escalations = Counter("vb_escalations_total", "Insaan ko transfer", ["reason"])
call_cost_usd = Histogram(
    "vb_call_cost_usd", "Per-call cost", buckets=(0.005, 0.01, 0.02, 0.05, 0.1, 0.25)
)


@dataclass
class Span:
    name: str
    started: float
    duration_ms: float = 0.0
    attrs: dict = field(default_factory=dict)


@dataclass
class LatencyBudget:
    """Ek turn ka poora trace — "yeh call dheemi kyun thi" ka data-backed jawab.

    Perceived latency = user chup hone se pehla audio chunk tak. Yahi
    number Part 9.2 mein < 1.2s rakhna hota hai.
    """

    request_id: str
    call_id: str = "-"
    turn: int = 0
    started: float = field(default_factory=time.perf_counter)
    spans: list[Span] = field(default_factory=list)
    first_audio_at: float | None = None
    user_stopped_at: float | None = None

    @contextmanager
    def span(self, name: str, **attrs):
        s = Span(name=name, started=time.perf_counter(), attrs=attrs)
        try:
            yield s
        finally:
            s.duration_ms = (time.perf_counter() - s.started) * 1000
            self.spans.append(s)
            stage_latency.labels(stage=name).observe(s.duration_ms / 1000)

    @asynccontextmanager
    async def aspan(self, name: str, **attrs):
        s = Span(name=name, started=time.perf_counter(), attrs=attrs)
        try:
            yield s
        finally:
            s.duration_ms = (time.perf_counter() - s.started) * 1000
            self.spans.append(s)
            stage_latency.labels(stage=name).observe(s.duration_ms / 1000)

    def mark_user_stopped(self, *, offset_ms: float = 0.0) -> None:
        """User ne bolna kab band kiya.

        Hume yeh endpoint detect hone par pata chalta hai, par asal mein user
        `endpoint_silence_ms` pehle chup ho gaya tha. Us offset ko ghatana
        zaroori hai, warna endpointing ka samay (budget ka sabse bada chhupa
        hua kharch — Part 9.2) metric se gayab ho jaata hai aur hum khud ko
        dhokha dete hain.
        """
        self.user_stopped_at = time.perf_counter() - offset_ms / 1000

    def record(self, name: str, duration_ms: float, **attrs) -> None:
        """Aisa stage jiska samay hume baad mein pata chalta hai (jaise endpointing)."""
        self.spans.append(
            Span(name=name, started=time.perf_counter(), duration_ms=duration_ms, attrs=attrs)
        )
        stage_latency.labels(stage=name).observe(duration_ms / 1000)

    def mark_first_audio(self) -> None:
        if self.first_audio_at is not None:
            return
        self.first_audio_at = time.perf_counter()
        base = self.user_stopped_at or self.started
        time_to_first_audio.observe(self.first_audio_at - base)

    @property
    def perceived_ms(self) -> float:
        if self.first_audio_at is None:
            return 0.0
        base = self.user_stopped_at or self.started
        return (self.first_audio_at - base) * 1000

    @property
    def total_ms(self) -> float:
        return (time.perf_counter() - self.started) * 1000

    def as_trace(self) -> dict:
        return {
            "request_id": self.request_id,
            "call_id": self.call_id,
            "turn": self.turn,
            "spans": [
                {"stage": s.name, "ms": round(s.duration_ms, 1), **s.attrs}
                for s in self.spans
            ],
            "perceived_ms": round(self.perceived_ms, 1),
            "total_ms": round(self.total_ms, 1),
        }

    def emit(self) -> None:
        """Ek turn = ek structured log line. Isse dashboards banti hain."""
        log.info("turn_trace", fields=self.as_trace())

    def pretty(self) -> str:
        """Part 14.2 jaisa human-readable trace — demo mein dikhane ke liye."""
        lines = [f"Request ID: {self.request_id} ({self.call_id}) turn={self.turn}"]
        for s in self.spans:
            attrs = " ".join(f"{k}={v}" for k, v in s.attrs.items())
            lines.append(f"  +- [{s.duration_ms:6.0f}ms] {s.name:<8} {attrs}")
        lines.append(
            f"  = kul {self.total_ms:.0f}ms, perceived (first audio tak) "
            f"{self.perceived_ms:.0f}ms"
        )
        return "\n".join(lines)
