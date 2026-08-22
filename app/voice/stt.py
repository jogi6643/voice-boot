"""Streaming STT (Part 9.4).

Batch aur streaming alag cheezein hain — voicebot ke liye hamesha streaming.
Interface ek hi hai:
    await stt.start_utterance()
    await stt.push(frame)            # audio jaate rehta hai
    partial = stt.partial            # bolte-bolte aata adhoora text
    result  = await stt.finalize()   # endpoint par final transcript + confidence

Providers:
  mock     — scripted transcript (offline demo/CI). VAD, endpointing, barge-in
             ka poora machinery asli tarah chalta hai; sirf ASR simulate hota hai.
  deepgram — asli streaming ASR, keyword boosting ke saath.

Zaroori production baat: low confidence par action nahi — dobara poochho.
Domain vocabulary boosting (product names, "IMEI", "UPI") dena hi padta hai,
warna galat sunaayi dega.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from app.config import Settings, get_settings
from app.logging_setup import get_logger

log = get_logger("stt")

# Part 9.4 — domain vocabulary / keyword boosting
DOMAIN_KEYWORDS = [
    "order", "refund", "delivery", "IMEI", "UPI", "EMI", "OTP", "invoice",
    "prepaid", "postpaid", "recharge", "warranty", "COD", "AWB",
]


@dataclass
class Transcript:
    text: str
    confidence: float
    is_final: bool = True
    language: str = "hi-IN"

    @property
    def usable(self) -> bool:
        return bool(self.text.strip())


class BaseSTT:
    def __init__(self, settings: Settings | None = None) -> None:
        self.s = settings or get_settings()
        self.partial: str = ""

    async def start_utterance(self) -> None:
        self.partial = ""

    async def push(self, frame: bytes) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    async def finalize(self) -> Transcript:  # pragma: no cover - interface
        raise NotImplementedError

    async def aclose(self) -> None:
        return None


class MockSTT(BaseSTT):
    """Scripted STT — local demo aur CI ke liye.

    Gateway `{"type":"utterance","text":...}` control frame se agla transcript
    queue karta hai. Audio frames phir bhi VAD/endpointing chalate hain, isliye
    latency budget aur barge-in asli tarah naapte hain.
    Koi script na ho to khaali transcript + low confidence — yani STT-failure
    ka raasta bhi test hota hai (Part 9.6).
    """

    def __init__(self, settings: Settings | None = None) -> None:
        super().__init__(settings)
        self._scripted: list[Transcript] = []
        self._frames = 0
        self._latency_ms = 120  # asli streaming STT ka final-transcript delay

    def script(self, text: str, confidence: float = 0.93) -> None:
        self._scripted.append(Transcript(text=text, confidence=confidence))

    async def start_utterance(self) -> None:
        await super().start_utterance()
        self._frames = 0

    async def push(self, frame: bytes) -> None:
        self._frames += 1
        # partial transcript ka simulation — bolte-bolte text badhta hai
        if self._scripted:
            words = self._scripted[0].text.split()
            shown = max(1, min(len(words), self._frames // 5))
            self.partial = " ".join(words[:shown])

    async def finalize(self) -> Transcript:
        await asyncio.sleep(self._latency_ms / 1000)
        self.partial = ""
        if self._scripted:
            return self._scripted.pop(0)
        return Transcript(text="", confidence=0.0)


class DeepgramSTT(BaseSTT):
    """Asli streaming STT. Numbers aur Hinglish par accuracy ke liye tuned."""

    def __init__(self, settings: Settings | None = None) -> None:
        super().__init__(settings)
        self._ws = None
        self._final: list[str] = []
        self._confidence = 1.0
        self._task: asyncio.Task | None = None

    async def _connect(self) -> None:
        import json
        from urllib.parse import urlencode

        import websockets

        params = {
            "encoding": "linear16",
            "sample_rate": str(self.s.sample_rate),
            "channels": "1",
            "model": "nova-2-general",
            "language": "hi",  # Hinglish ke liye multi/hi
            "interim_results": "true",  # partials chahiye — perceived latency
            "endpointing": str(self.s.endpoint_silence_ms),
            "punctuate": "true",
            "numerals": "true",  # "barah hazaar" -> 12000
        }
        url = f"wss://api.deepgram.com/v1/listen?{urlencode(params)}"
        url += "".join(f"&keywords={k}:2" for k in DOMAIN_KEYWORDS)  # boosting
        self._ws = await websockets.connect(
            url, additional_headers={"Authorization": f"Token {self.s.deepgram_api_key}"}
        )

        async def reader() -> None:
            assert self._ws is not None
            async for raw in self._ws:
                msg = json.loads(raw)
                alt = (msg.get("channel", {}).get("alternatives") or [{}])[0]
                text = alt.get("transcript", "")
                if not text:
                    continue
                if msg.get("is_final"):
                    self._final.append(text)
                    self._confidence = float(alt.get("confidence", 0.0))
                else:
                    self.partial = text

        self._task = asyncio.create_task(reader())

    async def start_utterance(self) -> None:
        await super().start_utterance()
        self._final.clear()
        self._confidence = 1.0
        if self._ws is None:
            await self._connect()

    async def push(self, frame: bytes) -> None:
        if self._ws is None:
            await self._connect()
        assert self._ws is not None
        await self._ws.send(frame)

    async def finalize(self) -> Transcript:
        import json

        if self._ws is not None:
            await self._ws.send(json.dumps({"type": "Finalize"}))
        for _ in range(30):  # final transcript ka intezaar, max ~600ms
            if self._final:
                break
            await asyncio.sleep(0.02)
        text = " ".join(self._final).strip()
        self._final.clear()
        self.partial = ""
        return Transcript(text=text, confidence=self._confidence if text else 0.0)

    async def aclose(self) -> None:
        if self._task:
            self._task.cancel()
        if self._ws is not None:
            await self._ws.close()
            self._ws = None


def build_stt(settings: Settings | None = None) -> BaseSTT:
    s = settings or get_settings()
    if s.stt_provider == "deepgram":
        return DeepgramSTT(s)
    return MockSTT(s)
