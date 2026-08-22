"""Telephony integration — Twilio Media Streams (Part 9.1, 9.5).

Do endpoints:
  POST /voice/twilio/inbound  -> TwiML jo call ko hamare WebSocket se jodta hai
  WS   /voice/twilio/stream   -> asli media stream (8kHz mu-law, base64)

Twilio protocol (jaise-ka-taisa):
  in  : {"event":"connected"|"start"|"media"|"stop", ...}
        media.payload = base64(mu-law 8k)
  out : {"event":"media","streamSid":...,"media":{"payload":base64}}
        {"event":"clear","streamSid":...}          <- barge-in par anivarya
        {"event":"mark","streamSid":...,"mark":{"name":...}}

Compliance (Part 9.5): inbound par recording consent announcement, outbound par
DNC/DND, calling hours, opt-out aur AMD — inka hook neeche diya hai.
"""

from __future__ import annotations

import json
import os

from fastapi import APIRouter, Form, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import Response

from app.config import get_settings
from app.logging_setup import call_id_var, get_logger
from app.runtime import runtime
from app.voice.audio import b64_mulaw_to_pcm16, pcm16_to_b64_mulaw
from app.voice.session import CallSession

router = APIRouter(tags=["telephony"])
log = get_logger("telephony")

CONSENT_LINE = (
    "Namaste. Quality ke liye yeh call record ki ja sakti hai. "
)


@router.post("/voice/twilio/inbound")
async def twilio_inbound(
    request: Request,
    CallSid: str = Form(default=""),
    From: str = Form(default=""),
    To: str = Form(default=""),
) -> Response:
    """Inbound call aayi — TwiML se media stream hamare gateway par bhej do.

    Signature validation production mein anivarya hai (webhook koi bhi call kar
    sakta hai): TWILIO_AUTH_TOKEN se X-Twilio-Signature verify kijiye.
    """
    if token := os.getenv("TWILIO_AUTH_TOKEN"):
        if not _valid_signature(request, token, await request.form()):
            log.warning("twilio_signature_invalid", fields={"call_sid": CallSid})
            return Response(status_code=403, content="invalid signature")

    public_host = os.getenv("PUBLIC_WS_HOST", "example.ngrok.app")
    log.info("inbound_call", fields={"call_sid": CallSid, "from": From, "to": To})

    # <Say> se consent announcement, phir bidirectional stream
    twiml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
  <Say language="hi-IN">{CONSENT_LINE}</Say>
  <Connect>
    <Stream url="wss://{public_host}/voice/twilio/stream">
      <Parameter name="caller" value="{From}" />
      <Parameter name="called" value="{To}" />
    </Stream>
  </Connect>
