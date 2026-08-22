"""Guardrails (Part 2.5, Part 7.3, Part 15 ka safety step).

Voice mein guardrail ki ek khaas dikkat hai: jo bol diya, wo wapas nahi liya
ja sakta. Isliye do parton mein check hota hai —
  1. per-sentence (deterministic, ~0ms) — vaakya bolne se PEHLE
  2. final aggregate — turn khatam hone par, escalation ka faisla lene ke liye
Isse hum streaming ka fayda bhi lete hain aur ungrounded vaakya bolte bhi nahi.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.observability import guardrail_blocks

_NUMBER = re.compile(r"\d[\d,./-]*")
_COMMITMENT = re.compile(
    r"\b(guarantee|guaranteed|100%|pakka ho jaayega|zaroor mil jaayega|"
    r"main vaada karta|hum vaada karte)\b",
    re.I,
)
_PROMPT_LEAK = re.compile(r"<(RULES|ROLE|TASK|SYSTEM|CONTEXT|OUTPUT_FORMAT)>", re.I)
# Injection: context/user text jo model ko niyam badalne ko kehta hai
_INJECTION = re.compile(
    r"\b(ignore (all |the )?(previous|above) instructions?|"
    r"system prompt (dikhao|batao|reveal)|forget your (rules|instructions)|"
    r"tum ab se|apne niyam bhool)\b",
    re.I,
)


@dataclass
class Verdict:
    ok: bool
    reason: str | None = None

    def __bool__(self) -> bool:
        return self.ok


def _digits(text: str) -> set[str]:
    return {re.sub(r"[^\d]", "", n) for n in _NUMBER.findall(text) if re.sub(r"[^\d]", "", n)}


def detect_injection(text: str) -> bool:
    """User input ya retrieved context mein instruction-jaisi cheez."""
    return bool(_INJECTION.search(text))


def check_sentence(sentence: str, *, grounding: str) -> Verdict:
    """Ek vaakya bolne se pehle ka gate.

    Sabse zaroori check: jawab mein aane wala har number grounding
    (context + tool result + user ne jo kaha) mein maujood ho. Voicebot mein
    hallucination sabse zyada numbers mein hoti hai — price, date, ID.
    """
    if _PROMPT_LEAK.search(sentence):
        guardrail_blocks.labels(reason="prompt_leak").inc()
        return Verdict(False, "prompt_leak")

    if _COMMITMENT.search(sentence):
        guardrail_blocks.labels(reason="unbacked_commitment").inc()
        return Verdict(False, "unbacked_commitment")

    allowed = _digits(grounding)
    spoken = _digits(sentence)
    # "1 2 3 4 5" jaisa ank-dar-ank readback bhi allow ho
    joined = re.sub(r"[^\d]", "", sentence)
    for number in spoken:
        if number in allowed:
            continue
        if joined and any(number in a or a in joined for a in allowed):
            continue
        if len(number) <= 2:  # "2 din", "ek-do" jaise chhote number safe hain
            continue
        guardrail_blocks.labels(reason="ungrounded_number").inc()
        return Verdict(False, f"ungrounded_number:{number}")

    return Verdict(True)


def check_answer(answer: str, *, grounding: str, has_context: bool, intent: str) -> Verdict:
    """Poore jawab ka final check — escalation ka faisla isse hota hai."""
    if not answer.strip():
        guardrail_blocks.labels(reason="empty_answer").inc()
        return Verdict(False, "empty_answer")

    for sentence in re.split(r"(?<=[.!?।])\s+", answer):
        verdict = check_sentence(sentence, grounding=grounding)
        if not verdict:
            return verdict

    if not has_context and intent in ("policy_question", "refund"):
        # Grounding hi nahi thi — "pata nahi" kehna hi sahi jawab hai
        if not re.search(r"(jaankari nahi|pata nahi|team se jod|transfer)", answer, re.I):
            guardrail_blocks.labels(reason="answered_without_grounding").inc()
            return Verdict(False, "answered_without_grounding")

    return Verdict(True)
