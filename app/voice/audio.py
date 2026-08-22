"""Audio helpers — telephony 8kHz, 16-bit PCM, mu-law (Part 9).

Telephony ki audio 8kHz mu-law hoti hai (Twilio/Exotel media stream isi mein
aata hai). STT ko aksar linear PCM chahiye, isliye conversion yahan hai.
Yaad rakhein: 8kHz quality STT accuracy girati hai — isliye domain vocabulary
boosting aur numbers ka readback confirmation zaroori hai.
"""

from __future__ import annotations

import base64
import math
import struct

try:  # audioop Python 3.13 mein hata diya gaya hai
    import audioop  # type: ignore
except ModuleNotFoundError:  # pragma: no cover
    try:
        import audioop_lts as audioop  # type: ignore  # pip install audioop-lts
    except ModuleNotFoundError:
        audioop = None  # type: ignore

_MULAW_BIAS = 0x84
_MULAW_CLIP = 8159  # 14-bit domain clip (G.711)
# G.711 (Sun reference) segment ends — bit-exact mu-law ke liye
_SEG_UEND = (0x3F, 0x7F, 0xFF, 0x1FF, 0x3FF, 0x7FF, 0xFFF, 0x1FFF)


def mulaw_to_pcm16(payload: bytes) -> bytes:
    if audioop is not None:
        return audioop.ulaw2lin(payload, 2)
    return b"".join(struct.pack("<h", _decode_mulaw_byte(b)) for b in payload)


def pcm16_to_mulaw(pcm: bytes) -> bytes:
    if audioop is not None:
        return audioop.lin2ulaw(pcm, 2)
    samples = struct.unpack(f"<{len(pcm) // 2}h", pcm[: len(pcm) // 2 * 2])
    return bytes(_encode_mulaw_sample(s) for s in samples)


def _decode_mulaw_byte(value: int) -> int:
    value = ~value & 0xFF
    sign, exponent, mantissa = value & 0x80, (value >> 4) & 0x07, value & 0x0F
    sample = ((mantissa << 3) + _MULAW_BIAS) << exponent
    sample -= _MULAW_BIAS
    return -sample if sign else sample


def _encode_mulaw_sample(sample: int) -> int:
    # Pehle 14-bit domain mein aao (arithmetic shift), phir sign alag karo —
    # kram ulta karne par negative samples 1 LSB off ho jaate hain.
    value14 = sample >> 2
    mask = 0x7F if value14 < 0 else 0xFF
    value = min(abs(value14), _MULAW_CLIP) + (_MULAW_BIAS >> 2)
    segment = next((i for i, end in enumerate(_SEG_UEND) if value <= end), 8)
    if segment >= 8:
        return 0x7F ^ mask
    return ((segment << 4) | ((value >> (segment + 1)) & 0x0F)) ^ mask


def b64_mulaw_to_pcm16(payload_b64: str) -> bytes:
    return mulaw_to_pcm16(base64.b64decode(payload_b64))


def pcm16_to_b64_mulaw(pcm: bytes) -> str:
    return base64.b64encode(pcm16_to_mulaw(pcm)).decode()


def rms_energy(pcm: bytes) -> float:
    """0..1 normalized RMS. VAD ka input."""
    if not pcm:
        return 0.0
    if audioop is not None:
        return audioop.rms(pcm, 2) / 32768.0
    samples = struct.unpack(f"<{len(pcm) // 2}h", pcm[: len(pcm) // 2 * 2])
    return (sum(s * s for s in samples) / max(len(samples), 1)) ** 0.5 / 32768.0


def resample(pcm: bytes, from_rate: int, to_rate: int) -> bytes:
    if from_rate == to_rate:
        return pcm
    if audioop is not None:
        converted, _ = audioop.ratecv(pcm, 2, 1, from_rate, to_rate, None)
        return converted
    # nearest-neighbour fallback — STT ke liye audioop/librosa hi behtar hai
    samples = struct.unpack(f"<{len(pcm) // 2}h", pcm[: len(pcm) // 2 * 2])
    ratio = to_rate / from_rate
    out = [samples[min(int(i / ratio), len(samples) - 1)] for i in range(int(len(samples) * ratio))]
    return struct.pack(f"<{len(out)}h", *out)


def silence(duration_ms: int, sample_rate: int = 8000) -> bytes:
    return b"\x00\x00" * int(sample_rate * duration_ms / 1000)


def tone(
    duration_ms: int, *, sample_rate: int = 8000, freq: float = 220.0, amplitude: float = 0.25
) -> bytes:
    """Synthetic "aawaz" — mock TTS aur test harness ke liye.

    Isse VAD, barge-in aur latency ka poora machinery asli audio par exercise
    hota hai, bina kisi provider ke.
    """
    frames = int(sample_rate * duration_ms / 1000)
    out = bytearray()
    for i in range(frames):
        sample = int(amplitude * 32767 * math.sin(2 * math.pi * freq * i / sample_rate))
        out += struct.pack("<h", sample)
    return bytes(out)


def frames_of(pcm: bytes, frame_bytes: int):
    for i in range(0, len(pcm) - frame_bytes + 1, frame_bytes):
        yield pcm[i : i + frame_bytes]


def duration_ms(pcm: bytes, sample_rate: int = 8000) -> float:
    return len(pcm) / 2 / sample_rate * 1000
