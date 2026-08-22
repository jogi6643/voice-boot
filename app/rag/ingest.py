"""Ingestion pipeline (Part 3.1 — indexing pipeline).

load -> clean -> chunk -> embed -> upsert (metadata ke saath)

Yeh HTTP request mein sync nahi chalti — /rag/ingest job ID lautata hai aur
kaam background mein hota hai (Part 10.1 checklist).
"""

from __future__ import annotations

import re
from pathlib import Path

from app.config import Settings, get_settings
from app.logging_setup import get_logger
from app.rag.chunking import Chunk, chunk_document
from app.rag.store import VectorStore

log = get_logger("ingest")


def clean(text: str) -> str:
    text = text.replace("\r\n", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def load_kb(
    store: VectorStore, kb_dir: str | Path, settings: Settings | None = None
) -> dict:
    s = settings or get_settings()
    root = Path(kb_dir)
    files = sorted(root.rglob("*.md")) if root.exists() else []
    total_chunks = 0

    for path in files:
        raw = clean(path.read_text(encoding="utf-8"))
        meta = _front_matter(raw)
        chunks = chunk_document(
            _strip_front_matter(raw),
            source=str(path.relative_to(root)),
            metadata={
                "language": meta.get("language", "hi-IN"),
                "tenant_id": meta.get("tenant_id", "default"),
                "doc_type": meta.get("doc_type", "policy"),
                "version": meta.get("version", "1"),
            },
            max_tokens=s.chunk_size_tokens,
            overlap_tokens=s.chunk_overlap_tokens,
        )
        total_chunks += store.add(chunks)

    log.info("kb_loaded", fields={"files": len(files), "chunks": total_chunks})
    return {"files": len(files), "chunks": total_chunks, "index_size": len(store)}


def ingest_text(
    store: VectorStore, text: str, *, source: str, metadata: dict | None = None
) -> list[Chunk]:
    s = get_settings()
    chunks = chunk_document(
        clean(text),
        source=source,
        metadata=metadata or {},
        max_tokens=s.chunk_size_tokens,
        overlap_tokens=s.chunk_overlap_tokens,
    )
    store.add(chunks)
    return chunks


def _front_matter(text: str) -> dict:
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end == -1:
        return {}
    out = {}
    for line in text[3:end].strip().splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip()
    return out


def _strip_front_matter(text: str) -> str:
    if not text.startswith("---"):
        return text
    end = text.find("\n---", 3)
    return text[end + 4 :].lstrip() if end != -1 else text
