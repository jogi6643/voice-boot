"""Streaming TTS + prompt cache (Part 9.4).

Streaming TTS anivarya hai: poora vaakya banne tak chuppi nahi rakhni.
Aur baar-baar bole jaane wale vaakya (greeting, hold, error) pre-generate karke
cache karne se latency aur cost dono bachte hain.

Interface:
    async for chunk in tts.stream(text):   # PCM16 chunks
        send_to_caller(chunk)
"""

from __future__ import annotations

import hashlib
from typing import AsyncIterator

from app.config import Settings, get_settings
from app.logging_setup import get_logger
from app.voice.audio import tone
from app.voice.normalize import normalize_for_speech, to_ssml

log = get_logger("tts")

CHUNK_MS = 100  # itne-itne chunk mein audio bhejenge


class TTSCache:
    """Pre-generated audio — greeting/hold/error jaise fixed vaakyon ke liye.

    Production mein yeh S3/ElastiCache mein hota hai aur pod start par warm
    ho jaata hai; yahan process-local dict kaafi hai.
    """

    def __init__(self) -> None:
        self._store: dict[str, bytes] = {}
        self.hits = 0
        self.misses = 0

    @staticmethod
    def key(text: str, voice: str) -> str:
        return hashlib.sha1(f"{voice}::{text}".encode()).hexdigest()[:16]

    def get(self, text: str, voice: str) -> bytes | None:
        value = self._store.get(self.key(text, voice))
        if value is None:
            self.misses += 1
        else:
            self.hits += 1
        return value

    def put(self, text: str, voice: str, audio: bytes) -> None:
        self._store[self.key(text, voice)] = audio

    def __len__(self) -> int:
        return len(self._store)


# Part 9.4 — ye vaakya har call mein bolte hain, isliye pod start par hi
# bana lete hain. Per-call prewarm greeting ko block kar deta hai.
PREWARM_PHRASES_KEY = "voice.prewarm"


class BaseTTS:
    def __init__(self, settings: Settings | None = None, cache: TTSCache | None = None) -> None:
        self.s = settings or get_settings()
        # Cache process-wide shared hoti hai — har call apna cache banaye to
        # prewarm ka koi matlab nahi rehta.
        self.cache = cache if cache is not None else TTSCache()
        self.voice = "asha-hi-IN"
        self.realtime = True  # prewarm ke dauran off — pacing ki zaroorat nahi

    async def stream(self, text: str) -> AsyncIterator[bytes]:  # pragma: no cover
        raise NotImplementedError

    async def prewarm(self, phrases: list[str]) -> int:
        """Fixed phrases pehle se bana ke rakh lo — pod start par, call ke dauran nahi.

        Cache key normalized text par hai, isliye lookup wahi text dega jo
        _speak() bhejta hai.
        """
        count = 0
        self.realtime = False  # generation ko real-time pace karne ki zaroorat nahi
        try:
            for phrase in phrases:
                key_text = normalize_for_speech(phrase)
                if self.cache.get(key_text, self.voice) is not None:
                    continue
                audio = b"".join([chunk async for chunk in self.stream(phrase)])
                self.cache.put(key_text, self.voice, audio)
                count += 1
        finally:
            self.realtime = True
        log.info("tts_prewarmed", fields={"new": count, "cache_size": len(self.cache)})
        return count

    def cached(self, text: str) -> bytes | None:
        return self.cache.get(normalize_for_speech(text), self.voice)


