#!/usr/bin/env python
"""Ek poori call simulate karo — WebSocket par, asli audio ke saath.

Yeh interview demo ka sabse kaam ka script hai. Har turn par yeh dikhata hai:
  * kis stage mein kitna time gaya (STT / agent / RAG / tool / LLM / TTS)
  * perceived latency (user chup hone se pehli aawaz tak) — sabse zaroori number
  * barge-in sach mein kaam kar raha hai ya nahi

Chalayein (do terminal):
  uvicorn mock_backend.main:app --port 9100
  uvicorn app.main:app --port 8000
  python scripts/simulate_call.py
  python scripts/simulate_call.py --barge-in
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import websockets

from app.config import get_settings
from app.voice.audio import silence, tone

SCRIPT = [
    "mera order 12345 kahan hai",
    "refund policy kya hai",
    "delivery late hui to kya milega",
    "mujhe agent se baat karni hai",
]


async def send_frames(ws, pcm: bytes, frame_bytes: int, *, realtime: float = 0.25) -> None:
    """Audio frames bhejo — 20ms ke tukdon mein, jaise telephony bhejti hai."""
    for i in range(0, len(pcm) - frame_bytes + 1, frame_bytes):
        await ws.send(pcm[i : i + frame_bytes])
        await asyncio.sleep(0.02 * realtime)  # demo ke liye tez


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="ws://localhost:8000/voice/stream")
    parser.add_argument("--barge-in", action="store_true", help="bot ke bolte waqt beech mein bolo")
    parser.add_argument("--caller", default="+919876543210")
    args = parser.parse_args()

    s = get_settings()
    frame_bytes = s.frame_bytes
    speech = tone(700, sample_rate=s.sample_rate, freq=260, amplitude=0.3)  # "boli"
    quiet = silence(700, sample_rate=s.sample_rate)  # endpoint trigger karne ke liye

    async with websockets.connect(args.url, max_size=None) as ws:
        audio_bytes = 0
        turn_index = 0
        turn_started = 0.0
        turn_done = asyncio.Event()
        bot_started = asyncio.Event()

        async def reader() -> None:
            nonlocal audio_bytes
            first_audio_at: float | None = None
            async for message in ws:
                if isinstance(message, bytes):
                    audio_bytes += len(message)
                    if first_audio_at is None and turn_started:
                        first_audio_at = time.perf_counter()
                        print(
                            f"    <- pehla audio chunk: {(first_audio_at - turn_started) * 1000:.0f}ms "
                            f"(client-side perceived: user chup hone se aawaz tak)"
                        )
                    continue
                event = json.loads(message)
                kind = event.get("type")
                if kind == "speaking":
                    state = event.get("state")
                    if state == "start":
                        bot_started.set()
                    elif state == "interrupted":
                        print("    <- bot ka vaakya adhoora gaya (interrupted)")
                    continue
                if kind == "turn" and event.get("state") == "complete":
                    if event.get("turn"):
                        print(
                            f"    <- turn poora: intent={event.get('intent')} "
                            f"perceived={event.get('perceived_ms')}ms"
                            + ("  [ESCALATED]" if event.get("needs_human") else "")
                        )
                    turn_done.set()
                    continue
                if kind == "ready":
                    print(f"[ready] call_id={event['call_id']}")
                elif kind == "clear":
                    print("    <- CLEAR (barge-in: buffered audio phenka gaya)")
                elif kind == "summary":
                    print("\n=== CALL SUMMARY ===")
                    print(json.dumps(event, indent=2, ensure_ascii=False))
                else:
                    print(f"    <- {event}")
                first_audio_at = None if kind in ("clear",) else first_audio_at

        async def wait_for_turn(timeout_s: float = 15.0) -> None:
            """Server ke `turn complete` event ka intezaar.

            "Audio aana band ho gaya" se andaza lagana galat hai — server audio
            burst mein bhejta hai aur telephony use buffer karti hai. Isliye
            server hi batata hai ki turn khatam hua. Warna har agla utterance
            galti se barge-in ban jaata hai (aur yeh galti asli integrations
            mein bhi bahut hoti hai).
            """
            turn_done.clear()
            try:
                await asyncio.wait_for(turn_done.wait(), timeout=timeout_s)
            except asyncio.TimeoutError:
                print("    (turn complete event nahi aaya, aage badh rahe hain)")
            await asyncio.sleep(0.1)

        reader_task = asyncio.create_task(reader())
        await ws.send(json.dumps({"type": "start", "caller": args.caller, "language": "hi-IN"}))
        await asyncio.wait_for(turn_done.wait(), timeout=10)  # greeting sunte hain
        await asyncio.sleep(0.1)

        for text in SCRIPT:
            turn_index += 1
            turn_done.clear()
            bot_started.clear()
            print(f"\n[turn {turn_index}] user: {text}")
            # MockSTT ko batao ki is utterance ka transcript kya hai
            await ws.send(json.dumps({"type": "utterance", "text": text, "confidence": 0.93}))
            await send_frames(ws, speech, frame_bytes)
            turn_started = time.perf_counter()
            await send_frames(ws, quiet, frame_bytes)  # chuppi = endpoint

            if args.barge_in and turn_index == 2:
                # Bot ka bolna shuru hone ka intezaar — tabhi "beech mein bolna"
                # asli barge-in banta hai, warna sirf agla utterance hai
                try:
                    await asyncio.wait_for(bot_started.wait(), timeout=8)
                except asyncio.TimeoutError:
                    pass
                await asyncio.sleep(0.15)
                print("    -> BARGE-IN: user bot ke upar bol raha hai")
                await ws.send(json.dumps({"type": "utterance", "text": "ruko, pehle order batao", "confidence": 0.9}))
                await send_frames(ws, tone(500, freq=300, amplitude=0.5), frame_bytes)
                await send_frames(ws, quiet, frame_bytes)

            await wait_for_turn()

        await ws.send(json.dumps({"type": "stop"}))
        await asyncio.sleep(0.6)
        reader_task.cancel()
        print(f"\nKul audio mila: {audio_bytes / 2 / s.sample_rate:.1f}s")
        print("Server logs mein har turn ka poora trace hai (turn_trace).")


if __name__ == "__main__":
    asyncio.run(main())
