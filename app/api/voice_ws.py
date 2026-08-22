"""WS /voice/stream — voice gateway ka dev protocol (Part 9.1).

Yeh wahi pipeline hai jo telephony par chalti hai, par ek simple protocol ke
saath taaki aap ise CLI/browser se bhi chala sakein:

  Client -> Server
    binary frame            : PCM16, 8kHz, mono, 20ms (=320 bytes)
    {"type":"start", "call_id":"...", "caller":"...", "language":"hi-IN"}
    {"type":"utterance", "text":"...", "confidence":0.93}   # sirf MockSTT ke liye
    {"type":"stop"}

  Server -> Client
    binary frame            : TTS audio (PCM16 8kHz)
    {"type":"ready"|"clear"|"event"|"summary", ...}

"clear" event ka matlab: buffered audio phenk do — barge-in hua hai. Asli
telephony provider par bhi bilkul yahi karna padta hai.
"""

from __future__ import annotations

import json
import uuid

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect

from app.config import get_settings
from app.deps import Principal, correlation_id, verify_token
from app.logging_setup import call_id_var, get_logger
from app.runtime import runtime
from app.voice.audio import duration_ms
from app.voice.session import CallSession
from app.voice.stt import build_stt
from app.voice.tts import build_tts

router = APIRouter(tags=["voice"])
log = get_logger("api.voice")


@router.websocket("/voice/stream")
async def voice_stream(ws: WebSocket) -> None:
    await ws.accept()
    settings = get_settings()
    call_id = f"call_{uuid.uuid4().hex[:8]}"
    call_id_var.set(call_id)

    async def send_audio(pcm: bytes) -> None:
        await ws.send_bytes(pcm)

    async def clear_audio() -> None:
        # Barge-in: queued audio drop karo (Part 9.3, kadam 3)
        await ws.send_text(json.dumps({"type": "clear"}))

    async def end_call(reason: str) -> None:
        await ws.send_text(json.dumps({"type": "event", "name": "hangup", "reason": reason}))

    async def on_event(event: dict) -> None:
        # Client ko batata hai ki bot bol raha hai ya chup ho gaya — isse
        # turn-taking ka pata chalta hai (Twilio ke "mark" ka samaan).
        await ws.send_text(json.dumps(event, ensure_ascii=False))

    session = CallSession(
        call_id=call_id,
        agent=runtime.agent,
        stt=runtime.new_stt(),
        tts=runtime.new_tts(),
        send_audio=send_audio,
        clear_audio=clear_audio,
        end_call=end_call,
        on_event=on_event,
        settings=settings,
    )

    await ws.send_text(json.dumps({"type": "ready", "call_id": call_id}))
    await session.start()

    try:
        while True:
            message = await ws.receive()
            if message["type"] == "websocket.disconnect":
                break
            if (data := message.get("bytes")) is not None:
                # Frame size galat ho to bhi chalna chahiye — provider kuch bhi bhej sakta hai
                frame_bytes = settings.frame_bytes
                for i in range(0, len(data), frame_bytes):
                    await session.on_frame(data[i : i + frame_bytes])
            elif (text := message.get("text")) is not None:
                payload = json.loads(text)
                kind = payload.get("type")
                if kind == "stop":
                    break
                if kind == "start":
                    session.caller = payload.get("caller", session.caller)
                    session.language = payload.get("language", session.language)
                    session.tenant_id = payload.get("tenant_id", session.tenant_id)
                else:
                    await session.on_control(payload)
    except WebSocketDisconnect:
        log.info("ws_disconnected", fields={"call_id": call_id})
    except Exception as exc:  # noqa: BLE001
        log.error("ws_error", fields={"call_id": call_id, "error": str(exc)})
    finally:
        # Call kat gayi to bhi state Redis mein hai — dobara jude to wahin se
        summary = session.summary()
        await session.close("ws_closed")
        try:
            await ws.send_text(json.dumps({"type": "summary", **summary}, ensure_ascii=False))
            await ws.close()
        except Exception:  # noqa: BLE001
            pass
        log.info("call_summary", fields=summary)


# ---------------------------------------------------------------- batch APIs
@router.post("/voice/transcribe", tags=["voice"])
async def transcribe(
    audio_b64: str,
    principal: Principal = Depends(verify_token),
    request_id: str = Depends(correlation_id),
) -> dict:
    """Batch STT — recordings ke liye. Voicebot streaming istemaal karta hai."""
    import base64

    pcm = base64.b64decode(audio_b64)
    stt = build_stt()
    await stt.start_utterance()
    settings = get_settings()
    for i in range(0, len(pcm), settings.frame_bytes):
        await stt.push(pcm[i : i + settings.frame_bytes])
    result = await stt.finalize()
    await stt.aclose()
    return {
        "text": result.text,
        "confidence": result.confidence,
        "audio_ms": round(duration_ms(pcm, settings.sample_rate), 1),
        "request_id": request_id,
    }


@router.post("/voice/synthesize", tags=["voice"])
async def synthesize(
    text: str,
    principal: Principal = Depends(verify_token),
    request_id: str = Depends(correlation_id),
) -> dict:
    """TTS — audio base64 mein. Streaming TTS voice path mein hoti hai."""
    import base64

    from app.voice.normalize import normalize_for_speech, to_ssml

    tts = build_tts()
    chunks = [chunk async for chunk in tts.stream(text)]
    audio = b"".join(chunks)
    return {
        "spoken_text": normalize_for_speech(text),
        "ssml": to_ssml(text),
        "audio_b64": base64.b64encode(audio).decode(),
        "audio_ms": round(duration_ms(audio, get_settings().sample_rate), 1),
        "chunks": len(chunks),
        "request_id": request_id,
    }
