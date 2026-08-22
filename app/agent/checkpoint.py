"""Checkpointer — LangGraph state persist karna (Part 6.4).

Do kaam isse hote hain, dono voicebot mein zaroori:
  1. Call kat gayi aur grahak dobara juda -> usi state se conversation jaari
     (thread_id = call SID / customer ID)
  2. Sensitive action se pehle interrupt -> approval ke baad wahin se aage

Redis pehli pasand hai; na mile to MemorySaver par gir jaate hain taaki local
demo bina infra chale (par prod mein yeh galat hai — pod gira, state gayi).
"""

from __future__ import annotations

from typing import Any, AsyncIterator, Sequence

from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
)
from langgraph.checkpoint.memory import MemorySaver

from app.config import Settings, get_settings
from app.logging_setup import get_logger

log = get_logger("checkpoint")


class RedisCheckpointSaver(BaseCheckpointSaver):
    """Minimal Redis checkpointer — thread_id par latest + history.

    Layout:
      cp:{thread}:latest        -> checkpoint id
      cp:{thread}:{cp_id}       -> serialized checkpoint + metadata + parent
      cp:{thread}:{cp_id}:w     -> pending writes (interrupt/resume ke liye)
      cp:{thread}:index         -> sorted list of checkpoint ids
    """

    def __init__(self, client: Any, *, ttl_seconds: int) -> None:
        super().__init__()
        self.r = client
        self.ttl = ttl_seconds

    # ---- helpers ----
    @staticmethod
    def _thread(config: dict) -> str:
        return config["configurable"]["thread_id"]

    @staticmethod
    def _ns(config: dict) -> str:
        return config["configurable"].get("checkpoint_ns", "")

    def _key(self, thread: str, *parts: str) -> str:
        return ":".join(["cp", thread, *parts])

    def _dump(self, obj: Any) -> str:
        import base64

        type_, blob = self.serde.dumps_typed(obj)
        return f"{type_}::{base64.b64encode(blob).decode()}"

    def _load(self, raw: str) -> Any:
        import base64

        type_, b64 = raw.split("::", 1)
        return self.serde.loads_typed((type_, base64.b64decode(b64)))

    # ---- async API (voicebot sirf yahi istemaal karta hai) ----
    async def aput(
        self,
        config: dict,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> dict:
        thread, ns = self._thread(config), self._ns(config)
        cp_id = checkpoint["id"]
        parent = config["configurable"].get("checkpoint_id")
        payload = {
            "checkpoint": self._dump(checkpoint),
            "metadata": self._dump(dict(metadata)),
            "parent": parent or "",
            "ns": ns,
        }
        pipe = self.r.pipeline()
        pipe.hset(self._key(thread, cp_id), mapping=payload)
        pipe.expire(self._key(thread, cp_id), self.ttl)
        pipe.rpush(self._key(thread, "index"), cp_id)
        pipe.expire(self._key(thread, "index"), self.ttl)
        pipe.set(self._key(thread, "latest"), cp_id, ex=self.ttl)
        await pipe.execute()
        return {
            "configurable": {
                "thread_id": thread,
                "checkpoint_ns": ns,
                "checkpoint_id": cp_id,
            }
        }

    async def aput_writes(
        self, config: dict, writes: Sequence[tuple[str, Any]], task_id: str, task_path: str = ""
    ) -> None:
        thread = self._thread(config)
        cp_id = config["configurable"].get("checkpoint_id", "")
        key = self._key(thread, cp_id, "w")
        pipe = self.r.pipeline()
        for idx, (channel, value) in enumerate(writes):
            pipe.hset(key, f"{task_id}:{idx}", self._dump((channel, value)))
        pipe.expire(key, self.ttl)
        await pipe.execute()

    async def aget_tuple(self, config: dict) -> CheckpointTuple | None:
        thread, ns = self._thread(config), self._ns(config)
        cp_id = config["configurable"].get("checkpoint_id")
        if not cp_id:
            cp_id = await self.r.get(self._key(thread, "latest"))
        if not cp_id:
            return None
        raw = await self.r.hgetall(self._key(thread, cp_id))
        if not raw:
            return None
        writes_raw = await self.r.hgetall(self._key(thread, cp_id, "w"))
        pending = []
        for field, value in sorted(writes_raw.items()):
            task_id = field.split(":")[0]
            channel, val = self._load(value)
            pending.append((task_id, channel, val))
        parent_config = (
            {
                "configurable": {
                    "thread_id": thread,
                    "checkpoint_ns": ns,
                    "checkpoint_id": raw["parent"],
                }
            }
            if raw.get("parent")
            else None
        )
        return CheckpointTuple(
            config={
                "configurable": {
                    "thread_id": thread,
                    "checkpoint_ns": ns,
                    "checkpoint_id": cp_id,
                }
            },
            checkpoint=self._load(raw["checkpoint"]),
            metadata=self._load(raw["metadata"]),
            parent_config=parent_config,
            pending_writes=pending or None,
        )

    async def alist(
        self,
        config: dict | None,
        *,
        filter: dict | None = None,
        before: dict | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        if config is None:
            return
        thread = self._thread(config)
        ids = await self.r.lrange(self._key(thread, "index"), 0, -1)
        for cp_id in reversed(ids):
            if before and cp_id >= before["configurable"].get("checkpoint_id", ""):
                continue
            tup = await self.aget_tuple(
                {"configurable": {**config["configurable"], "checkpoint_id": cp_id}}
            )
            if tup is None:
                continue
            yield tup
            if limit:
                limit -= 1
                if limit <= 0:
                    return

    async def adelete_thread(self, thread_id: str) -> None:
        ids = await self.r.lrange(self._key(thread_id, "index"), 0, -1)
        keys = [self._key(thread_id, "latest"), self._key(thread_id, "index")]
        keys += [self._key(thread_id, i) for i in ids]
        keys += [self._key(thread_id, i, "w") for i in ids]
        if keys:
            await self.r.delete(*keys)


async def build_checkpointer(settings: Settings | None = None) -> BaseCheckpointSaver:
    s = settings or get_settings()
    try:
        import redis.asyncio as aioredis

        client = aioredis.from_url(s.redis_url, decode_responses=True)
        await client.ping()
        log.info("checkpointer_redis", fields={"url": s.redis_url})
        return RedisCheckpointSaver(client, ttl_seconds=s.session_ttl_seconds)
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "checkpointer_memory_fallback",
            fields={"error": str(exc), "warning": "prod mein Redis zaroori hai"},
        )
        return MemorySaver()
