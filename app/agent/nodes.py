"""Graph ke nodes — har node state padhti hai, state ka update lautaati hai.

Kram (Part 15 ka brain hissa):
  classify -> [rag | order_tool | billing_tool | refund(approval) | smalltalk]
           -> respond (streaming) -> guardrail -> END / escalate
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass

from app.agent import guardrails
from app.agent.memory import build_context, extract_facts, summarize_turns
from app.agent.prompts import (
    FALLBACKS,
    INTENT_PROMPT,
    TEXT_SYSTEM_PROMPT,
    VOICE_SYSTEM_PROMPT,
)
from app.agent.state import AgentState
from app.config import Settings
from app.llm.client import BaseLLM, Message, stream_sentences
from app.logging_setup import get_logger
from app.observability import agent_steps, escalations, stt_retries
from app.rag.retriever import HybridRetriever
from app.tools.mcp_client import MCPClient
from app.tools.registry import ToolRegistry, ToolResult

log = get_logger("agent")


@dataclass
class Deps:
    """Nodes ko chahiye har cheez ek jagah — test mein fake dena aasan."""

    llm: BaseLLM
    retriever: HybridRetriever
    tools: ToolRegistry
    settings: Settings
    mcp: MCPClient | None = None


def _last_user(state: AgentState) -> str:
    for m in reversed(state.get("messages") or []):
        if m.get("role") == "user":
            return m.get("content", "")
    return ""


def _grounding(state: AgentState) -> str:
    """Guardrail ke liye "sach ka source" — context + tool + user ne jo kaha."""
    return "\n".join(
        [
            state.get("context") or "",
            json.dumps(state.get("tool_result") or {}, ensure_ascii=False),
            json.dumps(state.get("facts") or {}, ensure_ascii=False),
            _last_user(state),
        ]
    )


def _system_prompt(state: AgentState) -> str:
    return VOICE_SYSTEM_PROMPT if state.get("channel") == "voice" else TEXT_SYSTEM_PROMPT


def make_nodes(deps: Deps) -> dict:
    s = deps.settings

    # ---------------- 1. classify ----------------
    async def classify(state: AgentState) -> dict:
        text = _last_user(state)
        update: dict = {"step": state.get("step", 0) + 1}

        # Low STT confidence par action mat lo, dobara poochho (Part 9.4)
        if state.get("stt_confidence", 1.0) < s.low_confidence_threshold:
            stt_retries.inc()
            return {
                **update,
                "intent": "other",
                "answer": FALLBACKS["stt_unclear"],
                "guardrail_ok": True,
            }

        # Prompt injection user input mein (Part 2.5)
        if guardrails.detect_injection(text):
            log.warning("injection_attempt", fields={"text": text[:120]})
            return {
                **update,
                "intent": "other",
                "answer": "Main sirf support se judi baaton mein madad kar sakti hoon.",
                "guardrail_ok": True,
            }

        # Loop detection (Part 9.6) — teesri baar wahi baat = turant escalate
        previous_user = [m["content"] for m in (state.get("messages") or []) if m["role"] == "user"]
        repeats = sum(1 for p in previous_user[:-1] if _similar(p, text))
        if repeats + 1 >= s.repeat_loop_threshold:
            escalations.labels(reason="loop_detected").inc()
            return {
                **update,
                "repeat_count": repeats + 1,
                "needs_human": True,
                "escalation_reason": "loop_detected",
                "answer": FALLBACKS["loop_detected"],
                "guardrail_ok": True,
            }

        facts = extract_facts(text, state.get("facts"))

        # Fast path: sasta regex router. Match hua to LLM call bachaya (~200ms).
        if routed := fast_route(text):
            intent, confidence = routed
            return {
                **update,
                "intent": intent,
                "intent_confidence": confidence,
                "facts": facts,
                "order_id": facts.get("order_id") or state.get("order_id"),
                "repeat_count": repeats,
                "summary": summarize_turns(
                    state.get("messages") or [], state.get("summary", ""), s.budget_summary_tokens
                ),
            }

        label = (
            await deps.llm.acomplete(
                [Message(role="system", content=INTENT_PROMPT), Message(role="user", content=text)],
                model=s.llm_model_fast,  # Part 1.4 — routing chhote model se
                temperature=s.llm_temperature_extract,
                max_tokens=12,
            )
        ).strip().split()[0].strip(".,")

        valid = {
            "order_status",
            "billing",
            "refund",
            "policy_question",
            "agent_request",
            "smalltalk",
            "other",
        }
        intent = label if label in valid else "other"

        return {
            **update,
            "intent": intent,
            "intent_confidence": 0.9 if intent != "other" else 0.4,
            "facts": facts,
            "order_id": facts.get("order_id") or state.get("order_id"),
            "repeat_count": repeats,
            "summary": summarize_turns(
                state.get("messages") or [], state.get("summary", ""), s.budget_summary_tokens
            ),
        }

    # ---------------- 2. knowledge: RAG ----------------
    async def rag(state: AgentState) -> dict:
        query = _last_user(state)
        result = await asyncio.to_thread(
            deps.retriever.retrieve,
            query,
            channel=state.get("channel", "voice"),
            filters={"tenant_id": state.get("tenant_id", "default")},
        )
        if not result.has_context:
            # Farak zaroori hai: business sawaal jiska jawab KB mein nahi mila
            # -> insaan ko do. Scope se bahar ka sawaal (mausam, cricket)
            # -> vinamrata se mana karo. Warna out-of-scope sawaal agent queue
            # bhar denge aur containment rate girta dikhega bina wajah.
            out_of_scope = state.get("intent") == "other"
            return {
                "context": "",
                "sources": [],
                "retrieval_strategy": result.strategy,
                "needs_human": not out_of_scope,
                "escalation_reason": None if out_of_scope else "no_relevant_context",
                "answer": FALLBACKS["out_of_scope" if out_of_scope else "no_context"],
            }
        # Retrieved content bhi untrusted hai — injection check (Part 2.5)
        context = result.as_context()
        if guardrails.detect_injection(context):
            log.warning("injection_in_context", fields={"sources": result.sources()})
            return {"context": "", "sources": [], "retrieval_strategy": "blocked"}
        return {
            "context": context,
            "sources": result.sources(),
            "retrieval_strategy": result.strategy,
        }

    # ---------------- 3. tools ----------------
    async def order_tool(state: AgentState) -> dict:
        order_id = state.get("order_id") or (state.get("facts") or {}).get("order_id")
        if not order_id:
            return {
                "answer": "Kripya apna order number batayein, main check kar leti hoon.",
                "tool_result": None,
            }
        result = await _call_tool(deps, "get_order_status", {"order_id": order_id}, state)
        return _tool_update(result)

    async def billing_tool(state: AgentState) -> dict:
        account = state.get("account_id") or state.get("customer_id")
        if not account:
            return {"answer": "Apna account number ya registered number batayein.", "tool_result": None}
        result = await _call_tool(deps, "get_billing_summary", {"account_id": account}, state)
        return _tool_update(result)

    async def refund_tool(state: AgentState) -> dict:
        """Sensitive action. Graph isse PEHLE interrupt karta hai (Part 6.4).

        Yahan pahunchne ka matlab: manzoori mil chuki hai. Bina manzoori
        registry khud APPROVAL_REQUIRED lautaati hai — do parton wali safety.
        """
        order_id = state.get("order_id") or ""
        if not state.get("approved"):
            escalations.labels(reason="refund_approval").inc()
            return {
                "needs_human": True,
                "escalation_reason": "refund_needs_approval",
                "answer": FALLBACKS["approval_needed"],
                "guardrail_ok": True,
            }
        amount = float((state.get("facts") or {}).get("refund_amount", 0) or 0)
        result = await _call_tool(
            deps,
            "create_refund",
            {"order_id": order_id, "amount": amount or 1.0, "reason": "customer request on call"},
            state,
            approved=True,
        )
        return _tool_update(result)

    async def smalltalk(state: AgentState) -> dict:
        return {"context": "", "tool_result": None}

    async def escalate(state: AgentState) -> dict:
        reason = state.get("escalation_reason") or "customer_request"
        escalations.labels(reason=reason).inc()
        result = await _call_tool(
            deps,
            "transfer_to_human",
            {"call_id": state.get("call_id", "-"), "reason": reason, "queue": "support_l1"},
            state,
            approved=True,
        )
        answer = state.get("answer") or FALLBACKS["handoff"]
        # tool_result mein business tool ka nateeja rehta hai — transfer ki detail
        # usse alag facts mein, warna audit/eval mein asli nateeja gum ho jaata hai
        facts = {**(state.get("facts") or {})}
        if result.ok:
            facts["transfer"] = result.data
        return {
            "needs_human": True,
            "escalation_reason": reason,
            "answer": answer,
            "facts": facts,
            "guardrail_ok": True,
            "messages": [{"role": "assistant", "content": answer}],
        }

    # ---------------- 4. respond (streaming) ----------------
    async def respond(state: AgentState, config: dict | None = None) -> dict:
        """LLM se jawab. Sentence queue mile to har vaakya turant TTS ko jaata hai.

        Queue state mein nahi, config mein aati hai — state JSON-serializable
        rehni chahiye (checkpointer usse Redis mein likhta hai).

        Guardrail per-sentence yahin lagta hai — bolne se PEHLE, kyunki bola
        hua wapas nahi liya ja sakta.
        """
        if state.get("answer"):  # pehle hi tay ho gaya (fallback/loop/approval)
            return {"messages": [{"role": "assistant", "content": state["answer"]}]}

        queue: asyncio.Queue | None = ((config or {}).get("configurable") or {}).get(
            "sentence_queue"
        )
        messages, spent = build_context(
            dict(state), system_prompt=_system_prompt(state), settings=s
        )
        grounding = _grounding(state)
        max_sentences = s.max_reply_sentences if state.get("channel") == "voice" else None

        spoken: list[str] = []
        blocked_reason: str | None = None
        try:
            token_stream = deps.llm.astream(
                messages,
                model=s.llm_model_main,
                temperature=s.llm_temperature_chat,
                max_tokens=220 if state.get("channel") == "voice" else 600,
            )
            async for sentence in stream_sentences(token_stream, max_sentences):
                verdict = guardrails.check_sentence(sentence, grounding=grounding)
                if not verdict:
                    blocked_reason = verdict.reason
                    log.warning(
                        "sentence_blocked",
                        fields={"reason": verdict.reason, "sentence": sentence[:120]},
                    )
                    break
                spoken.append(sentence)
                if queue is not None:
                    await queue.put(sentence)
        except Exception as exc:  # noqa: BLE001 — kachcha error kabhi user tak nahi
            log.error("llm_failed", fields={"error": str(exc)})
            blocked_reason = "llm_error"

        if blocked_reason and not spoken:
            answer = FALLBACKS.get(blocked_reason, FALLBACKS["guardrail"])
            if queue is not None:
                await queue.put(answer)
            return {
                "answer": answer,
                "guardrail_ok": False,
                "guardrail_reason": blocked_reason,
                "needs_human": True,
                "escalation_reason": blocked_reason,
                "messages": [{"role": "assistant", "content": answer}],
            }

        answer = " ".join(spoken).strip()
        log.info("prompt_budget", fields=spent)
        return {
            "answer": answer,
            "guardrail_reason": blocked_reason,
            "messages": [{"role": "assistant", "content": answer}],
        }

    # ---------------- 5. guardrail (final) ----------------
    async def guardrail(state: AgentState) -> dict:
        agent_steps.observe(state.get("step", 1))
        if state.get("needs_human"):
            return {"guardrail_ok": state.get("guardrail_ok", True)}
        verdict = guardrails.check_answer(
            state.get("answer", ""),
            grounding=_grounding(state),
            # Grounding do jagah se aa sakti hai: RAG context ya tool result
            has_context=bool(state.get("context") or state.get("tool_result")),
            intent=state.get("intent", "other"),
        )
        if verdict:
            return {"guardrail_ok": True}
        return {
            "guardrail_ok": False,
            "guardrail_reason": verdict.reason,
            "needs_human": True,
            "escalation_reason": verdict.reason,
        }

    return {
        "classify": classify,
        "rag": rag,
        "order_tool": order_tool,
        "billing_tool": billing_tool,
        "refund_tool": refund_tool,
        "smalltalk": smalltalk,
        "respond": respond,
        "guardrail": guardrail,
        "escalate": escalate,
    }


# ---------------- routing (conditional edges) ----------------
def route_after_classify(state: AgentState) -> str:
    if state.get("needs_human") or state.get("intent") == "agent_request":
        return "escalate"
    if state.get("answer"):  # low confidence / injection ka taiyaar jawab
        return "respond"
    intent = state.get("intent")
    if intent == "order_status":
        return "order_tool"
    if intent == "billing":
        return "billing_tool"
    if intent == "refund":
        return "refund_tool"
    if intent == "smalltalk":
        return "smalltalk"
    return "rag"  # policy_question aur other — knowledge se jawab


def route_after_guardrail(state: AgentState) -> str:
    return "escalate" if state.get("needs_human") else "end"


# ---------------- helpers ----------------
async def _call_tool(
    deps: Deps, name: str, args: dict, state: AgentState, *, approved: bool = False
) -> ToolResult:
    """MCP enabled ho to tool MCP server se chalta hai, warna local registry se.

    Dono raste ek jaisa ToolResult dete hain — isliye agent ko farak nahi padta.
    """
    if deps.mcp is not None and deps.settings.mcp_enabled:
        return await deps.mcp.call_tool(name, args, request_id=state.get("request_id", "-"))
    return await deps.tools.call(
        name,
        args,
        actor=state.get("customer_id") or "caller",
        request_id=state.get("request_id", "-"),
        approved=approved,
    )


def _tool_update(result: ToolResult) -> dict:
    if result.ok:
        return {"tool_result": result.data}
    if result.error_code == "TOOL_TIMEOUT":
        return {
            "tool_result": None,
            "answer": FALLBACKS["tool_failed"],
            "needs_human": True,
            "escalation_reason": "tool_timeout",
        }
    if result.needs_approval:
        return {
            "tool_result": None,
            "answer": FALLBACKS["approval_needed"],
            "needs_human": True,
            "escalation_reason": "approval_required",
        }
    return {
        "tool_result": None,
        "answer": FALLBACKS["tool_failed"],
        "needs_human": True,
        "escalation_reason": result.error_code or "tool_failed",
    }


def _similar(a: str, b: str) -> bool:
    import re

    wa = set(re.findall(r"\w+", a.lower()))
    wb = set(re.findall(r"\w+", b.lower()))
    if not wa or not wb:
        return False
    return len(wa & wb) / len(wa | wb) > 0.7


# ---------------- fast router (Part 9.2 latency optimization) ----------------
# Intent classification ke liye har turn par LLM call ~150-250ms leta hai.
# Voicebot mein zyadatar sawaal ginti ke patterns mein aate hain, isliye pehle
# ek sasta deterministic router chalate hain; sirf ambiguous case LLM ko jaata
# hai. Yeh "chhota model routing ke liye" (Part 1.4) ka agla kadam hai —
# aur poora budget bachata hai jab match ho jaaye.
_FAST_ROUTES: list[tuple[str, str]] = [
    ("agent_request", r"\b(agent|insaan|human|manager|supervisor)\s*(se|ko|se baat|chahiye)"),
    ("order_status", r"\b(order|parcel|shipment|awb)\b.{0,20}\b(kahan|status|kab|track)"),
    ("billing", r"\b(bakaya|due amount|kitna bill|bill kitna|recharge)\b"),
    ("smalltalk", r"^\s*(hi|hello|namaste|namaskar|thank you|dhanyavaad|shukriya)\b"),
]


def fast_route(text: str) -> tuple[str, float] | None:
    """(intent, confidence) — ya None agar pakka nahi. None par LLM chalega."""
    import re

    lowered = text.lower()
    for intent, pattern in _FAST_ROUTES:
        if re.search(pattern, lowered):
            return intent, 0.95
    return None
