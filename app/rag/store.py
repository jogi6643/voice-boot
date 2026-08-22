"""Vector store (Part 4.2).

Yahan in-memory numpy store hai — exact cosine search, tenant/metadata filter,
aur disk persistence ke saath. Chhote KB (~10k chunks) ke liye yeh production
mein bhi theek hai; usse aage Qdrant/pgvector par HNSW ke saath jaana chahiye
(interface wahi rehta hai, isliye swap ek class ka kaam hai).

HNSW yaad rakhein: approximate search, recall ke badle speed. Yahan exact hai,
isliye recall 100% — par latency O(n).
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from app.rag.chunking import Chunk


@dataclass
class Hit:
    chunk: Chunk
    score: float
    vector_score: float = 0.0
    lexical_score: float = 0.0

    def to_dict(self) -> dict:
        return {
            "id": self.chunk.id,
            "score": round(self.score, 4),
            "vector": round(self.vector_score, 4),
            "lexical": round(self.lexical_score, 4),
            "source": self.chunk.metadata.get("source"),
            "heading": self.chunk.metadata.get("heading"),
            "text": self.chunk.text,
        }


def _terms(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


class VectorStore:
    """Vector + BM25 dono ek hi jagah — hybrid search isi par khadi hai (Part 5.2)."""

    def __init__(self, embedder, *, model_version: str | None = None) -> None:
        self.embedder = embedder
        self.model_version = model_version or getattr(embedder, "version", "unknown")
        self.chunks: list[Chunk] = []
        self.vectors: np.ndarray = np.zeros((0, embedder.dim), dtype=np.float32)
        # BM25 ke liye
        self._tf: list[Counter] = []
        self._df: Counter = Counter()
        self._avg_len: float = 0.0

    # ---------- write path ----------
    def add(self, chunks: list[Chunk]) -> int:
        if not chunks:
            return 0
        vecs = self.embedder.embed([c.text for c in chunks])
        self.vectors = np.vstack([self.vectors, vecs]) if len(self.chunks) else vecs
        for c in chunks:
            c.metadata.setdefault("embed_version", self.model_version)
            tf = Counter(_terms(c.text))
            self._tf.append(tf)
            for term in tf:
                self._df[term] += 1
            self.chunks.append(c)
        self._avg_len = sum(sum(tf.values()) for tf in self._tf) / max(1, len(self._tf))
        return len(chunks)

    def clear(self) -> None:
        self.chunks, self._tf, self._df = [], [], Counter()
        self.vectors = np.zeros((0, self.embedder.dim), dtype=np.float32)

    # ---------- read path ----------
    def _mask(self, filters: dict | None) -> np.ndarray:
        mask = np.ones(len(self.chunks), dtype=bool)
        if not filters:
            return mask
        for key, expected in filters.items():
            allowed = expected if isinstance(expected, (list, tuple, set)) else [expected]
            for i, c in enumerate(self.chunks):
                if c.metadata.get(key) not in allowed:
                    mask[i] = False
        return mask

    def vector_search(self, query: str, k: int, filters: dict | None = None) -> list[Hit]:
        if not self.chunks:
            return []
        qv = self.embedder.embed([query])[0]
        # errstate: macOS Accelerate BLAS matmul par spurious FP flags uthata hai
        # (nateeja sahi hota hai) — warna har query par warning aati hai.
        with np.errstate(divide="ignore", over="ignore", invalid="ignore"):
            scores = self.vectors @ qv  # normalized => cosine
        scores = np.where(self._mask(filters), scores, -1.0)
        idx = np.argsort(-scores)[:k]
        return [
            Hit(chunk=self.chunks[i], score=float(scores[i]), vector_score=float(scores[i]))
            for i in idx
            if scores[i] > -1.0
        ]

    def lexical_search(self, query: str, k: int, filters: dict | None = None) -> list[Hit]:
        """BM25 — exact keyword, product name, ID, "IMEI"/"UPI" jaise shabdon ke liye.

        Yahi wo hissa hai jo pure vector search miss karta hai (Part 5.2).
        """
        if not self.chunks:
            return []
        mask = self._mask(filters)
        n = len(self.chunks)
        k1, b = 1.5, 0.75
        q_terms = _terms(query)
        scores = np.zeros(n, dtype=np.float32)
        for i, tf in enumerate(self._tf):
            if not mask[i]:
                continue
            doc_len = sum(tf.values()) or 1
            total = 0.0
            for term in q_terms:
                freq = tf.get(term, 0)
                if not freq:
                    continue
                idf = math.log(1 + (n - self._df[term] + 0.5) / (self._df[term] + 0.5))
                total += idf * (freq * (k1 + 1)) / (
                    freq + k1 * (1 - b + b * doc_len / max(self._avg_len, 1e-9))
                )
            scores[i] = total
        idx = np.argsort(-scores)[:k]
        return [
            Hit(chunk=self.chunks[i], score=float(scores[i]), lexical_score=float(scores[i]))
            for i in idx
            if scores[i] > 0
        ]

    # ---------- persistence ----------
    def save(self, path: str | Path) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        np.save(p.with_suffix(".npy"), self.vectors)
        p.with_suffix(".jsonl").write_text(
            "\n".join(
                json.dumps({"id": c.id, "text": c.text, "metadata": c.metadata}, ensure_ascii=False)
                for c in self.chunks
            ),
            encoding="utf-8",
        )

    def load(self, path: str | Path) -> bool:
        p = Path(path)
        meta, vecs = p.with_suffix(".jsonl"), p.with_suffix(".npy")
        if not (meta.exists() and vecs.exists()):
            return False
        self.clear()
        chunks = [
            Chunk(**json.loads(line))
            for line in meta.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        stored = np.load(vecs)
        # embed_version mismatch = index bekaar (Part 14.3 ka asli incident)
        versions = {c.metadata.get("embed_version") for c in chunks}
        if versions - {self.model_version}:
            raise RuntimeError(
                f"Index embed_version {versions} != current {self.model_version}. "
                "Re-ingest zaroori hai."
            )
        self.chunks = chunks
        self.vectors = stored
        for c in chunks:
            tf = Counter(_terms(c.text))
            self._tf.append(tf)
            for term in tf:
                self._df[term] += 1
        self._avg_len = sum(sum(tf.values()) for tf in self._tf) / max(1, len(self._tf))
        return True

    def __len__(self) -> int:
        return len(self.chunks)
