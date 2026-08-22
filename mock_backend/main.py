"""Mock enterprise REST services — order / billing / ticket (Part 10.3).

Yeh woh "pehle se maujood backend" hai jise AI chhedta nahi, sirf istemaal
karta hai. Tools aur MCP server dono isi ko call karte hain.

Chalayein:  uvicorn mock_backend.main:app --port 9100
"""

from __future__ import annotations

import asyncio
import os
import random
import uuid
from datetime import date, timedelta

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI(title="mock-enterprise-backend", version="1.0.0")

# Artificial latency — tool timeout, filler aur retry ka behaviour test karne ke liye
LATENCY_MS = int(os.getenv("MOCK_LATENCY_MS", "120"))
FAIL_RATE = float(os.getenv("MOCK_FAIL_RATE", "0"))

ORDERS = {
    "12345": {"order_id": "12345", "status": "in_transit", "eta": "kal shaam tak", "amount": 2499.0, "customer_id": "usr_193"},
    "67890": {"order_id": "67890", "status": "delivered", "eta": "18 August", "amount": 899.0, "customer_id": "usr_193"},
    "55501": {"order_id": "55501", "status": "delayed", "eta": "2 din", "amount": 15990.0, "customer_id": "usr_204"},
}
CUSTOMERS = {
    "+919876543210": {"customer_id": "usr_193", "name": "Ravi Kumar", "language": "hi-IN", "orders": ["12345", "67890"], "account_id": "acc_193"},
    "+919812345678": {"customer_id": "usr_204", "name": "Priya Sharma", "language": "en-IN", "orders": ["55501"], "account_id": "acc_204"},
}
BILLING = {
    "acc_193": {"account_id": "acc_193", "amount_due": "1450", "due_date": "25 August", "last_payment": "1200"},
    "acc_204": {"account_id": "acc_204", "amount_due": "0", "due_date": "-", "last_payment": "2100"},
    "usr_193": {"account_id": "usr_193", "amount_due": "1450", "due_date": "25 August", "last_payment": "1200"},
}
TICKETS: dict[str, dict] = {}
REFUNDS: dict[str, dict] = {}
TRANSFERS: list[dict] = []


async def _simulate() -> None:
    await asyncio.sleep(LATENCY_MS / 1000)
    if FAIL_RATE and random.random() < FAIL_RATE:
        raise HTTPException(500, detail="upstream service error (simulated)")


@app.get("/orders/{order_id}")
async def get_order(order_id: str) -> dict:
    await _simulate()
    if order_id not in ORDERS:
        raise HTTPException(404, detail="order nahi mila")
    return ORDERS[order_id]


@app.get("/customers")
async def get_customer(phone: str) -> dict:
    await _simulate()
    if phone not in CUSTOMERS:
        raise HTTPException(404, detail="customer nahi mila")
    return CUSTOMERS[phone]


@app.get("/billing/{account_id}")
async def get_billing(account_id: str) -> dict:
    await _simulate()
    if account_id not in BILLING:
        raise HTTPException(404, detail="account nahi mila")
    return BILLING[account_id]


class TicketIn(BaseModel):
    customer_id: str
    category: str
    summary: str
    priority: str = "normal"


@app.post("/tickets")
async def create_ticket(payload: TicketIn) -> dict:
    await _simulate()
    ticket_id = str(random.randint(700100, 799999))
    TICKETS[ticket_id] = {
        "ticket_id": ticket_id,
        **payload.model_dump(),
        "sla_date": str(date.today() + timedelta(days=2)),
        "status": "open",
    }
    return TICKETS[ticket_id]


class RefundIn(BaseModel):
    order_id: str
    amount: float
    reason: str


@app.post("/refunds")
async def create_refund(payload: RefundIn) -> dict:
    await _simulate()
    refund_id = f"rfnd_{uuid.uuid4().hex[:8]}"
    REFUNDS[refund_id] = {
        "refund_id": refund_id,
        **payload.model_dump(),
        "status": "initiated",
        "credited_in_days": "5",
    }
    return REFUNDS[refund_id]


class TransferIn(BaseModel):
    call_id: str
    reason: str
    queue: str = "support_l1"


@app.post("/transfers")
async def transfer(payload: TransferIn) -> dict:
    await _simulate()
    record = {**payload.model_dump(), "agent_id": "agent_17", "wait_seconds": 25}
    TRANSFERS.append(record)
    return record


@app.get("/health")
async def health() -> dict:
    return {
        "status": "ok",
        "latency_ms": LATENCY_MS,
        "fail_rate": FAIL_RATE,
        "tickets": len(TICKETS),
        "refunds": len(REFUNDS),
        "transfers": len(TRANSFERS),
    }
