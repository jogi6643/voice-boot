"""Streaming LLM client — provider swap ek env var se (Part 1.4, Part 12).

Voicebot ke liye do baatein anivarya hain:
  1. astream() — pehla vaakya bante hi TTS shuru karni hai
  2. cancel — barge-in par generation turant band, warna paisa aur baasi jawab

Providers: mock (offline demo) | anthropic | openai | vllm (OpenAI-compatible).
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import AsyncIterator, Protocol

from app.config import Settings, get_settings
from app.llm.budget import count_tokens, estimate_cost_usd
from app.logging_setup import get_logger
from app.observability import llm_cost_usd, llm_tokens, llm_ttft

log = get_logger("llm")

SENTENCE_END = re.compile(r"[.!?।]\s|\n")


@dataclass
class Message:
    role: str  # "system" | "user" | "assistant"
    content: str


class LLM(Protocol):
    async def astream(
        self, messages: list[Message], *, model: str, temperature: float, max_tokens: int
    ) -> AsyncIterator[str]: ...


class BaseLLM:
    def __init__(self, settings: Settings) -> None:
        self.s = settings

    def _account(self, model: str, messages: list[Message], out_text: str) -> None:
        tin = sum(count_tokens(m.content) for m in messages)
        tout = count_tokens(out_text)
        llm_tokens.labels(direction="in", model=model).inc(tin)
        llm_tokens.labels(direction="out", model=model).inc(tout)
        llm_cost_usd.labels(model=model).inc(estimate_cost_usd(model, tin, tout))

    async def acomplete(
        self,
        messages: list[Message],
        *,
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = 512,
    ) -> str:
        chunks = []
        async for tok in self.astream(
            messages, model=model, temperature=temperature, max_tokens=max_tokens
        ):
            chunks.append(tok)
        return "".join(chunks)


class MockLLM(BaseLLM):
    """Offline, deterministic LLM — bilkul asli chain jaisa behave karta hai.

    Kyun: interview demo aur CI bina API key chalein, aur latency budget /
    barge-in / streaming ka poora machinery asli tarah exercise ho.
    Grounding niyam yahan bhi laagu hai — jawab sirf context/tool_result se banta hai.
    """

    ttft_ms = 180
    token_delay_ms = 12

    async def astream(
        self,
        messages: list[Message],
        *,
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = 512,
    ) -> AsyncIterator[str]:
        model = model or "mock"
        answer = self._answer(messages)
        await asyncio.sleep(self.ttft_ms / 1000)
        emitted: list[str] = []
        for word in answer.split(" "):
            await asyncio.sleep(self.token_delay_ms / 1000)
            piece = word + " "
            emitted.append(piece)
            yield piece
        self._account(model, messages, "".join(emitted))

    # --- rule-based grounded responder ---
    def _answer(self, messages: list[Message]) -> str:
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        last_user = next((m.content for m in reversed(messages) if m.role == "user"), "")

        # Classification: sirf user ka text dekho. System prompt mein labels ki
        # list hoti hai — usko input maan lena classifier ko dhokha de deta hai.
        if _section(system, "TASK") == "classify_intent":
            return _mock_intent(last_user)

        tool = _section(system, "TOOL_RESULT")
        context = _section(system, "CONTEXT")
        question = _section(system, "USER") or last_user

        if tool and tool.strip() not in ("", "{}", "null"):
            return _phrase_tool_result(tool)

        if context:
            best = _best_sentences(context, question, limit=2)
            if best:
                return best
        return (
            "Maaf kijiye, mere paas is baare mein pakki jaankari nahi hai. "
            "Main aapko team se jod deta hoon."
        )


class AnthropicLLM(BaseLLM):
    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        from anthropic import AsyncAnthropic  # optional dep

        self.client = AsyncAnthropic(api_key=settings.anthropic_api_key)

    async def astream(
        self,
        messages: list[Message],
        *,
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = 512,
    ) -> AsyncIterator[str]:
        model = model or self.s.llm_model_main
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        turns = [
            {"role": m.role, "content": m.content} for m in messages if m.role != "system"
        ]
        t0 = asyncio.get_event_loop().time()
        first = True
        out: list[str] = []
        async with self.client.messages.stream(
            model=model,
            system=system or "You are a helpful voice assistant.",
            messages=turns,
            temperature=temperature,
            max_tokens=max_tokens,
        ) as stream:
            async for text in stream.text_stream:
                if first:
                    llm_ttft.observe(asyncio.get_event_loop().time() - t0)
                    first = False
                out.append(text)
                yield text
        self._account(model, messages, "".join(out))


class OpenAICompatLLM(BaseLLM):
    """OpenAI SDK — cloud OpenAI aur self-hosted vLLM dono ke liye (Part 12)."""

    def __init__(self, settings: Settings, *, base_url: str | None = None) -> None:
        super().__init__(settings)
        from openai import AsyncOpenAI  # optional dep

        self.client = AsyncOpenAI(
            api_key=settings.openai_api_key or "not-needed-for-vllm",
            base_url=base_url,
        )

    async def astream(
        self,
        messages: list[Message],
        *,
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = 512,
    ) -> AsyncIterator[str]:
        model = model or self.s.llm_model_main
        t0 = asyncio.get_event_loop().time()
        first = True
        out: list[str] = []
        stream = await self.client.chat.completions.create(
            model=model,
            messages=[{"role": m.role, "content": m.content} for m in messages],
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
        )
        async for chunk in stream:
            delta = chunk.choices[0].delta.content or ""
            if not delta:
                continue
            if first:
                llm_ttft.observe(asyncio.get_event_loop().time() - t0)
                first = False
            out.append(delta)
            yield delta
        self._account(model, messages, "".join(out))


def build_llm(settings: Settings | None = None) -> BaseLLM:
    s = settings or get_settings()
    if s.llm_provider == "anthropic":
        return AnthropicLLM(s)
    if s.llm_provider == "openai":
        return OpenAICompatLLM(s)
    if s.llm_provider == "vllm":
        return OpenAICompatLLM(s, base_url=s.vllm_base_url)
    return MockLLM(s)


async def stream_sentences(
    token_stream: AsyncIterator[str], max_sentences: int | None = None
) -> AsyncIterator[str]:
    """Token stream -> vaakya stream.

    Part 9.2 ka mool trick: pehla vaakya poora hote hi TTS ko de do, poore
    jawab ka intezaar mat karo. Isse perceived latency ~1s neeche aati hai.
    """
    buffer = ""
    count = 0
    async for token in token_stream:
        buffer += token
        while True:
            match = SENTENCE_END.search(buffer)
            if not match:
                break
            sentence, buffer = buffer[: match.end()].strip(), buffer[match.end() :]
            if not sentence:
                continue
            count += 1
            yield sentence
            if max_sentences and count >= max_sentences:
                return
    tail = buffer.strip()
    if tail and (not max_sentences or count < max_sentences):
        yield tail


# ----------------- mock helpers -----------------
def _section(prompt: str, name: str) -> str:
    match = re.search(rf"<{name}>(.*?)</{name}>", prompt, re.S)
    return match.group(1).strip() if match else ""


def _mock_intent(text: str) -> str:
    """Rule-based intent — sirf MockLLM ke liye.

    Asli setup mein yeh ek chhota LLM call hai (INTENT_PROMPT + llm_model_fast).
    Rules ka kram maayne rakhta hai: "refund policy kya hai" ek policy sawaal
    hai, refund ki maang nahi — isliye policy check refund se pehle chalta hai
    jab tak koi action shabd na ho.
    """
    t = text.lower()

    if re.search(r"\b(agent|insaan|human|manager|supervisor)\b", t):
        return "agent_request"

    refund_word = re.search(r"\b(refund|paise wapas|wapsi)\b", t)
    action = re.search(r"\b(chahiye|kar do|karo|kara do|process|initiate|dila do)\b", t)
    policy_word = re.search(
        r"(policy|niyam|warranty|return window|eligibility|kitne din|kitna time|"
        r"milega|milta hai|kya hota hai|late fee|fee lagti|charge|compensation|"
        r"cover|rule|niyam kya)",
        t,
    )

    if refund_word and action and not policy_word:
        return "refund"
    if policy_word:
        return "policy_question"
    if refund_word:
        return "refund"
    if re.search(r"\b(order|parcel|delivery|shipment|awb|kahan hai|kab aayega)\b", t):
        return "order_status"
    if re.search(r"(mera bill|meri bill|bakaya|due|invoice|recharge|payment kab|kitna bill)", t):
        return "billing"
    if re.search(r"\b(hello|hi|namaste|namaskar|kaise ho|thank|dhanyavaad|shukriya)\b", t):
        return "smalltalk"
    return "other"


def _phrase_tool_result(tool_json: str) -> str:
    pairs = dict(re.findall(r'"(\w+)":\s*"([^"]*)"', tool_json))
    # Kram maayne rakhta hai: refund result mein bhi order_id aur status hote
    # hain, isliye refund pehle check hota hai — warna refund "order status"
    # ki tarah bola jaayega.
    if "refund_id" in pairs:
        days = pairs.get("credited_in_days", "5 se 7")
        return (
            f"Refund shuru ho gaya hai order {_spaced(pairs.get('order_id', ''))} par. "
            f"Paise {days} kaam-kaaji dinon mein aa jaayenge."
        )
    if "status" in pairs and "order_id" in pairs:
        eta = pairs.get("eta", "")
        tail = f" Anumanit delivery {eta}." if eta else ""
        return (
            f"Aapka order {_spaced(pairs['order_id'])} abhi "
            f"{pairs['status'].replace('_', ' ')} hai.{tail}"
        )
    if "amount_due" in pairs:
        return (
            f"Aapka bakaya {pairs['amount_due']} rupaye hai, "
            f"due date {pairs.get('due_date', 'jald')} hai."
        )
    if "ticket_id" in pairs:
        return f"Main ticket bana diya hai, number {_spaced(pairs['ticket_id'])} hai."
    return "Jaankari mil gayi hai, main aapko detail bhej deta hoon."


def _spaced(value: str) -> str:
    """Numbers ank-dar-ank (Part 9.4) — "12345" -> "1 2 3 4 5"."""
    return " ".join(value) if value.isdigit() else value


def _best_sentences(context: str, question: str, limit: int = 2) -> str:
    """Context se jawab banao: pehle sabse achha evidence block chuno, phir
    usmein se sabse prasangik vaakya.

    Do niyam yahan jaanbujhkar hain:
      1. Retrieval ki ranking par bharosa — [1] ko sabse zyada wazan. Bina iske
         generator neeche wale chunk se jawab utha leta hai, jo "retrieval
         theek tha par jawab galat aaya" wali classic RAG bug hai (Part 5.4).
      2. Heading bhi relevance ka signal hai — "Delivery delay" heading wala
         block delivery ke sawaal ka jawab rakhta hai.
    """
    blocks: list[tuple[int, str, str]] = []  # (rank, heading, body)
    for match in re.finditer(
        r"^\[(\d+)\] \(source: ([^)]*)\)\s*\n(.*?)(?=^\[\d+\] \(source:|\Z)",
        context,
        re.M | re.S,
    ):
        rank, source, body = int(match.group(1)), match.group(2), match.group(3)
        heading_line, _, rest = body.strip().partition("\n")
        blocks.append((rank, f"{source} {heading_line}", rest or heading_line))
    if not blocks:
        blocks = [(1, "", context)]

    words = {w for w in re.findall(r"\w+", question.lower()) if len(w) > 3}

    def overlap(text: str) -> int:
        return len(words & set(re.findall(r"\w+", text.lower())))

    rank, _, body = max(blocks, key=lambda b: 3.0 / b[0] + overlap(b[1]))
    sentences = [s.strip() for s in re.split(r"(?<=[.!?।])\s+", body) if s.strip()]
    ranked = sorted(
        ((overlap(s), -i, s) for i, s in enumerate(sentences)), key=lambda t: (-t[0], -t[1])
    )
    picked = [s for _, _, s in ranked[:limit]] or sentences[:limit]
    # Document ka kram bahaal karo — warna jawab ulta-pulta lagta hai
    return " ".join(s for s in sentences if s in picked)