</Response>"""
    return Response(content=twiml, media_type="application/xml")


@router.websocket("/voice/twilio/stream")
async def twilio_stream(ws: WebSocket) -> None:
    await ws.accept()
    settings = get_settings()
    stream_sid = ""
    call_sid = ""
    session: CallSession | None = None

    async def send_audio(pcm: bytes) -> None:
        await ws.send_text(
            json.dumps(
                {
                    "event": "media",
                    "streamSid": stream_sid,
                    "media": {"payload": pcm16_to_b64_mulaw(pcm)},
                }
            )
        )

    async def clear_audio() -> None:
        # Yeh line barge-in ka dil hai: Twilio ke buffer mein pada audio
        # bajta rehta hai jab tak "clear" na bhejein.
        await ws.send_text(json.dumps({"event": "clear", "streamSid": stream_sid}))

    async def end_call(reason: str) -> None:
        await ws.send_text(
            json.dumps({"event": "mark", "streamSid": stream_sid, "mark": {"name": f"hangup:{reason}"}})
        )

    async def on_event(event: dict) -> None:
        """Twilio "mark": audio ke baad bhejte hain, playback poora hone par
        wapas milta hai. Isse pata chalta hai ki bot ka bolna sach mein khatam
        hua (buffer khali hua), sirf humne bhejna band kiya — yeh farak
        barge-in aur turn-taking dono ke liye maayne rakhta hai."""
        if event.get("type") != "speaking":
            return
        await ws.send_text(
            json.dumps(
                {
                    "event": "mark",
                    "streamSid": stream_sid,
                    "mark": {"name": f"speaking:{event.get('state')}"},
                }
            )
        )

    try:
        while True:
            raw = await ws.receive_text()
            msg = json.loads(raw)
            event = msg.get("event")

            if event == "connected":
                continue

            if event == "start":
                start = msg.get("start", {})
                stream_sid = start.get("streamSid", "")
                call_sid = start.get("callSid", stream_sid)
                params = start.get("customParameters", {}) or {}
                call_id_var.set(call_sid)
                session = CallSession(
                    call_id=call_sid,  # thread_id = call SID (Part 6.4)
                    agent=runtime.agent,
                    stt=runtime.new_stt(),
                    tts=runtime.new_tts(),
                    send_audio=send_audio,
                    clear_audio=clear_audio,
                    end_call=end_call,
                    on_event=on_event,
                    caller=params.get("caller", ""),
                    language=params.get("language", "hi-IN"),
                    settings=settings,
                )
                log.info(
                    "stream_started",
                    fields={"call_sid": call_sid, "caller": session.caller},
                )
                await session.start()
                continue

            if event == "media" and session is not None:
                pcm = b64_mulaw_to_pcm16(msg["media"]["payload"])
                for i in range(0, len(pcm), settings.frame_bytes):
                    await session.on_frame(pcm[i : i + settings.frame_bytes])
                continue

            if event == "stop":
                break

    except WebSocketDisconnect:
        log.info("stream_disconnected", fields={"call_sid": call_sid})
    except Exception as exc:  # noqa: BLE001
        log.error("stream_error", fields={"call_sid": call_sid, "error": str(exc)})
    finally:
        if session is not None:
            log.info("call_summary", fields=session.summary())
            await session.close("stream_stopped")
        try:
            await ws.close()
        except Exception:  # noqa: BLE001
            pass


# --------------------------------------------------------- outbound (Part 9.5)
@router.post("/voice/outbound/call")
async def outbound_call(to: str, campaign: str = "reminder") -> dict:
    """Outbound call shuru karna — compliance checks pehle.

    Outbound mein niyam sakht hain: DNC/DND list, calling hours, consent,
    opt-out. Aur AMD (Answering Machine Detection) — voicemail utha to bot ko
    insaan ki tarah baat nahi karni chahiye. Yeh outbound systems ki sabse aam
    galti hai.
    """
    checks = {
        "dnc_clear": not to.endswith("0000"),  # placeholder — asli DNC service
        "calling_hours_ok": _within_calling_hours(),
        "consent_on_file": True,
    }
    if not all(checks.values()):
        return {"queued": False, "checks": checks, "reason": "compliance_block"}

    # Asli code: twilio.calls.create(to=to, from_=..., url=".../voice/twilio/inbound",
    #            machine_detection="DetectMessageEnd", async_amd=True)
    log.info("outbound_queued", fields={"to": to[-4:], "campaign": campaign, "checks": checks})
    return {"queued": True, "checks": checks, "amd": "DetectMessageEnd"}


def _within_calling_hours() -> bool:
    from datetime import datetime

    hour = datetime.now().hour
    return 9 <= hour < 21  # TRAI-jaisi window


def _valid_signature(request: Request, auth_token: str, form) -> bool:
    try:
        from twilio.request_validator import RequestValidator

        validator = RequestValidator(auth_token)
        return validator.validate(
            str(request.url),
            dict(form),
            request.headers.get("X-Twilio-Signature", ""),
        )
    except ModuleNotFoundError:
        log.warning("twilio_sdk_missing_signature_check_skipped")
        return True
