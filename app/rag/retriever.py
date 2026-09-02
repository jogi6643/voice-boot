"""Do-charnon wala retrieval — production pattern (Part 5.1).

Stage 1 (recall)    : hybrid search — vector + BM25, RRF se fuse, metadata filter
Stage 2 (precision) : reranker se Top-K chuno
Voice channel par reranker band rehta hai (+150ms bhaari hai) — yeh sachet
nirnay hai, samjhauta nahi (Part 15 ka aakhri point).
"""

from __future__ import annotations

from dataclasses import dataclass

from app.config import Settings, get_settings
from app.logging_setup import get_logger
from app.observability import rag_no_context, rag_queries, rag_retrieved
from app.rag.store import Hit, VectorStore

log = get_logger("rag")


@dataclass
class RetrievalResult:
    hits: list[Hit]
    query: str
    strategy: str

    @property
    def has_context(self) -> bool:
        return bool(self.hits)

    def as_context(self) -> str:
        """Prompt mein jaane wala context — citation ke saath, taaki jawab
        traceable ho aur guardrail source check kar sake."""
        return "\n\n".join(
            f"[{i + 1}] (source: {h.chunk.metadata.get('source')}"
            f"{', ' + h.chunk.metadata['heading'] if h.chunk.metadata.get('heading') else ''})\n"
            f"{h.chunk.text}"
            for i, h in enumerate(self.hits)
        )

    def sources(self) -> list[str]:
        seen, out = set(), []
        for h in self.hits:
            src = h.chunk.metadata.get("source", "unknown")
            if src not in seen:
                seen.add(src)
                out.append(src)
        return out


def reciprocal_rank_fusion(*ranked_lists: list[Hit], k: int = 60) -> list[Hit]:
    """RRF — scores ko normalize karne ki zaroorat nahi, rank kaafi hai.

    Isliye yeh hybrid search ka sabse robust fusion hai: cosine 0-1 mein hai
    aur BM25 unbounded, unhe seedha jodna galat hota hai.
    """
    fused: dict[str, Hit] = {}
    scores: dict[str, float] = {}
    for ranked in ranked_lists:
        for rank, hit in enumerate(ranked):
            cid = hit.chunk.id
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (k + rank + 1)
            if cid not in fused:
                fused[cid] = hit
            else:  # dono lists mein aaya — dono scores rakho (debugging ke liye)
                fused[cid].vector_score = max(fused[cid].vector_score, hit.vector_score)
                fused[cid].lexical_score = max(fused[cid].lexical_score, hit.lexical_score)
    for cid, hit in fused.items():
        hit.score = scores[cid]
    return sorted(fused.values(), key=lambda h: -h.score)


class KeywordReranker:
    """Cross-encoder ka jagah lene wala halka reranker (offline demo).

    Production mein yahan cross-encoder/bge-reranker ya Cohere rerank aata hai.
    Interface same rehta hai: (query, hits) -> reordered hits.
    """

    def rerank(self, query: str, hits: list[Hit], top_k: int) -> list[Hit]:
        import re

        q = {w for w in re.findall(r"\w+", query.lower()) if len(w) > 2}
        for h in hits:
            words = set(re.findall(r"\w+", h.chunk.text.lower()))
            overlap = len(q & words) / max(len(q), 1)
            heading = h.chunk.metadata.get("heading", "").lower()
            heading_bonus = 0.2 if q & set(re.findall(r"\w+", heading)) else 0.0
            h.score = 0.6 * overlap + heading_bonus + 0.4 * h.vector_score
        return sorted(hits, key=lambda h: -h.score)[:top_k]


class HybridRetriever:
    def __init__(
        self,
        store: VectorStore,
        settings: Settings | None = None,
        reranker: KeywordReranker | None = None,
    ) -> None:
        self.store = store
        self.s = settings or get_settings()
        self.reranker = reranker or KeywordReranker()

    def retrieve(
        self,
        query: str,
        *,
        channel: str = "voice",
        filters: dict | None = None,
        top_k: int | None = None,
    ) -> RetrievalResult:
        rag_queries.inc()
        top_k = top_k or self.s.retrieval_top_k
        candidates = self.s.retrieval_candidates

        vector_hits = self.store.vector_search(query, candidates, filters)
        lexical_hits = self.store.lexical_search(query, candidates, filters)
        fused = reciprocal_rank_fusion(vector_hits, lexical_hits)

        # Threshold RECALL stage par lagta hai, rerank ke BAAD nahi.
        # Kyun: sawaal hai "KB mein kuch relevant hai ya nahi" — yeh candidate
        # set ka sawaal hai. Rerank sirf "inmein se best kaun" tay karta hai aur
        # apne hisaab se dobara sort karta hai, isliye uske baad vector_score
        # ranking signal raha hi nahi. Baad mein check karne par reranker ke
        # promote kiye chunks threshold se neeche gir sakte hain aur poora
        # result set phenk diya jaata hai — bot "jaankari nahi hai" bol kar
        # escalate kar deta hai jabki evidence maujood tha.
        best_vector = max((h.vector_score for h in fused), default=0.0)
        if best_vector < self.s.min_relevance_score:
            rag_no_context.inc()
            log.info(
                "no_relevant_context",
                fields={"query": query[:120], "best_vector": round(best_vector, 3)},
            )
            rag_retrieved.observe(0)
            return RetrievalResult(hits=[], query=query, strategy="hybrid")

        use_rerank = (
            self.s.rerank_enabled_voice if channel == "voice" else self.s.rerank_enabled_text
        )
        if use_rerank and fused:
            hits = self.reranker.rerank(query, fused[:candidates], top_k)
            strategy = "hybrid+rerank"
        else:
            hits = fused[:top_k]
            strategy = "hybrid"

        rag_retrieved.observe(len(hits))
        return RetrievalResult(hits=hits, query=query, strategy=strategy)
