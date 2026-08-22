"""/chat, /chat/stream, /agent/run, /agent/approve (Part 10.1)."""

from __future__ import annotations

import json
import time

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse

from app.agent.prompts import FALLBACKS
from app.deps import Principal, correlation_id, rate_limit, verify_token
from app.logging_setup import get_logger
from app.observability import LatencyBudget
from app.runtime import runtime
from app.schemas import (
    AgentRunRequest,
    ApprovalRequest,
    ChatRequest,
    ChatResponse,
)

router = APIRouter(tags=["chat"])
log = get_logger("api.chat")


@router.post("/chat", response_model=ChatResponse)
async def chat(
    req: ChatRequest,
    principal: Principal = Depends(verify_token),
    request_id: str = Depends(correlation_id),
) -> ChatResponse:
    await rate_limit(principal)
    assert runtime.agent is not None
    started = time.perf_counter()
    budget = LatencyBudget(request_id=request_id, call_id=req.session_id)

    base = runtime.agent.seed_state(
        call_id=req.session_id,
        request_id=request_id,
        channel=req.channel,
        language=req.language,
        customer_id=req.customer_id,
        tenant_id=principal.tenant_id or req.tenant_id,
    )
    try:
        result = await runtime.agent.arun(
            thread_id=req.session_id, user_text=req.message, base=base, budget=budget
        )
    except Exception as exc:  # noqa: BLE001 — kachcha stack trace bahar nahi
        log.error("chat_failed", fields={"error": str(exc)})
        raise HTTPException(
            status_code=503,
            detail={"code": "AGENT_ERROR", "message": "AI service abhi uplabdh nahi", "request_id": request_id},
        ) from exc

    if runtime.memory:
        await runtime.memory.save(req.session_id, result.state)
    budget.emit()

    # Graph sensitive action se pehle ruk gaya — user ko khaali jawab nahi,
    # saaf message milna chahiye (voice path mein session yahi bolta hai).
    answer = result.answer or (FALLBACKS["approval_needed"] if result.interrupted else "")
    return ChatResponse(
        answer=answer,
        intent=result.state.get("intent", "other"),
        sources=result.sources,
        needs_human=result.needs_human or result.interrupted,
        escalation_reason=result.state.get("escalation_reason")
        or ("refund_needs_approval" if result.interrupted else None),
        awaiting_approval=result.interrupted,
        request_id=request_id,
        latency_ms=round((time.perf_counter() - started) * 1000, 1),
        trace=budget.as_trace(),
    )


@router.post("/chat/stream")
async def chat_stream(
    req: ChatRequest,
    principal: Principal = Depends(verify_token),
    request_id: str = Depends(correlation_id),
) -> StreamingResponse:
    """SSE — token/vaakya streaming. Voice gateway isi ka WebSocket roop hai."""
    await rate_limit(principal)
    assert runtime.agent is not None
    import asyncio

    queue: asyncio.Queue = asyncio.Queue()
    base = runtime.agent.seed_state(
        call_id=req.session_id,
        request_id=request_id,
        channel=req.channel,
        language=req.language,
        customer_id=req.customer_id,
        tenant_id=principal.tenant_id or req.tenant_id,
    )
    task = asyncio.create_task(
        runtime.agent.arun(
            thread_id=req.session_id, user_text=req.message, base=base, queue=queue
        )
    )

    async def gen():
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=0.05)
                while not queue.empty():
                    sentence = await queue.get()
                    if sentence:
                        yield f"data: {json.dumps({'sentence': sentence}, ensure_ascii=False)}\n\n"
                if done:
                    break
            result = await task
            while not queue.empty():
                sentence = await queue.get()
                if sentence:
                    yield f"data: {json.dumps({'sentence': sentence}, ensure_ascii=False)}\n\n"
            payload = {
                "done": True,
                "answer": result.answer,
                "sources": result.sources,
                "needs_human": result.needs_human,
                "awaiting_approval": result.interrupted,
                "request_id": request_id,
            }
            yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
        except Exception as exc:  # noqa: BLE001
            log.error("stream_failed", fields={"error": str(exc)})
            yield f"data: {json.dumps({'error': 'STREAM_FAILED', 'request_id': request_id})}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


@router.post("/agent/run", response_model=ChatResponse)
async def agent_run(
    req: AgentRunRequest,
    principal: Principal = Depends(verify_token),
    request_id: str = Depends(correlation_id),
) -> ChatResponse:
    """Multi-step task — tools ke saath. Wahi graph, text channel par."""
    return await chat(
        ChatRequest(
            session_id=req.session_id,
            message=req.task,
            channel="text",
            customer_id=req.customer_id,
            tenant_id=req.tenant_id,
        ),
        principal=principal,
        request_id=request_id,
    )


@router.post("/agent/approve", response_model=ChatResponse)
async def approve(
    req: ApprovalRequest,
    principal: Principal = Depends(verify_token),
    request_id: str = Depends(correlation_id),
) -> ChatResponse:
    """Human-in-the-loop — interrupt ke baad graph wahin se aage (Part 6.4).

    Refund/disconnection jaise action ka poora audit trail yahin banta hai:
    kaun ne approve kiya, kab, kis session par.
    """
    assert runtime.agent is not None
    state = await runtime.agent.state_of(req.session_id)
    if not state:
        raise HTTPException(
            status_code=404,
            detail={"code": "NO_SESSION", "message": "session state nahi mila", "request_id": request_id},
        )
    log.info(
        "approval_decision",
        fields={
            "session_id": req.session_id,
            "approved": req.approved,
            "approver": req.approver,
            "note": req.note,
            "tenant": principal.tenant_id,
        },
    )
    if not req.approved:
        return ChatResponse(
            answer="Yeh request approve nahi hui. Main aapko team se jod raha hoon.",
            needs_human=True,
            escalation_reason="approval_denied",
            request_id=request_id,
        )
    result = await runtime.agent.aresume(thread_id=req.session_id, approved=True)
    return ChatResponse(
        answer=result.answer,
        intent=result.state.get("intent", "other"),
        sources=result.sources,
        needs_human=result.needs_human,
        request_id=request_id,
    )


@router.get("/sessions/{session_id}")
async def get_session(
    session_id: str,
    principal: Principal = Depends(verify_token),
    request_id: str = Depends(correlation_id),
) -> dict:
    assert runtime.agent is not None
    state = await runtime.agent.state_of(session_id)
    stored = await runtime.memory.load(session_id) if runtime.memory else {}
    return {"session_id": session_id, "graph_state": _safe(state), "stored": stored}


@router.delete("/sessions/{session_id}")
async def delete_session(
    session_id: str,
    principal: Principal = Depends(verify_token),
    request_id: str = Depends(correlation_id),
) -> dict:
    """DPDP/GDPR — user ke paas delete ka adhikaar hai (Part 8.3)."""
    if runtime.memory:
        await runtime.memory.delete(session_id)
    checkpointer = runtime.agent.checkpointer if runtime.agent else None
    if checkpointer is not None and hasattr(checkpointer, "adelete_thread"):
        try:
            await checkpointer.adelete_thread(session_id)
        except Exception as exc:  # noqa: BLE001
            log.warning("checkpoint_delete_failed", fields={"error": str(exc)})
    return {"deleted": session_id, "request_id": request_id}


def _safe(state: dict) -> dict:
    """State mein sirf JSON-serializable hissa bahar bhejo."""
    out = {}
    for k, v in state.items():
        if k.startswith("_"):
            continue
        try:
            json.dumps(v)
            out[k] = v
        except TypeError:
            out[k] = str(type(v))
    return out
