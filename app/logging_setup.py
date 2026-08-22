"""Structured JSON logs + correlation ID (Part 14.2).

Poori observability ki reedh: correlation ID entry point par banti hai aur
har downstream call (STT, agent, RAG, tool, LLM, TTS) ke saath chalti hai.
"""

from __future__ import annotations

import json
import logging
import re
import sys
import time
import uuid
from contextvars import ContextVar

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")
call_id_var: ContextVar[str] = ContextVar("call_id", default="-")

# Part 8.3 / 14.2 — PII log mein raw nahi jaayega
_PII_PATTERNS = [
    (re.compile(r"\b\d{12,19}\b"), "[CARD_OR_ID]"),
    (re.compile(r"\b(?:\+91[\-\s]?)?[6-9]\d{9}\b"), "[PHONE]"),
    (re.compile(r"\b\d{4}\s?\d{4}\s?\d{4}\b"), "[AADHAAR]"),
    (re.compile(r"[\w.\-+]+@[\w\-]+\.\w+"), "[EMAIL]"),
]


def redact(text: str) -> str:
    """PII mask karo — store aur log dono se pehle (Part 8.3)."""
    for pattern, replacement in _PII_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def new_request_id(prefix: str = "req") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created))
            + f".{int(record.msecs):03d}Z",
            "level": record.levelname,
            "logger": record.name,
            "msg": redact(record.getMessage()),
            "request_id": request_id_var.get(),
            "call_id": call_id_var.get(),
        }
        extra = getattr(record, "extra_fields", None)
        if extra:
            payload.update(extra)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def setup_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())
    for noisy in ("uvicorn.access", "httpx", "httpcore"):
        logging.getLogger(noisy).setLevel("WARNING")


class Ctx(logging.LoggerAdapter):
    """Structured fields ke saath log karne ka chhota helper."""

    def process(self, msg, kwargs):
        fields = kwargs.pop("fields", None)
        if fields:
            kwargs.setdefault("extra", {})["extra_fields"] = fields
        return msg, kwargs


def get_logger(name: str) -> Ctx:
    return Ctx(logging.getLogger(name), {})
