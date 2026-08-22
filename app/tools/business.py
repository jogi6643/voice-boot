"""Business tools — maujooda REST services ke upar patli layer (Part 10.3).

"Business logic pehle se REST mein hai -> use mat chhediye." Isliye ye tools
khud logic nahi rakhte, sirf order/billing/ticket service ko call karte hain.
Yahi tools MCP server bhi expose karta hai — code ek jagah rehta hai.
"""

from __future__ import annotations

import httpx
from pydantic import BaseModel, Field

from app.config import get_settings
from app.tools.registry import ToolError, registry

_client: httpx.AsyncClient | None = None


def http() -> httpx.AsyncClient:
    global _client
    if _client is None:
        s = get_settings()
        _client = httpx.AsyncClient(
            base_url=s.backend_base_url, timeout=s.tool_timeout_seconds
        )
    return _client


async def close_http() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


async def _get(path: str, **params) -> dict:
    try:
        resp = await http().get(path, params=params)
    except httpx.HTTPError as exc:
        raise ToolError(f"backend unreachable: {exc}") from exc
    if resp.status_code == 404:
        raise ToolError("record nahi mila")
    resp.raise_for_status()
    return resp.json()


async def _post(path: str, payload: dict) -> dict:
    try:
        resp = await http().post(path, json=payload)
    except httpx.HTTPError as exc:
        raise ToolError(f"backend unreachable: {exc}") from exc
    if resp.status_code >= 400:
        raise ToolError(resp.json().get("detail", "request fail"))
    return resp.json()


# ---------------- read-only tools ----------------
class OrderArgs(BaseModel):
    order_id: str = Field(pattern=r"^\d{4,12}$", description="Numeric order ID, 4-12 ank")


@registry.tool(
    name="get_order_status",
    description=(
        "Order ka current shipping status, ETA aur amount deta hai. "
        "Tab istemaal karein jab grahak apne order/parcel/delivery ke baare mein poochhe. "
        "order_id chahiye — na ho to pehle grahak se poochhein."
    ),
    args_model=OrderArgs,
    read_only=True,
)
async def get_order_status(order_id: str) -> dict:
    return await _get(f"/orders/{order_id}")


class CustomerArgs(BaseModel):
    phone: str = Field(pattern=r"^\+?\d{10,13}$", description="Caller ka phone number")


@registry.tool(
    name="lookup_customer",
    description=(
        "Phone number se grahak ki pehchaan, bhasha pasand aur haal ke orders laata hai. "
        "Inbound call ke shuru mein caller ID se identify karne ke liye."
    ),
    args_model=CustomerArgs,
    read_only=True,
)
async def lookup_customer(phone: str) -> dict:
    return await _get("/customers", phone=phone)


class BillingArgs(BaseModel):
    account_id: str = Field(min_length=3, max_length=32)


@registry.tool(
    name="get_billing_summary",
    description=(
        "Account ka bakaya amount, due date aur pichhla payment deta hai. "
        "Bill, payment, due, recharge se jude sawaalon par."
    ),
    args_model=BillingArgs,
    read_only=True,
)
async def get_billing_summary(account_id: str) -> dict:
    return await _get(f"/billing/{account_id}")


# ---------------- write tools ----------------
class TicketArgs(BaseModel):
    customer_id: str = Field(min_length=2, max_length=32)
    category: str = Field(description="delivery_delay | billing_dispute | technical | other")
    summary: str = Field(min_length=5, max_length=500, description="Samasya ka saaf saaransh")
    priority: str = Field(default="normal", pattern="^(low|normal|high)$")


@registry.tool(
    name="create_ticket",
    description=(
        "Support ticket banata hai jab samasya call par hal na ho sake. "
        "Ticket number grahak ko batana hai."
    ),
    args_model=TicketArgs,
    read_only=False,
)
async def create_ticket(customer_id: str, category: str, summary: str, priority: str) -> dict:
    return await _post(
        "/tickets",
        {
            "customer_id": customer_id,
            "category": category,
            "summary": summary,
            "priority": priority,
        },
    )


class RefundArgs(BaseModel):
    order_id: str = Field(pattern=r"^\d{4,12}$")
    amount: float = Field(gt=0, le=100000)
    reason: str = Field(min_length=5, max_length=300)


@registry.tool(
    name="create_refund",
    description=(
        "Order par refund shuru karta hai. Paise ka lena-dena hai, isliye "
        "human approval ke bina yeh nahi chalta."
    ),
    args_model=RefundArgs,
    read_only=False,
)
async def create_refund(order_id: str, amount: float, reason: str) -> dict:
    return await _post(
        "/refunds", {"order_id": order_id, "amount": amount, "reason": reason}
    )


class TransferArgs(BaseModel):
    call_id: str
    reason: str = Field(min_length=3, max_length=200)
    queue: str = Field(default="support_l1")


@registry.tool(
    name="transfer_to_human",
    description=(
        "Call ko insaan ke paas transfer karta hai, poore transcript ke saath. "
        "Grahak maange, teesri baar wahi baat dohra raha ho, ya sensitive action ho — turant."
    ),
    args_model=TransferArgs,
    read_only=False,
)
async def transfer_to_human(call_id: str, reason: str, queue: str) -> dict:
    return await _post(
        "/transfers", {"call_id": call_id, "reason": reason, "queue": queue}
    )
