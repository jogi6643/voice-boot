"""API aur voice WebSocket ka end-to-end test (Part 10.1, Part 9.1).

Yeh sabse keemti test hai: poori pipeline — WS -> VAD -> STT -> agent -> TTS —
ek jagah chalti hai, bina kisi bahari service ke.
"""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.voice.audio import silence, tone

HEADERS = {"X-API-Key": "dev-key"}


@pytest.fixture
def client(monkeypatch):
    from app.tools import business
    from mock_backend.main import app as backend_app

    backend = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=backend_app), base_url="http://backend"
    )
    monkeypatch.setattr(business, "http", lambda: backend)

    from app.main import app

    with TestClient(app) as c:
        yield c


def test_health_and_ready(client):
    assert client.get("/health").json()["status"] == "ok"
    ready = client.get("/ready")
    assert ready.status_code == 200
    body = ready.json()
    assert body["ready"] is True
    assert body["checks"]["vector_store"] and body["checks"]["agent"]


def test_metrics_exposes_voice_and_business_metrics(client):
    body = client.get("/metrics").text
    for metric in (
        "vb_stage_latency_seconds",
        "vb_time_to_first_audio_seconds",
        "vb_escalations_total",
        "vb_rag_no_context_total",
    ):
        assert metric in body


def test_auth_is_required(client):
    resp = client.post("/chat", json={"session_id": "s1", "message": "hello"})
    assert resp.status_code == 401
    assert resp.json()["detail"]["code"] == "UNAUTHORIZED"


def test_validation_rejects_bad_payload(client):
    resp = client.post("/chat", json={"session_id": "", "message": ""}, headers=HEADERS)
    assert resp.status_code == 422  # endpoint ke andar pahunchta hi nahi


