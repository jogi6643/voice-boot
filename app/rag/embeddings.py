"""Embeddings (Part 4.1).

Do providers:
  local  — deterministic hashing embedding. Bina network chalta hai, CI aur
           demo ke liye. Yeh lexical-semantic hai, asli sentence embedding nahi;
           production mein iski jagah managed/self-hosted model aata hai.
  openai — asli embedding model (text-embedding-3-small).

Zaroori production niyam: index aur query ek hi model se embed hon. Model
version badla to poora index rebuild — warna Part 14.3 wala incident hota hai
(naye vectors purane index se mismatch, "no relevant context" 60% par).
"""

from __future__ import annotations

import hashlib
import re
from typing import Sequence

import numpy as np

from app.config import Settings, get_settings

DIM = 256
MODEL_VERSION = "local-hash-v1"  # index metadata mein jaata hai — mismatch pakadne ke liye


def _tokens(text: str) -> list[str]:
    words = re.findall(r"\w+", text.lower())
    grams = [w[i : i + 3] for w in words for i in range(max(1, len(w) - 2))]
    return words + grams


class LocalHashEmbedder:
    dim = DIM
    version = MODEL_VERSION

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            for tok in _tokens(text):
                h = hashlib.blake2b(tok.encode(), digest_size=8).digest()
                idx = int.from_bytes(h[:4], "big") % self.dim
                sign = 1.0 if h[4] % 2 else -1.0
                out[row, idx] += sign
        norms = np.linalg.norm(out, axis=1, keepdims=True)
        return out / np.maximum(norms, 1e-9)  # cosine = dot product


class OpenAIEmbedder:
    dim = 1536
    version = "text-embedding-3-small"

    def __init__(self, settings: Settings) -> None:
        from openai import OpenAI  # optional dep

        self.client = OpenAI(api_key=settings.openai_api_key)

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        resp = self.client.embeddings.create(model=self.version, input=list(texts))
        vecs = np.array([d.embedding for d in resp.data], dtype=np.float32)
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        return vecs / np.maximum(norms, 1e-9)


def build_embedder(settings: Settings | None = None):
    s = settings or get_settings()
    if s.embedding_provider == "openai":
        return OpenAIEmbedder(s)
    return LocalHashEmbedder()
