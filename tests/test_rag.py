"""Chunking, hybrid retrieval, RRF aur threshold (Part 4, Part 5)."""

from __future__ import annotations

from app.llm.budget import count_tokens
from app.rag.chunking import chunk_document, split_markdown
from app.rag.retriever import reciprocal_rank_fusion
from app.rag.store import Hit
from app.rag.chunking import Chunk


DOC = """# Policy

## Refund
Refund 7 din mein milta hai. UPI par 3 din.

## Delivery
Delivery 2 se 3 din. Free above 1000.
"""


def test_split_markdown_keeps_heading_path():
    sections = split_markdown(DOC)
    headings = [h for h, _ in sections]
    assert "Policy > Refund" in headings
    assert "Policy > Delivery" in headings


def test_chunks_carry_source_and_heading_metadata():
    chunks = chunk_document(DOC, source="policy.md", metadata={"tenant_id": "t1"})
    assert chunks
    for c in chunks:
        assert c.metadata["source"] == "policy.md"
        assert c.metadata["tenant_id"] == "t1"
        assert c.metadata["heading"].startswith("Policy")
        # heading chunk text ke andar bhi hai — citation aur retrieval dono ke liye
        assert c.metadata["heading"].split(" > ")[-1] in c.text


def test_chunk_respects_token_budget():
    long_doc = "# H\n\n" + "\n\n".join(f"Yeh paragraph number {i} hai. " * 12 for i in range(12))
    chunks = chunk_document(long_doc, source="long.md", max_tokens=120, overlap_tokens=30)
    assert len(chunks) > 1
    assert all(count_tokens(c.text) <= 200 for c in chunks)  # heading + slack


def test_retrieval_finds_right_document(retriever):
    result = retriever.retrieve("refund kitne din mein aata hai", channel="text")
    assert result.has_context
    assert any("refund" in s for s in result.sources())
    assert "[1]" in result.as_context()  # citation numbering


def test_lexical_beats_pure_vector_on_exact_keyword(store):
    lexical = store.lexical_search("IMEI", 3)
    assert lexical and "warranty" in lexical[0].chunk.metadata["source"]


def test_tenant_filter_isolates_data(store, retriever):
    store.add([Chunk(id="x#0", text="Secret tenant B refund niyam 99 din.", metadata={"source": "b.md", "tenant_id": "tenant_b"})])
    result = retriever.retrieve("refund niyam", channel="text", filters={"tenant_id": "default"})
    assert all(h.chunk.metadata.get("tenant_id") == "default" for h in result.hits)


def test_low_relevance_returns_no_context(retriever):
    result = retriever.retrieve("quantum chromodynamics ka lagrangian", channel="text")
    assert not result.has_context  # "pata nahi" kehna hi sahi jawab hai


def test_rrf_fuses_by_rank_not_raw_score():
    def hit(cid, vec=0.0, lex=0.0):
        return Hit(chunk=Chunk(id=cid, text=cid), score=0.0, vector_score=vec, lexical_score=lex)

    vector = [hit("a", vec=0.9), hit("b", vec=0.5)]
    lexical = [hit("b", lex=40.0), hit("c", lex=2.0)]
    fused = reciprocal_rank_fusion(vector, lexical)
    ids = [h.chunk.id for h in fused]
    # b dono lists mein hai — BM25 ka bada raw score 40 fusion ko hijack nahi karta
    assert ids[0] == "b"
    assert set(ids) == {"a", "b", "c"}


def test_rerank_does_not_wipe_out_valid_results(store, settings):
    """Threshold recall stage par lagna chahiye, rerank ke baad nahi.

    Yeh asli bug tha: reranker keyword-overlap wale chunks upar kar deta tha
    jinka vector score kam hota tha, aur baad mein lagne wala threshold poora
    result set phenk deta tha — bot "jaankari nahi hai" bol kar escalate kar
    deta tha jabki evidence maujood tha.
    """
    from app.config import Settings
    from app.rag.retriever import HybridRetriever

    query = "delivery late hui to kya milega policy mein"
    off = HybridRetriever(store, Settings(rerank_enabled_voice=False)).retrieve(query, channel="voice")
    on = HybridRetriever(store, Settings(rerank_enabled_voice=True)).retrieve(query, channel="voice")

    assert off.has_context, "baseline mein context milna chahiye"
    assert on.has_context, "rerank on karne se context gayab nahi hona chahiye"
    assert on.strategy == "hybrid+rerank"


def test_voice_channel_skips_reranker(retriever):
    voice = retriever.retrieve("refund policy", channel="voice")
    text = retriever.retrieve("refund policy", channel="text")
    assert voice.strategy == "hybrid"  # +150ms bacha
    assert text.strategy == "hybrid+rerank"
