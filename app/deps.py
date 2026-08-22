"""Auth, rate limiting, correlation ID (Part 10.1 production checklist)."""

from __future__ import annotations

import time
from collections import defaultdict, deque
from dataclasses import dataclass

from fastapi import Header, HTTPException, Request

from app.config import get_settings
from app.logging_setup import new_request_id, request_id_var


@dataclass
class Principal:
    """Kaun call kar raha hai — multi-tenant scope isi se aata hai."""

    api_key: str
    tenant_id: str = "default"

    @property
    def key_id(self) -> str:
        return f"{self.api_key[:4]}***"


async def verify_token(
    x_api_key: str = Header(default=""), x_tenant_id: str = Header(default="default")
) -> Principal:
    settings = get_settings()
    if x_api_key not in settings.api_key_set:
        raise HTTPException(
            status_code=401,
            detail={"code": "UNAUTHORIZED", "message": "X-API-Key galat ya missing hai"},
        )
    return Principal(api_key=x_api_key, tenant_id=x_tenant_id)


class RateLimiter:
    """Per-key sliding window. Ek grahak poora LLM budget nahi jala sakta.

    Single-pod ke liye theek; multi-pod par yeh counter Redis mein jaana chahiye
    (INCR + EXPIRE), warna limit pods ki ginti se multiply ho jaati hai.
    """

    def __init__(self, limit: int = 60, window_s: int = 60) -> None:
        self.limit = limit
        self.window = window_s
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str) -> None:
        now = time.time()
        hits = self._hits[key]
        while hits and now - hits[0] > self.window:
            hits.popleft()
        if len(hits) >= self.limit:
            raise HTTPException(
                status_code=429,
                detail={
                    "code": "RATE_LIMITED",
                    "message": f"{self.limit} req/{self.window}s se zyada",
                },
            )
        hits.append(now)


limiter = RateLimiter()


async def rate_limit(principal: Principal) -> None:
    limiter.check(f"{principal.tenant_id}:{principal.api_key}")


async def correlation_id(request: Request, x_request_id: str = Header(default="")) -> str:
    """Client ne ID bheji to wahi aage badhao — cross-service trace tootna nahi chahiye."""
    rid = x_request_id or new_request_id()
    request_id_var.set(rid)
    request.state.request_id = rid
    return rid
