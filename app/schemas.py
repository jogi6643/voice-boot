"""Pydantic request/response models (Part 10.1).

Fayda: galat payload endpoint ke andar pahunchta hi nahi, aur OpenAPI docs
apne aap ban jaate hain — doosri teams bina poochhe integrate kar leti hain.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=4000)
    language: str = "hi-IN"
    channel: str = Field(default="text", pattern="^(text|voice)$")
    customer_id: str = ""
    tenant_id: str = "default"


class ChatResponse(BaseModel):
    answer: str
    intent: str = "other"
    sources: list[str] = []
    needs_human: bool = False
    escalation_reason: str | None = None
    awaiting_approval: bool = False
    request_id: str
    latency_ms: float = 0.0
    trace: dict | None = None


class RagQueryRequest(BaseModel):
    query: str = Field(min_length=2, max_length=1000)
    top_k: int = Field(default=3, ge=1, le=10)
    channel: str = Field(default="text", pattern="^(text|voice)$")
    tenant_id: str = "default"


class RagHit(BaseModel):
    id: str
    score: float
    vector: float
    lexical: float
    source: str | None = None
    heading: str | None = None
    text: str


class RagQueryResponse(BaseModel):
    query: str
    strategy: str
    hits: list[RagHit]
    answer: str | None = None
    sources: list[str] = []
    request_id: str
    latency_ms: float


class IngestRequest(BaseModel):
    source: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=10)
    tenant_id: str = "default"
    doc_type: str = "policy"
    language: str = "hi-IN"


class IngestAccepted(BaseModel):
    """Bhaari kaam sync nahi — job ID lautao (Part 10.1 checklist)."""

    job_id: str
    status: str = "accepted"
    request_id: str


class JobStatus(BaseModel):
    job_id: str
    status: str
    chunks: int = 0
    error: str | None = None


class AgentRunRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)
    task: str = Field(min_length=2, max_length=2000)
    customer_id: str = ""
    tenant_id: str = "default"


class ApprovalRequest(BaseModel):
    session_id: str
    approved: bool = True
    approver: str = Field(min_length=1, max_length=64)
    note: str = ""


class HealthResponse(BaseModel):
    status: str
    version: str
    env: str


class ReadyResponse(BaseModel):
    ready: bool
    checks: dict[str, bool]
    detail: dict[str, str] = {}


class ErrorResponse(BaseModel):
    code: str
    message: str
    request_id: str
