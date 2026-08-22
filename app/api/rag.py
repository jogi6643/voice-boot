"""/rag/query, /rag/ingest, /rag/jobs (Part 3, Part 5, Part 10.1)."""

from __future__ import annotations

import asyncio
import time
import uuid

from fastapi import APIRouter, BackgroundTasks, Depends

from app.deps import Principal, correlation_id, rate_limit, verify_token
from app.logging_setup import get_logger
from app.rag.ingest import ingest_text
from app.runtime import runtime
from app.schemas import (
    IngestAccepted,
    IngestRequest,
    JobStatus,
    RagHit,
    RagQueryRequest,
    RagQueryResponse,
)

router = APIRouter(prefix="/rag", tags=["rag"])
log = get_logger("api.rag")


@router.post("/query", response_model=RagQueryResponse)
async def query(
    req: RagQueryRequest,
    principal: Principal = Depends(verify_token),
    request_id: str = Depends(correlation_id),
) -> RagQueryResponse:
    """Retrieval ka debugging endpoint — scores dikhte hain.

    Kharab RAG jawab debug karne ka pehla kadam yahi hai (Part 5.4): pehle
    dekho retrieval mein evidence aaya ki nahi, tab generation par jao.
    """
    await rate_limit(principal)
    assert runtime.retriever is not None
    started = time.perf_counter()
    result = await asyncio.to_thread(
        runtime.retriever.retrieve,
        req.query,
        channel=req.channel,
        filters={"tenant_id": principal.tenant_id or req.tenant_id},
        top_k=req.top_k,
    )
    return RagQueryResponse(
        query=req.query,
        strategy=result.strategy,
        hits=[RagHit(**h.to_dict()) for h in result.hits],
        sources=result.sources(),
        request_id=request_id,
        latency_ms=round((time.perf_counter() - started) * 1000, 1),
    )


@router.post("/ingest", response_model=IngestAccepted, status_code=202)
async def ingest(
    req: IngestRequest,
    background: BackgroundTasks,
    principal: Principal = Depends(verify_token),
    request_id: str = Depends(correlation_id),
) -> IngestAccepted:
    """Bhaari kaam HTTP request mein nahi — job ID lautao (Part 10.1).

    Production mein yeh SQS par jaata hai aur alag worker ingest karta hai;
    yahan BackgroundTasks usi shape ka chhota roop hai.
    """
    job_id = f"job_{uuid.uuid4().hex[:10]}"
    runtime.jobs[job_id] = {"job_id": job_id, "status": "queued", "chunks": 0}

    def work() -> None:
        try:
            runtime.jobs[job_id]["status"] = "running"
            chunks = ingest_text(
                runtime.store,
                req.text,
                source=req.source,
                metadata={
                    "tenant_id": principal.tenant_id or req.tenant_id,
                    "doc_type": req.doc_type,
                    "language": req.language,
                },
            )
            runtime.jobs[job_id].update(status="done", chunks=len(chunks))
            log.info("ingest_done", fields={"job_id": job_id, "chunks": len(chunks)})
        except Exception as exc:  # noqa: BLE001
            runtime.jobs[job_id].update(status="failed", error=str(exc))
            log.error("ingest_failed", fields={"job_id": job_id, "error": str(exc)})

    background.add_task(work)
    return IngestAccepted(job_id=job_id, request_id=request_id)


@router.get("/jobs/{job_id}", response_model=JobStatus)
async def job_status(
    job_id: str, principal: Principal = Depends(verify_token)
) -> JobStatus:
    job = runtime.jobs.get(job_id, {"job_id": job_id, "status": "unknown"})
    return JobStatus(**job)


@router.get("/stats")
async def stats(principal: Principal = Depends(verify_token)) -> dict:
    store = runtime.store
    return {
        "chunks": len(store) if store else 0,
        "embed_version": store.model_version if store else None,
        "sources": sorted({c.metadata.get("source", "?") for c in (store.chunks if store else [])}),
    }
