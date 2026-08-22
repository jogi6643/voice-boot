"""CallSession — barge-in, filler, silence aur STT failure (Part 9.2, 9.3, 9.6).

Yahan transport fake hai (audio ek list mein jaata hai) par baaki sab asli:
VAD, endpointing, agent, TTS timing.
"""

from __future__ import annotations

import asyncio

import pytest

from app.config import Settings
from app.voice.audio import silence, tone
from app.voice.session import CallSession


class FakeTransport:
    def __init__(self) -> None:
        self.audio: list[bytes] = []
        self.clears = 0
        self.hangups: list[str] = []

    async def send_audio(self, pcm: bytes) -> None:
        self.audio.append(pcm)

    async def clear_audio(self) -> None:
        self.clears += 1

    async def end_call(self, reason: str) -> None:
        self.hangups.append(reason)

    @property
    def audio_bytes(self) -> int:
        return sum(len(a) for a in self.audio)


def frames(pcm: bytes, size: int):
    return [pcm[i : i + size] for i in range(0, len(pcm) - size + 1, size)]


@pytest.fixture
def voice_settings() -> Settings:
    return Settings(
        endpoint_silence_ms=200,
        max_silence_before_prompt_ms=800,
        barge_in_min_speech_ms=100,
        filler_after_ms=100,
        max_stt_retries=1,
        redis_url="redis://127.0.0.1:6399/15",
    )


async def make_session(agent, voice_settings, transport: FakeTransport) -> CallSession:
    from app.agent.prompts import FALLBACKS
    from app.voice.stt import MockSTT
    from app.voice.tts import MockTTS

    tts = MockTTS(voice_settings)
    # Prod mein yeh pod start par hota hai (runtime.start), call ke dauran nahi
    await tts.prewarm([FALLBACKS["greeting"], FALLBACKS["filler"], FALLBACKS["handoff"]])

    session = CallSession(
        call_id="call_test",
        agent=agent,
        stt=MockSTT(voice_settings),
        tts=tts,
        send_audio=transport.send_audio,
        clear_audio=transport.clear_audio,
        end_call=transport.end_call,
        settings=voice_settings,
    )
    await session.start()
    return session


async def speak_utterance(session, voice_settings, text: str, *, ms: int = 300) -> None:
    """User bola — audio frames + scripted transcript, phir chuppi (endpoint)."""
    await session.on_control({"type": "utterance", "text": text, "confidence": 0.93})
    for f in frames(tone(ms, freq=290, amplitude=0.4), voice_settings.frame_bytes):
        await session.on_frame(f)
    for f in frames(silence(400), voice_settings.frame_bytes):
        await session.on_frame(f)


async def test_greeting_uses_cached_audio_and_speaks(agent, voice_settings):
    transport = FakeTransport()
    session = await make_session(agent, voice_settings, transport)
    assert transport.audio_bytes > 0
    assert session.tts.cache.hits >= 1, "greeting cache se aana chahiye"
    await session.close()


async def test_full_turn_measures_perceived_latency(agent, voice_settings):
    transport = FakeTransport()
    session = await make_session(agent, voice_settings, transport)
    await speak_utterance(session, voice_settings, "mera order 12345 kahan hai")
    await asyncio.wait_for(session._turn_task, timeout=10)

    record = session.transcript[-1]
    assert record.intent == "order_status"
    assert record.perceived_ms > 0, "first-audio timestamp mark hona chahiye"
    assert record.trace["spans"], "per-stage trace hona chahiye"
    assert {"stt", "agent"} <= {s["stage"] for s in record.trace["spans"]}
    await session.close()


async def test_barge_in_stops_tts_clears_buffer_and_cancels_generation(agent, voice_settings):
    transport = FakeTransport()
    session = await make_session(agent, voice_settings, transport)

    await session.on_control({"type": "utterance", "text": "refund policy kya hai", "confidence": 0.93})
    for f in frames(tone(300, freq=290, amplitude=0.4), voice_settings.frame_bytes):
        await session.on_frame(f)
    for f in frames(silence(400), voice_settings.frame_bytes):
        await session.on_frame(f)

    # Bot bolna shuru kare, uska intezaar
    for _ in range(200):
        await asyncio.sleep(0.01)
        if session.bot_speaking:
            break
    assert session.bot_speaking, "bot bol raha hona chahiye"

    # User beech mein bola — tez aawaz
    for f in frames(tone(300, freq=340, amplitude=0.95), voice_settings.frame_bytes):
        await session.on_frame(f)

    assert transport.clears >= 1, "queued audio clear hona chahiye"
    assert session.bot_speaking is False, "TTS turant rukna chahiye"

    await asyncio.sleep(0.05)  # cancellation deliver hone do
    assert session._agent_task.done(), "chal rahi LLM generation cancel honi chahiye"
    await session.close()


async def test_low_confidence_asks_again_then_escalates(agent, voice_settings):
    transport = FakeTransport()
    session = await make_session(agent, voice_settings, transport)

    for _ in range(2):
        await session.on_control({"type": "utterance", "text": "kuch bhi", "confidence": 0.1})
        for f in frames(tone(300, freq=290, amplitude=0.4), voice_settings.frame_bytes):
            await session.on_frame(f)
        for f in frames(silence(400), voice_settings.frame_bytes):
            await session.on_frame(f)
        await asyncio.wait_for(session._turn_task, timeout=10)

    assert session.escalated is True, "do baar fail = insaan ko transfer"
    await session.close()


async def test_long_silence_prompts_then_hangs_up(agent, voice_settings):
    transport = FakeTransport()
    session = await make_session(agent, voice_settings, transport)
    for _ in range(2):
        for f in frames(silence(1000), voice_settings.frame_bytes):
            await session.on_frame(f)
    assert session.silence_prompts >= 1
    assert transport.hangups == ["silence"]


async def test_silence_prompt_not_sent_while_turn_in_flight(agent, voice_settings):
    """Bot soch raha ho to "kya aap line par hain?" nahi poochhna chahiye."""
    transport = FakeTransport()
    session = await make_session(agent, voice_settings, transport)
    await speak_utterance(session, voice_settings, "mera order 12345 kahan hai")
    # turn chal raha hai, ab lambi chuppi bhejo
    for f in frames(silence(1200), voice_settings.frame_bytes):
        await session.on_frame(f)
    assert session.silence_prompts == 0
    assert transport.hangups == []
    await asyncio.wait_for(session._turn_task, timeout=10)
    await session.close()


async def test_call_summary_has_transcript_for_handoff(agent, voice_settings):
    transport = FakeTransport()
    session = await make_session(agent, voice_settings, transport)
    await speak_utterance(session, voice_settings, "mera order 12345 kahan hai")
    await asyncio.wait_for(session._turn_task, timeout=10)

    summary = session.summary()
    assert summary["turns"] == 1
    assert summary["transcript"][0]["user"] == "mera order 12345 kahan hai"
    assert summary["avg_perceived_ms"] > 0
    await session.close()
