#!/usr/bin/env python
"""KB ingest karke retrieval quality dikhao (Part 5.3 metrics).

Kaam ki cheez: yeh batata hai ki chunking theek hai ya nahi, aur hybrid search
kis query par kaam kar rahi hai. RAG debug karne ka pehla kadam yahi hai.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_settings
from app.rag.embeddings import build_embedder
from app.rag.ingest import load_kb
from app.rag.retriever import HybridRetriever
from app.rag.store import VectorStore

QUERIES = [
    "refund kitne din mein aata hai",
    "delivery free kab hai",
    "warranty mein paani ka damage cover hai",
    "late payment par kitni fee lagti hai",
    "bot insaan ko kab transfer kare",
]


def main() -> None:
    s = get_settings()
    store = VectorStore(build_embedder(s))
    stats = load_kb(store, s.kb_dir, s)
    print(f"\nIndex: {stats['files']} files -> {stats['chunks']} chunks "
          f"(embed_version={store.model_version})\n")

    sizes = [len(c.text) for c in store.chunks]
    print(f"Chunk size (chars): min={min(sizes)} avg={sum(sizes)//len(sizes)} max={max(sizes)}\n")

    retriever = HybridRetriever(store, s)
    for query in QUERIES:
        result = retriever.retrieve(query, channel="text")
        print(f"Q: {query}")
        print(f"   strategy={result.strategy}  hits={len(result.hits)}")
        for hit in result.hits:
            print(
                f"   - {hit.chunk.metadata['source']:<24} "
                f"score={hit.score:.3f} vec={hit.vector_score:.3f} lex={hit.lexical_score:.2f} "
                f"| {hit.chunk.metadata.get('heading', '')[:40]}"
            )
        print()


if __name__ == "__main__":
    main()