class MockTTS(BaseTTS):
    """Offline TTS — text ki lambai ke hisaab se asli-jaisi audio deta hai.

    Kyun tone? Kyunki barge-in, echo guard aur "kitni der bola" ka poora
    behaviour asli audio par test hona chahiye. Text-to-length mapping se
    timing bhi vaastavik rehti hai (~13 characters/second bolne ki gati).
    """

    ttfb_ms = 140  # pehla audio chunk aane ka samay
    chars_per_second = 13.0

    async def stream(self, text: str) -> AsyncIterator[bytes]:
        import asyncio

        spoken = normalize_for_speech(text)
        cached = self.cache.get(spoken, self.voice)
        if cached is not None:
            for i in range(0, len(cached), self._chunk_bytes()):
                yield cached[i : i + self._chunk_bytes()]
            return

        if self.realtime:
            await asyncio.sleep(self.ttfb_ms / 1000)
        total_ms = max(300, int(len(spoken) / self.chars_per_second * 1000))
        emitted = 0
        while emitted < total_ms:
            step = min(CHUNK_MS, total_ms - emitted)
            # har chunk ki pitch thodi badalti hai — "bol raha hai" jaisa lage
            freq = 200 + (emitted // CHUNK_MS % 5) * 20
            yield tone(step, sample_rate=self.s.sample_rate, freq=freq, amplitude=0.2)
            emitted += step
            if self.realtime:
                await asyncio.sleep(step / 1000 * 0.15)  # real-time se tez, test ke liye

    def _chunk_bytes(self) -> int:
        return int(self.s.sample_rate * CHUNK_MS / 1000) * 2


class ElevenLabsTTS(BaseTTS):
    """Asli streaming TTS. Telephony ke liye 8kHz mu-law/PCM chahiye."""

    def __init__(
        self,
        settings: Settings | None = None,
        cache: TTSCache | None = None,
        voice_id: str = "21m00Tcm4TlvDq8ikWAM",
    ) -> None:
        super().__init__(settings, cache)
        self.voice_id = voice_id
        self.voice = f"elevenlabs:{voice_id}"

    async def stream(self, text: str) -> AsyncIterator[bytes]:
        import httpx

        spoken = normalize_for_speech(text)
        cached = self.cache.get(spoken, self.voice)
        if cached is not None:
            size = int(self.s.sample_rate * CHUNK_MS / 1000) * 2
            for i in range(0, len(cached), size):
                yield cached[i : i + size]
            return

        url = (
            f"https://api.elevenlabs.io/v1/text-to-speech/{self.voice_id}/stream"
            f"?output_format=pcm_8000&optimize_streaming_latency=3"
        )
        payload = {
            "text": spoken,
            "model_id": "eleven_turbo_v2_5",
            "voice_settings": {"stability": 0.4, "similarity_boost": 0.7},
        }
        headers = {"xi-api-key": self.s.elevenlabs_api_key}
        async with httpx.AsyncClient(timeout=30) as client:
            async with client.stream("POST", url, json=payload, headers=headers) as resp:
                resp.raise_for_status()
                async for chunk in resp.aiter_bytes():
                    if chunk:
                        yield chunk


class PollyTTS(BaseTTS):
    """AWS Polly — SSML support ke saath (numbers, pause, uchcharan)."""

    def __init__(
        self, settings: Settings | None = None, cache: TTSCache | None = None, voice_id: str = "Kajal"
    ) -> None:
        super().__init__(settings, cache)
        self.voice_id = voice_id
        self.voice = f"polly:{voice_id}"

    async def stream(self, text: str) -> AsyncIterator[bytes]:
        import asyncio

        import boto3

        cached = self.cache.get(normalize_for_speech(text), self.voice)
        if cached is not None:
            size = int(self.s.sample_rate * CHUNK_MS / 1000) * 2
            for i in range(0, len(cached), size):
                yield cached[i : i + size]
            return

        client = boto3.client("polly")
        response = await asyncio.to_thread(
            client.synthesize_speech,
            Text=to_ssml(text),
            TextType="ssml",
            OutputFormat="pcm",
            SampleRate=str(self.s.sample_rate),
            VoiceId=self.voice_id,
            Engine="neural",
        )
        stream = response["AudioStream"]
        size = int(self.s.sample_rate * CHUNK_MS / 1000) * 2
        while chunk := await asyncio.to_thread(stream.read, size):
            yield chunk


def build_tts(settings: Settings | None = None, cache: TTSCache | None = None) -> BaseTTS:
    s = settings or get_settings()
    if s.tts_provider == "elevenlabs":
        return ElevenLabsTTS(s, cache)
    if s.tts_provider == "polly":
        return PollyTTS(s, cache)
    return MockTTS(s, cache)
