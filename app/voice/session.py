"""CallSession — voicebot ka asli orchestrator (Part 9).

Yeh class woh sab jodti hai jo doc mein alag-alag samjhaya gaya hai:

  audio frames -> VAD -> streaming STT -> (endpoint) -> LangGraph agent
  -> pehla vaakya bante hi streaming TTS -> caller ko audio
  aur poore samay barge-in chaalu.

Barge-in ka poora kram (Part 9.3), jaise yahan laagu hai:
  1. VAD ne user ki aawaz pakdi (echo guard ke saath)
  2. TTS playback turant band
  3. Queued audio telephony se hataya (clear_audio)
  4. Chal rahi LLM generation cancel (paisa aur baasi jawab dono bachte hain)
  5. STT naya turn shuru karta hai
  6. State mein likha jaata hai ki pichhla jawab adhoora gaya
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from app.agent.graph import VoiceAgent
from app.agent.prompts import FALLBACKS
from app.config import Settings, get_settings
from app.logging_setup import call_id_var, get_logger, new_request_id, request_id_var
from app.observability import (
    active_calls,
    barge_ins,
    call_duration,
    calls_contained,
    calls_total,
    escalations,
    LatencyBudget,
)
from app.voice.normalize import cap_sentences
from app.voice.stt import BaseSTT, MockSTT, Transcript
from app.voice.tts import BaseTTS
from app.voice.vad import BargeInDetector, EnergyVAD, VadEvent

log = get_logger("call")

SendAudio = Callable[[bytes], Awaitable[None]]
ClearAudio = Callable[[], Awaitable[None]]
EndCall = Callable[[str], Awaitable[None]]
OnEvent = Callable[[dict], Awaitable[None]]


@dataclass
class TurnRecord:
    turn: int
    user: str
    bot: str
    intent: str
    perceived_ms: float
    total_ms: float
    barge_in: bool
    escalated: bool
    trace: dict = field(default_factory=dict)


@dataclass
class CallSession:
    call_id: str
    agent: VoiceAgent
    stt: BaseSTT
    tts: BaseTTS
    send_audio: SendAudio
    clear_audio: ClearAudio
    end_call: EndCall | None = None
    # Transport ko batata hai ki bot kab bolna shuru/khatam kiya. Twilio par
    # yahi kaam "mark" event karta hai — client ko playback ka pata isse chalta hai.
    on_event: OnEvent | None = None
    caller: str = ""
    language: str = "hi-IN"
    tenant_id: str = "default"
    settings: Settings = field(default_factory=get_settings)

    # runtime
    vad: EnergyVAD = field(init=False)
    barge: BargeInDetector = field(init=False)
    bot_speaking: bool = False
    turn: int = 0
    started_at: float = field(default_factory=time.time)
    transcript: list[TurnRecord] = field(default_factory=list)
    stt_failures: int = 0
    silence_prompts: int = 0
    escalated: bool = False
    closed: bool = False

    _turn_task: asyncio.Task | None = None
    _speak_task: asyncio.Task | None = None
    _agent_task: asyncio.Task | None = None
    _spoke_this_turn: bool = False
    _last_partial_answer: str = ""

    def __post_init__(self) -> None:
        self.vad = EnergyVAD(settings=self.settings)
        self.barge = BargeInDetector(settings=self.settings)
        call_id_var.set(self.call_id)
        calls_total.inc()
        active_calls.inc()

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    async def start(self) -> None:
        """Greeting — pod start par cache ho chuki hai, isliye turant bajti hai.

        Prewarm yahan NAHI hota: pehli call ka greeting uske intezaar mein
        seconds ruk jaata tha. Cache runtime.start() mein bharti hai.
        """
        log.info(
            "call_started",
            fields={"call_id": self.call_id, "caller": self.caller, "language": self.language},
        )
        await self._speak(FALLBACKS["greeting"], budget=None)
        await self._emit({"type": "turn", "state": "complete", "turn": 0})

    async def close(self, reason: str = "completed") -> None:
        if self.closed:
            return
        self.closed = True
        for task in (self._speak_task, self._agent_task, self._turn_task):
            if task and not task.done():
                task.cancel()
        await self.stt.aclose()
        active_calls.dec()
        seconds = time.time() - self.started_at
        call_duration.observe(seconds)
        if not self.escalated and self.turn > 0:
            calls_contained.inc()  # containment rate — sabse keemti metric
        log.info(
            "call_ended",
            fields={
                "call_id": self.call_id,
                "reason": reason,
                "turns": self.turn,
                "seconds": round(seconds, 1),
                "escalated": self.escalated,
                "stt_failures": self.stt_failures,
                "barge_ins": sum(1 for t in self.transcript if t.barge_in),
            },
        )

    # ------------------------------------------------------------------
    # inbound audio
    # ------------------------------------------------------------------
    async def on_frame(self, frame: bytes) -> None:
        if self.closed:
            return
        if time.time() - self.started_at > self.settings.max_call_seconds:
            await self._speak(FALLBACKS["goodbye"], budget=None)
            await self._hangup("max_duration")
            return

        # 1) Bot bol raha hai to pehle barge-in dekho (VAD se pehle)
        if self.bot_speaking:
            self.barge.decay()
            if self.barge.check(frame, bot_speaking=True):
                await self._handle_barge_in()
            else:
                return  # bot bol raha hai — yeh frame turn-taking ke liye nahi

        event = self.vad.process(frame)

        if event is VadEvent.SPEECH_START:
            await self.stt.start_utterance()
            await self.stt.push(frame)
        elif event is VadEvent.SPEECH_CONTINUE:
            await self.stt.push(frame)
        elif event is VadEvent.SPEECH_END:
            if self._turn_task and not self._turn_task.done():
                return  # pichhla turn abhi chal raha hai
            self._turn_task = asyncio.create_task(self._handle_turn())
        elif event is VadEvent.LONG_SILENCE:
            # Turn chal raha ho ya bot bol raha ho to "kya aap line par hain?"
            # poochhna galat hai — user chup hai kyunki hum bol rahe hain.
            turn_in_flight = self._turn_task is not None and not self._turn_task.done()
            if not turn_in_flight and not self.bot_speaking:
                await self._handle_silence()

    async def on_control(self, message: dict) -> None:
        """Local harness: scripted transcript inject karna (MockSTT ke liye).

        Asli telephony mein aisa koi frame nahi hota — yeh sirf offline demo
        aur CI ke liye hai, taaki bina ASR provider ke poora flow chale.
        """
        if message.get("type") == "utterance" and isinstance(self.stt, MockSTT):
            self.stt.script(message.get("text", ""), float(message.get("confidence", 0.93)))

    # ------------------------------------------------------------------
    # ek turn
    # ------------------------------------------------------------------
    async def _handle_turn(self) -> None:
        self.turn += 1
        request_id = new_request_id()
        request_id_var.set(request_id)
        budget = LatencyBudget(request_id=request_id, call_id=self.call_id, turn=self.turn)
        # Endpoint tab detect hota hai jab silence puri ho chuki — user usse
        # endpoint_silence_ms pehle chup hua tha
        budget.mark_user_stopped(offset_ms=self.settings.endpoint_silence_ms)
        budget.record("endpoint", self.settings.endpoint_silence_ms)
        self._spoke_this_turn = False
        barge_in_happened = False

        async with budget.aspan("stt"):
            transcript: Transcript = await self.stt.finalize()

        # Part 9.6 — khaali ya low-confidence transcript
        if not transcript.usable or transcript.confidence < self.settings.low_confidence_threshold:
            self.stt_failures += 1
            if self.stt_failures > self.settings.max_stt_retries:
                await self._escalate("stt_failed_twice", budget)
                return
            await self._speak(FALLBACKS["stt_unclear"], budget=budget)
            budget.emit()
            return
        self.stt_failures = 0

        base = self.agent.seed_state(
            call_id=self.call_id,
            request_id=request_id,
            channel="voice",
            language=self.language,
            customer_id=self.caller,
            tenant_id=self.tenant_id,
        )
        if self._last_partial_answer:
            # Agent ko pata hona chahiye ki pichhla jawab adhoora gaya (Part 9.3)
            base["facts"] = {"last_answer_interrupted": self._last_partial_answer[:120]}
            self._last_partial_answer = ""

        queue: asyncio.Queue = asyncio.Queue()
        self._agent_task = asyncio.create_task(
            self.agent.arun(
                thread_id=self.call_id,
                user_text=transcript.text,
                base=base,
                queue=queue,
                budget=budget,
                stt_confidence=transcript.confidence,
            )
        )
        self._speak_task = asyncio.create_task(self._speak_from_queue(queue, budget))

        # Part 9.2 — tool/LLM 900ms se zyada le raha hai to filler bajao.
        # Asli latency nahi ghatti, par perceived latency naatakiya roop se ghatti hai.
        try:
            await asyncio.wait_for(
                asyncio.shield(self._agent_task), timeout=self.settings.filler_after_ms / 1000
            )
        except asyncio.TimeoutError:
            if not self._spoke_this_turn and not self.bot_speaking:
                await self._speak(FALLBACKS["filler"], budget=budget, cached_only=True)
        except asyncio.CancelledError:
            barge_in_happened = True

        result = None
        try:
            result = await self._agent_task
        except asyncio.CancelledError:
            barge_in_happened = True
        except Exception as exc:  # noqa: BLE001
            log.error("agent_failed", fields={"error": str(exc)})

        await queue.put(None)  # sentinel — speaker loop khatam karo
        try:
            await self._speak_task
        except asyncio.CancelledError:
            barge_in_happened = True

        answer = result.answer if result else FALLBACKS["llm_error"]
        if not self._spoke_this_turn and answer and not barge_in_happened:
            # Fallback/escalation wale jawab stream nahi hote — yahan bolte hain
            await self._speak(answer, budget=budget)

        if result and result.interrupted:
            # Graph refund_tool se pehle ruk gaya — human approval ka intezaar
            log.info("awaiting_human_approval", fields={"call_id": self.call_id})
            await self._escalate("refund_needs_approval", budget, speak=False)

        if result and result.needs_human and not self.escalated:
            await self._escalate(
                result.state.get("escalation_reason") or "agent_decision", budget, speak=False
            )

        await self._emit(
            {
                "type": "turn",
                "state": "complete",
                "turn": self.turn,
                "intent": (result.state.get("intent") if result else "unknown"),
                "needs_human": bool(result.needs_human) if result else False,
                "perceived_ms": round(budget.perceived_ms, 1),
            }
        )
        self.transcript.append(
            TurnRecord(
                turn=self.turn,
                user=transcript.text,
                bot=answer,
                intent=(result.state.get("intent") if result else "unknown") or "unknown",
                perceived_ms=budget.perceived_ms,
                total_ms=budget.total_ms,
                barge_in=barge_in_happened,
                escalated=self.escalated,
                trace=budget.as_trace(),
            )
        )
        budget.emit()

    # ------------------------------------------------------------------
    # bolna
    # ------------------------------------------------------------------
    async def _speak_from_queue(self, queue: asyncio.Queue, budget: LatencyBudget) -> None:
        """Jaise-jaise vaakya bante hain, waise-waise bolte hain."""
        while True:
            sentence = await queue.get()
            if sentence is None:
                return
            await self._speak(sentence, budget=budget)

    async def _speak(
        self, text: str, *, budget: LatencyBudget | None, cached_only: bool = False
    ) -> None:
        if self.closed or not text.strip():
            return
        text = cap_sentences(text, self.settings.max_reply_sentences * 2)
        cached = self.tts.cached(text)
        if cached_only and cached is None:
            return

        self.bot_speaking = True
        first_chunk = True
        await self._emit({"type": "speaking", "state": "start", "text": text})
        try:
            span = budget.aspan("tts", chars=len(text)) if budget else None
            if span:
                await span.__aenter__()
            try:
                async for chunk in self.tts.stream(text):
                    if self.closed:
                        break
                    self.barge.note_outgoing(chunk)
                    await self.send_audio(chunk)
                    if first_chunk:
                        first_chunk = False
                        if budget:
                            budget.mark_first_audio()  # perceived latency yahin naapi jaati hai
                        if span:
                            await span.__aexit__(None, None, None)
                            span = None
                    self._spoke_this_turn = True
            finally:
                if span:
                    await span.__aexit__(None, None, None)
        except asyncio.CancelledError:
            self._last_partial_answer = text
            await self._emit({"type": "speaking", "state": "interrupted"})
            raise
        finally:
            self.bot_speaking = False
            if not self._last_partial_answer:
                await self._emit({"type": "speaking", "state": "end"})

    async def _emit(self, event: dict) -> None:
        if self.on_event is None:
            return
        try:
            await self.on_event(event)
        except Exception as exc:  # noqa: BLE001 — event bhejna call na todein
            log.warning("event_emit_failed", fields={"error": str(exc)})

    async def _handle_barge_in(self) -> None:
        """User ne kaata — sab kuch turant roko (Part 9.3)."""
        barge_ins.inc()
        log.info("barge_in", fields={"call_id": self.call_id, "turn": self.turn})

        if self._speak_task and not self._speak_task.done():
            self._speak_task.cancel()  # 2. TTS playback band
        await self.clear_audio()  # 3. queued audio telephony se hatao
        if self._agent_task and not self._agent_task.done():
            self._agent_task.cancel()  # 4. LLM generation cancel

        self.bot_speaking = False
        self.barge.reset()
        self.vad.reset()
        await self.stt.start_utterance()  # 5. naya turn

    # ------------------------------------------------------------------
    # silence / escalation
    # ------------------------------------------------------------------
    async def _handle_silence(self) -> None:
        self.silence_prompts += 1
        if self.silence_prompts == 1:
            await self._speak(FALLBACKS["silence"], budget=None)
            return
        await self._speak(FALLBACKS["goodbye"], budget=None)
        await self._hangup("silence")

    async def _escalate(self, reason: str, budget: LatencyBudget | None, *, speak: bool = True) -> None:
        if self.escalated:
            return
        self.escalated = True
        escalations.labels(reason=reason).inc()
        log.info(
            "escalation",
            fields={
                "call_id": self.call_id,
                "reason": reason,
                "turns": self.turn,
                # Poora transcript insaan ko jaata hai — grahak ko dohrana na pade
                "transcript": [{"user": t.user, "bot": t.bot} for t in self.transcript],
            },
        )
        if speak:
            await self._speak(FALLBACKS.get(reason, FALLBACKS["handoff"]), budget=budget)

    async def _hangup(self, reason: str) -> None:
        if self.end_call:
            await self.end_call(reason)
        await self.close(reason)

    # ------------------------------------------------------------------
    def summary(self) -> dict:
        return {
            "call_id": self.call_id,
            "turns": self.turn,
            "duration_s": round(time.time() - self.started_at, 1),
            "escalated": self.escalated,
            "escalation_reason": next(
                (t.intent for t in self.transcript if t.escalated), None
            ),
            "avg_perceived_ms": round(
                sum(t.perceived_ms for t in self.transcript) / max(len(self.transcript), 1), 1
            ),
            "barge_ins": sum(1 for t in self.transcript if t.barge_in),
            "transcript": [
                {"turn": t.turn, "user": t.user, "bot": t.bot, "intent": t.intent}
                for t in self.transcript
            ],
        }
