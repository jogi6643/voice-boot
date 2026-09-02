"""Saari configuration ek jagah — ConfigMap/Secret se inject hoti hai (Part 11).

Niyam: code mein koi key hard-code nahi. Har provider ka default "mock" hai,
taaki project bina kisi API key ke bhi poora chal jaaye (interview demo ke liye).
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # ---- service ----
    app_name: str = "voice-gateway"
    env: Literal["local", "dev", "prod"] = "local"
    log_level: str = "INFO"
    api_keys: str = "dev-key"  # comma separated; Secret se aata hai

    # ---- providers: mock = offline, koi key nahi chahiye ----
    stt_provider: Literal["mock", "deepgram"] = "mock"
    tts_provider: Literal["mock", "elevenlabs", "polly"] = "mock"
    llm_provider: Literal["mock", "anthropic", "openai", "vllm"] = "mock"
    embedding_provider: Literal["local", "openai"] = "local"

    deepgram_api_key: str = ""
    elevenlabs_api_key: str = ""
    anthropic_api_key: str = ""
    openai_api_key: str = ""
    vllm_base_url: str = "http://llm-server:8000/v1"

    # Part 1.4 — model selection: chhota model routing ke liye, bada jawab ke liye
    llm_model_fast: str = "claude-haiku-4-5-20251001"
    llm_model_main: str = "claude-sonnet-5"
    llm_temperature_extract: float = 0.0
    llm_temperature_chat: float = 0.3

    # ---- state / memory (Part 8) ----
    redis_url: str = "redis://localhost:6379/0"
    session_ttl_seconds: int = 24 * 3600
    transcript_ttl_days: int = 90

    # Part 8.2 — token budget: har hisse ka kota fix.
    # System prompt authored asset hai (user data nahi) — ise kaatna kabhi sahi
    # nahi. VOICE_SYSTEM_PROMPT ~370 tokens ka hai, isliye headroom ke saath 480.
    # Prompt badhaayein to yeh bhi badhaiye — test isse pakadta hai.
    budget_system_tokens: int = 480
    budget_facts_tokens: int = 120
    budget_summary_tokens: int = 220
    budget_recent_turns: int = 6
    budget_rag_tokens: int = 1500

    # ---- RAG (Part 3, 4, 5) ----
    kb_dir: str = "data/kb"
    chunk_size_tokens: int = 320
    chunk_overlap_tokens: int = 60
    retrieval_candidates: int = 20  # stage-1 recall
    retrieval_top_k: int = 3  # stage-2 precision (voice = chhota context)
    hybrid_alpha: float = 0.6  # vector vs lexical weight
    rerank_enabled_voice: bool = False  # +150ms — voice par band (Part 15 trade-off)
    rerank_enabled_text: bool = True
    min_relevance_score: float = 0.25

    # ---- voice (Part 9) ----
    sample_rate: int = 8000  # telephony
    frame_ms: int = 20
    vad_energy_threshold: float = 0.015
    vad_start_frames: int = 3  # ~60ms speech => turn shuru
    endpoint_silence_ms: int = 420  # Part 9.2: 150-400ms target, telephony par 420
    barge_in_min_speech_ms: int = 200  # echo/khaansi se bachne ke liye
    max_silence_before_prompt_ms: int = 8000
    max_call_seconds: int = 900
    filler_after_ms: int = 900  # tool 900ms se lamba => filler bajao
    max_reply_sentences: int = 2  # phone par 2 chhote vaakya se zyada nahi

    # ---- tools (Part 7, 10) ----
    backend_base_url: str = "http://localhost:9100"
    tool_timeout_seconds: float = 2.5
    tool_max_retries: int = 1
    mcp_enabled: bool = False
    mcp_server_url: str = "http://localhost:9200/mcp"

    # ---- safety / escalation (Part 9.6, 15) ----
    low_confidence_threshold: float = 0.55
    max_stt_retries: int = 2
    max_agent_steps: int = 6
    repeat_loop_threshold: int = 3
    human_approval_tools: str = "create_refund,disconnect_service"

    @property
    def api_key_set(self) -> set[str]:
        return {k.strip() for k in self.api_keys.split(",") if k.strip()}

    @property
    def approval_tools(self) -> set[str]:
        return {t.strip() for t in self.human_approval_tools.split(",") if t.strip()}

    @property
    def frame_bytes(self) -> int:
        return int(self.sample_rate * self.frame_ms / 1000) * 2  # 16-bit PCM


@lru_cache
def get_settings() -> Settings:
    return Settings()