def test_chat_returns_grounded_answer_with_trace(client):
    resp = client.post(
        "/chat",
        json={"session_id": "s2", "message": "mera order 12345 kahan hai", "channel": "text"},
        headers=HEADERS,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["intent"] == "order_status"
    assert body["request_id"] and resp.headers["X-Request-ID"]
    stages = {span["stage"] for span in body["trace"]["spans"]}
    assert "agent" in stages  # correlation ID se juda trace


def test_rag_query_shows_scores_for_debugging(client):
    resp = client.post(
        "/rag/query",
        json={"query": "warranty mein paani ka damage cover hai", "top_k": 3},
        headers=HEADERS,
    )
    body = resp.json()
    assert body["strategy"] == "hybrid+rerank"
    assert body["hits"] and "warranty" in body["hits"][0]["source"]
    assert {"score", "vector", "lexical"} <= set(body["hits"][0])


def test_ingest_is_async_and_queryable(client):
    resp = client.post(
        "/rag/ingest",
        json={
            "source": "diwali-offer.md",
            "text": "# Diwali Offer\n\nDiwali par 500 rupaye ka cashback milta hai order par.",
        },
        headers=HEADERS,
    )
    assert resp.status_code == 202
    job_id = resp.json()["job_id"]
    assert client.get(f"/rag/jobs/{job_id}", headers=HEADERS).json()["status"] in ("done", "running", "queued")

    found = client.post(
        "/rag/query", json={"query": "diwali cashback kitna hai"}, headers=HEADERS
    ).json()
    assert any("diwali" in h["source"] for h in found["hits"])


def test_chat_stream_emits_sentences_then_done(client):
    with client.stream(
        "POST",
        "/chat/stream",
        json={"session_id": "s3", "message": "refund policy kya hai", "channel": "text"},
        headers=HEADERS,
    ) as resp:
        events = [
            json.loads(line[6:])
            for line in resp.iter_lines()
            if line.startswith("data: ")
        ]
    assert events and events[-1].get("done") is True
    assert any("sentence" in e for e in events), "streaming mein vaakya aane chahiye"


def test_session_state_and_delete(client):
    client.post(
        "/chat",
        json={"session_id": "s4", "message": "mera order 12345 kahan hai", "channel": "text"},
        headers=HEADERS,
    )
    state = client.get("/sessions/s4", headers=HEADERS).json()
    assert state["graph_state"]["order_id"] == "12345"
    assert client.delete("/sessions/s4", headers=HEADERS).json()["deleted"] == "s4"


def test_refund_needs_approval_then_resumes(client):
    payload = {"session_id": "s5", "message": "order 12345 ka refund kar do", "channel": "text"}
    first = client.post("/chat", json=payload, headers=HEADERS).json()
    assert first["awaiting_approval"] is True
    assert first["escalation_reason"] == "refund_needs_approval"
    # Interrupt par user ko khaali jawab nahi jaana chahiye
    assert "refund" in first["answer"].lower()

    approved = client.post(
        "/agent/approve",
        json={"session_id": "s5", "approved": True, "approver": "supervisor_l1"},
        headers=HEADERS,
    ).json()
    # Refund ka jawab refund ki tarah bole, "order status" ki tarah nahi
    assert "refund" in approved["answer"].lower()


def test_approval_denied_does_not_run_tool(client):
    payload = {"session_id": "s6", "message": "order 67890 ka refund kar do", "channel": "text"}
    assert client.post("/chat", json=payload, headers=HEADERS).json()["awaiting_approval"]
    denied = client.post(
        "/agent/approve",
        json={"session_id": "s6", "approved": False, "approver": "supervisor_l1"},
        headers=HEADERS,
    ).json()
    assert denied["needs_human"] is True
    assert denied["escalation_reason"] == "approval_denied"


def test_voice_websocket_full_turn_with_audio_out(client):
    """Poora voice turn: audio bhejo, transcript inject karo, aawaz wapas paao.

    Turn-taking `speaking` events se pata chalti hai (Twilio ke mark jaisa),
    "audio aana band ho gaya" se nahi — server audio burst mein bhejta hai.
    """
    s = get_settings()
    speech = tone(600, sample_rate=s.sample_rate, freq=280, amplitude=0.4)
    quiet = silence(600, sample_rate=s.sample_rate)

    def collect_until_quiet(ws, limit: int = 600) -> int:
        """Ek utterance ka audio ginno, jab tak bot bolna khatam na kare."""
        audio, started = 0, False
        for _ in range(limit):
            msg = ws.receive()
            if msg.get("bytes"):
                audio += len(msg["bytes"])
                continue
            text = msg.get("text")
            if not text:
                continue
            event = json.loads(text)
            if event.get("type") != "speaking":
                continue
            if event["state"] == "start":
                started = True
            elif started:
                return audio
        return audio

    with client.websocket_connect("/voice/stream") as ws:
        ready = json.loads(ws.receive_text())
        assert ready["type"] == "ready" and ready["call_id"].startswith("call_")

        greeting_audio = collect_until_quiet(ws)
        assert greeting_audio > 0, "greeting audio aana chahiye"

        ws.send_text(json.dumps({"type": "utterance", "text": "mera order 12345 kahan hai"}))
        ws.send_bytes(speech)
        ws.send_bytes(quiet)

        reply_audio = collect_until_quiet(ws)
        assert reply_audio > 0, "jawab ka TTS audio aana chahiye"

        ws.send_text(json.dumps({"type": "stop"}))


def test_twilio_inbound_returns_streaming_twiml(client):
    resp = client.post(
        "/voice/twilio/inbound",
        data={"CallSid": "CA123", "From": "+919876543210", "To": "+911140001234"},
    )
    assert resp.status_code == 200
    assert "<Stream url=" in resp.text
    assert "record" in resp.text.lower()  # consent announcement


def test_outbound_respects_compliance_gate(client):
    blocked = client.post("/voice/outbound/call?to=+919999990000").json()
    assert blocked["queued"] is False and blocked["reason"] == "compliance_block"
