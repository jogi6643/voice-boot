"""Context, memory aur state ko alag rakhna (Part 8).

Yahan do cheezein hain:
  1. SessionMemory — short-term memory Redis mein, TTL ke saath, PII masked
  2. build_context — token budget ke hisaab se prompt banana

Hybrid pattern (Part 8.2), jo yahan laagu hai:
    system prompt (fixed) + structured facts + rolling summary
  + aakhri 4-6 turns (poore) + RAG context (Top-3)
  = ~2700 tokens, 40 turn baad bhi sthir
"""

from __future__ import annotations

import json
import time

from app.config import Settings, get_settings
from app.llm.budget import count_tokens, truncate_to_tokens
from app.llm.client import Message
from app.logging_setup import get_logger, redact

log = get_logger("memory")


class SessionMemory:
    """Redis-backed session store; Redis na ho to process-local fallback.

    Voicebot mein state bahar hona hi chahiye — pod gire to conversation na
    mare, aur kisi bhi pod par call ja sake (Part 11.3).
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self.s = settings or get_settings()
        self._redis = None
        self._fallback: dict[str, dict] = {}

    async def connect(self) -> bool:
        try:
            import redis.asyncio as aioredis

            self._redis = aioredis.from_url(self.s.redis_url, decode_responses=True)
            await self._redis.ping()
            log.info("redis_connected", fields={"url": self.s.redis_url})
            return True
        except Exception as exc:  # noqa: BLE001
            self._redis = None
            log.warning(
                "redis_unavailable_using_local_fallback", fields={"error": str(exc)}
            )
            return False

    @property
    def connected(self) -> bool:
        return self._redis is not None

    async def close(self) -> None:
        if self._redis is not None:
            await self._redis.aclose()
            self._redis = None

    def _key(self, session_id: str) -> str:
        return f"session:{session_id}"

    async def load(self, session_id: str) -> dict:
        if self._redis is None:
            return dict(self._fallback.get(session_id, {}))
        raw = await self._redis.get(self._key(session_id))
        return json.loads(raw) if raw else {}

    async def save(self, session_id: str, state: dict) -> None:
        # Part 8.3 — PII mask karke store, aur TTL par apne aap expire
        payload = {
            "session_id": session_id,
            "updated_at": time.time(),
            "language": state.get("language"),
            "channel": state.get("channel"),
            "customer_id": state.get("customer_id"),
            "facts": state.get("facts", {}),
            "summary": redact(state.get("summary", "")),
            "intent": state.get("intent"),
            "order_id": state.get("order_id"),
            "needs_human": state.get("needs_human", False),
            "step": state.get("step", 0),
            "messages": [
                {"role": m.get("role"), "content": redact(m.get("content", ""))}
                for m in state.get("messages", [])[-12:]
            ],
        }
        if self._redis is None:
            self._fallback[session_id] = payload
            return
        await self._redis.set(
            self._key(session_id), json.dumps(payload, ensure_ascii=False), ex=self.s.session_ttl_seconds
        )

    async def delete(self, session_id: str) -> None:
        """GDPR/DPDP — user ke paas delete ka adhikaar hai (Part 8.3)."""
        self._fallback.pop(session_id, None)
        if self._redis is not None:
            await self._redis.delete(self._key(session_id))


# --------------------- context assembly ---------------------
def extract_facts(text: str, existing: dict | None = None) -> dict:
    """Baatcheet se facts nikaalkar fields mein rakho — sabse kifayati memory.

    Voicebot mein yahi sabse achha chalta hai: 40 turn baad bhi order_id
    yaad rehta hai aur context flat rehta hai.
    """
    import re

    facts = dict(existing or {})
    # Order ID sirf tab jab paas mein order/parcel/AWB jaisa shabd ho, ya
    # number akela bola gaya ho. Warna "10000 rupaye" order ID ban jaata hai
    # aur bot galat order dhoondhne lagta hai.
    order_id = re.search(
        r"(?:order|parcel|awb|shipment|booking)\s*(?:id|number|no\.?)?\s*[:#]?\s*(\d{4,12})\b"
        r"|\b(\d{4,12})\s*(?:number|wala order|order)\b"
        r"|^\s*(\d{4,12})\s*$",
        text,
        re.I,
    )
    if order_id:
        facts["order_id"] = next(g for g in order_id.groups() if g)
    if re.search(r"\b(refund|paise wapas|wapsi)\b", text, re.I):
        facts["refund_requested"] = True
    if re.search(r"\b(naaraz|gussa|bekaar|worst|complaint)\b", text, re.I):
        facts["sentiment"] = "negative"
    if re.search(r"\b(english|angrezi)\b", text, re.I):
        facts["language_pref"] = "en-IN"
    return facts


def summarize_turns(turns: list[dict], previous: str = "", max_tokens: int = 220) -> str:
    """Rolling summary. Yahan extractive hai (sasta, deterministic, latency ~0).

    Production mein isi jagah chhote model ka summarizer lagta hai — interface
    wahi rehta hai. Voice mein latency budget tight hai, isliye summary
    background mein har N turns par banti hai, har turn par nahi.
    """
    user_lines = [t["content"] for t in turns if t.get("role") == "user"]
    joined = " | ".join(user_lines[-6:])
    merged = f"{previous} | {joined}" if previous else joined
    return truncate_to_tokens(merged, max_tokens)


def build_context(
    state: dict, *, system_prompt: str, settings: Settings | None = None
) -> tuple[list[Message], dict]:
    """Token budget laagu karke final prompt banao.

    "Bada context window mil gaya isliye sab bhej do" galat hai — lost-in-the-
    middle. Kam aur sahi context zyada aur shor bhare context se behtar hai.
    """
    s = settings or get_settings()
    messages: list[Message] = []
    spent: dict[str, int] = {}

    system = truncate_to_tokens(system_prompt, s.budget_system_tokens)
    if len(system) < len(system_prompt):
        # Yeh chupchaap nahi hona chahiye: authored prompt beech se kat jaata hai
        # aur tag (jaise </EXAMPLES>) adhoore reh jaate hain — model ka behaviour
        # bina kisi error ke bigadta hai.
        log.warning(
            "system_prompt_truncated",
            fields={
                "budget": s.budget_system_tokens,
                "actual": count_tokens(system_prompt),
                "hint": "BUDGET_SYSTEM_TOKENS badhaiye ya prompt chhota kijiye",
            },
        )
    spent["system"] = count_tokens(system)

    facts = state.get("facts") or {}
    fact_block = ""
    if facts:
        fact_block = "<FACTS>\n" + "\n".join(f"{k}: {v}" for k, v in facts.items()) + "\n</FACTS>"
        fact_block = truncate_to_tokens(fact_block, s.budget_facts_tokens)
        spent["facts"] = count_tokens(fact_block)

    summary = state.get("summary") or ""
    summary_block = ""
    if summary:
        summary_block = "<SUMMARY>\n" + truncate_to_tokens(summary, s.budget_summary_tokens) + "\n</SUMMARY>"
        spent["summary"] = count_tokens(summary_block)

    context = state.get("context") or ""
    context_block = ""
    if context:
        context_block = "<CONTEXT>\n" + truncate_to_tokens(context, s.budget_rag_tokens) + "\n</CONTEXT>"
        spent["rag"] = count_tokens(context_block)

    tool_result = state.get("tool_result")
    tool_block = ""
    if tool_result:
        tool_block = "<TOOL_RESULT>\n" + json.dumps(tool_result, ensure_ascii=False) + "\n</TOOL_RESULT>"
        spent["tool"] = count_tokens(tool_block)

    system_full = "\n\n".join(b for b in [system, fact_block, summary_block, context_block, tool_block] if b)
    messages.append(Message(role="system", content=system_full))

    recent = [m for m in (state.get("messages") or []) if m.get("role") in ("user", "assistant")]
    recent = recent[-s.budget_recent_turns :]
    for m in recent:
        messages.append(Message(role=m["role"], content=m["content"]))
    spent["history"] = sum(count_tokens(m.content) for m in messages[1:])

    if recent and recent[-1]["role"] == "user":
        # Mock LLM aur guardrail dono ko user turn spasht chahiye
        messages[0].content += f"\n\n<USER>\n{recent[-1]['content']}\n</USER>"

    spent["total"] = sum(count_tokens(m.content) for m in messages)
    return messages, spent
