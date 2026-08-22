"""LangGraph state — typed, shared, persisted (Part 6.4).

Yeh "state" hai, "memory" nahi (Part 8.1 ka antar):
  context = is call ka model input        (kahin store nahi hota)
  memory  = aage ke liye rakhi jaankari   (Redis / vector store)
  state   = workflow ka current data      (yahi file, checkpointer mein persist)
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, TypedDict

Intent = Literal[
    "order_status",
    "billing",
    "refund",
    "policy_question",
    "agent_request",
    "smalltalk",
    "other",
]


def append_messages(left: list, right: list) -> list:
    """Reducer: node jo messages lautaata hai wo jud jaate hain, replace nahi hote.

    (LangGraph ka built-in add_messages LangChain message objects ke liye yahi
    karta hai; hum plain dict rakhte hain taaki state JSON-serializable rahe —
    Redis checkpointer aur trace logging dono ke liye zaroori.)
    """
    return (left or []) + (right or [])


class AgentState(TypedDict, total=False):
    # --- identity / channel ---
    call_id: str
    request_id: str
    channel: Literal["voice", "text"]
    language: str
    customer_id: str
    tenant_id: str

    # --- conversation ---
    messages: Annotated[list[dict], append_messages]
    summary: str  # rolling summary (Part 8.2)
    facts: dict[str, Any]  # structured facts — sabse sasta memory

    # --- routing / tools ---
    intent: Intent
    intent_confidence: float
    order_id: str | None
    account_id: str | None
    pending_tool: str | None
    pending_args: dict[str, Any]
    tool_result: dict[str, Any] | None
    approved: bool

    # --- retrieval ---
    context: str
    sources: list[str]
    retrieval_strategy: str

    # --- output / safety ---
    answer: str
    guardrail_ok: bool
    guardrail_reason: str | None
    needs_human: bool
    escalation_reason: str | None
    step: int
    stt_confidence: float
    repeat_count: int


def new_state(
    *,
    call_id: str,
    request_id: str,
    channel: str = "voice",
    language: str = "hi-IN",
    customer_id: str = "",
    tenant_id: str = "default",
) -> AgentState:
    return AgentState(
        call_id=call_id,
        request_id=request_id,
        channel=channel,  # type: ignore[arg-type]
        language=language,
        customer_id=customer_id,
        tenant_id=tenant_id,
        messages=[],
        summary="",
        facts={},
        intent="other",
        intent_confidence=0.0,
        order_id=None,
        account_id=None,
        pending_tool=None,
        pending_args={},
        tool_result=None,
        approved=False,
        context="",
        sources=[],
        retrieval_strategy="",
        answer="",
        guardrail_ok=True,
        guardrail_reason=None,
        needs_human=False,
        escalation_reason=None,
        step=0,
        stt_confidence=1.0,
        repeat_count=0,
    )
