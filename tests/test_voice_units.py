"""VAD, endpointing, barge-in aur text normalization (Part 9.3, 9.4)."""

from __future__ import annotations

from app.config import Settings
from app.voice.audio import rms_energy, silence, tone
from app.voice.normalize import (
    cap_sentences,
    digit_by_digit,
    indian_number_words,
    normalize_for_speech,
    readback_prompt,
    to_ssml,
)
from app.voice.vad import BargeInDetector, EnergyVAD, VadEvent


def frames(pcm: bytes, size: int):
    return [pcm[i : i + size] for i in range(0, len(pcm) - size + 1, size)]


def test_vad_detects_speech_start_and_endpoint():
    s = Settings(endpoint_silence_ms=200, vad_start_frames=3)
    vad = EnergyVAD(settings=s)
    speech = frames(tone(200, freq=300, amplitude=0.4), s.frame_bytes)
    quiet = frames(silence(400), s.frame_bytes)

    events = [vad.process(f) for f in speech]
    assert VadEvent.SPEECH_START in events

    tail = [vad.process(f) for f in quiet]
    assert VadEvent.SPEECH_END in tail
    # endpoint us frame par aaya jahan silence >= 200ms hua, pehle nahi
    assert tail.index(VadEvent.SPEECH_END) == s.endpoint_silence_ms // s.frame_ms - 1


def test_vad_ignores_low_level_noise():
    s = Settings()
    vad = EnergyVAD(settings=s)
    noise = frames(tone(300, freq=200, amplitude=0.004), s.frame_bytes)
    assert all(vad.process(f) is VadEvent.SILENCE for f in noise)


def test_vad_long_silence_prompt():
    s = Settings(max_silence_before_prompt_ms=200)
    vad = EnergyVAD(settings=s)
    events = [vad.process(f) for f in frames(silence(400), s.frame_bytes)]
    assert VadEvent.LONG_SILENCE in events


def test_barge_in_needs_sustained_speech_above_echo():
    s = Settings(barge_in_min_speech_ms=100)
    detector = BargeInDetector(settings=s)
    bot_audio = tone(100, freq=220, amplitude=0.3)
    detector.note_outgoing(bot_audio)

    # bot ki apni aawaz jitni energy — barge-in NAHI hona chahiye (echo)
    echo = frames(tone(200, freq=220, amplitude=0.3), s.frame_bytes)
    assert not any(detector.check(f, bot_speaking=True) for f in echo)

    # asli user, zyada tez — barge-in hona chahiye
    loud = frames(tone(200, freq=300, amplitude=0.9), s.frame_bytes)
    assert any(detector.check(f, bot_speaking=True) for f in loud)


def test_barge_in_ignored_when_bot_silent():
    detector = BargeInDetector(settings=Settings())
    loud = tone(200, freq=300, amplitude=0.9)[:320]
    assert detector.check(loud, bot_speaking=False) is False


def test_number_and_money_normalization():
    assert digit_by_digit("12345") == "1 2 3 4 5"
    assert indian_number_words(120000) == "ek lakh bees hazaar"
    assert indian_number_words(2026) == "do hazaar chhabbis"
    spoken = normalize_for_speech("Order 12345, Rs 1,20,000 due 20/08/2026")
    assert "1 2 3 4 5" in spoken
    assert "ek lakh bees hazaar rupaye" in spoken
    assert "20 August do hazaar chhabbis" in spoken


def test_readback_and_ssml():
    assert readback_prompt("12345", label="order number").startswith("Maine order number 1 2 3 4 5")
    ssml = to_ssml("Order 12345 in transit hai.")
    assert 'interpret-as="digits"' in ssml and ssml.startswith("<speak")


def test_cap_sentences_keeps_voice_replies_short():
    text = "Ek. Do. Teen. Chaar."
    assert cap_sentences(text, 2) == "Ek. Do."


def test_rms_energy_scales_with_amplitude():
    assert rms_energy(tone(100, amplitude=0.5)) > rms_energy(tone(100, amplitude=0.1))
    assert rms_energy(silence(100)) == 0.0
