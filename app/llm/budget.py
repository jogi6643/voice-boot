"""Token counting aur token budget (Part 1.2, Part 8.2).

Mota niyam (doc): 1 token = ~4 characters English mein. Devanagari/Hinglish
mein token count zyada aata hai — isliye multiplier alag rakha hai, warna
multilingual voicebot ki costing galat nikalti hai.
"""

from __future__ import annotations

import re

_DEVANAGARI = re.compile(r"[ऀ-ॿ]")


def count_tokens(text: str) -> int:
    """Approx token count. Production mein provider ka tokenizer lagayein."""
    if not text:
        return 0
    if _DEVANAGARI.search(text):
        return max(1, int(len(text) / 2.0))  # Devanagari = ~2 char/token
    return max(1, int(len(text) / 4.0))


def truncate_to_tokens(text: str, max_tokens: int) -> str:
    """Kaante par vaakya-seema respect karo, beech mein mat kaato."""
    if count_tokens(text) <= max_tokens:
        return text
    approx_chars = max_tokens * (2 if _DEVANAGARI.search(text) else 4)
    cut = text[:approx_chars]
    last_stop = max(cut.rfind("। "), cut.rfind(". "), cut.rfind("\n"))
    return (cut[: last_stop + 1] if last_stop > approx_chars * 0.5 else cut).strip()


# Anumanit price ($ per 1M tokens) — sirf cost metric ke liye.
PRICES = {
    "claude-haiku-4-5-20251001": (1.0, 5.0),
    "claude-sonnet-5": (3.0, 15.0),
    "claude-opus-5": (15.0, 75.0),
    "mock": (0.0, 0.0),
}


def estimate_cost_usd(model: str, tokens_in: int, tokens_out: int) -> float:
    price_in, price_out = PRICES.get(model, (1.0, 5.0))
    return (tokens_in * price_in + tokens_out * price_out) / 1_000_000
