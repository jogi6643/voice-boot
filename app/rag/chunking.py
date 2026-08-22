"""Chunking — RAG ki sabse underrated cheez (Part 4.3).

Niyam jo yahan laagu hain:
  * Structure ke hisaab se todo (heading/paragraph), fixed characters par nahi
  * Overlap rakho taaki seema par matlab na toote
  * Har chunk mein metadata: source, heading, language, tenant — filter aur
    citation dono isi se aate hain
  * Bahut bade chunk = shor, bahut chhote = adhoora matlab
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.llm.budget import count_tokens


@dataclass
class Chunk:
    id: str
    text: str
    metadata: dict = field(default_factory=dict)


_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")


def split_markdown(text: str) -> list[tuple[str, str]]:
    """(heading_path, section_text) — heading structure preserve karke."""
    sections: list[tuple[str, str]] = []
    stack: list[str] = []
    buf: list[str] = []

    def flush() -> None:
        body = "\n".join(buf).strip()
        if body:
            sections.append((" > ".join(stack), body))
        buf.clear()

    for line in text.splitlines():
        m = _HEADING.match(line)
        if m:
            flush()
            level = len(m.group(1))
            stack[:] = stack[: level - 1]
            stack.append(m.group(2).strip())
        else:
            buf.append(line)
    flush()
    return sections


def chunk_document(
    text: str,
    *,
    source: str,
    metadata: dict | None = None,
    max_tokens: int = 320,
    overlap_tokens: int = 60,
) -> list[Chunk]:
    base_meta = dict(metadata or {})
    chunks: list[Chunk] = []

    for heading, body in split_markdown(text):
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
        current: list[str] = []
        current_tokens = 0

        def emit() -> None:
            nonlocal current, current_tokens
            if not current:
                return
            body_text = "\n\n".join(current)
            # Heading chunk ke andar rakho — retrieval aur citation dono behtar
            full = f"{heading}\n{body_text}" if heading else body_text
            cid = f"{source}#{len(chunks)}"
            chunks.append(
                Chunk(
                    id=cid,
                    text=full,
                    metadata={**base_meta, "source": source, "heading": heading},
                )
            )
            # overlap: aakhri paragraph agle chunk mein bhi
            tail = current[-1] if overlap_tokens and len(current) > 1 else None
            current = [tail] if tail and count_tokens(tail) <= overlap_tokens else []
            current_tokens = count_tokens(current[0]) if current else 0

        for para in paragraphs:
            ptokens = count_tokens(para)
            if ptokens > max_tokens:  # ek hi bada paragraph — vaakya par todo
                emit()
                for sentence_group in _split_long(para, max_tokens):
                    chunks.append(
                        Chunk(
                            id=f"{source}#{len(chunks)}",
                            text=f"{heading}\n{sentence_group}" if heading else sentence_group,
                            metadata={**base_meta, "source": source, "heading": heading},
                        )
                    )
                continue
            if current_tokens + ptokens > max_tokens:
                emit()
            current.append(para)
            current_tokens += ptokens
        emit()

    return chunks


def _split_long(paragraph: str, max_tokens: int) -> list[str]:
    sentences = re.split(r"(?<=[.!?।])\s+", paragraph)
    out, buf, size = [], [], 0
    for s in sentences:
        st = count_tokens(s)
        if size + st > max_tokens and buf:
            out.append(" ".join(buf))
            buf, size = [], 0
        buf.append(s)
        size += st
    if buf:
        out.append(" ".join(buf))
    return out
