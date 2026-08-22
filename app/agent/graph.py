"""LangGraph — saaf-saaf kheencha hua state machine (Part 6.4, Part 15).

START -> classify -> [rag | order_tool | billing_tool | refund | smalltalk | escalate]
      -> respond -> guardrail -> END | escalate -> END

Do cheezein jo isse production tool banati hain:
  * checkpointer  : har step par state persist. Call kat gayi? usi state se resume.
  * interrupt_before=["refund_tool"] : paise wale action se pehle graph ruk jaata
    hai aur state save ho jaati hai. Approval ke baad wahin se aage.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from langgraph.graph import END, START, StateGraph

from app.agent.checkpoint import build_checkpointer
from app.agent.nodes import Deps, make_nodes, route_after_classify, route_after_guardrail
from app.agent.state import AgentState, new_state
from app.config import Settings, get_settings
from app.llm.client import BaseLLM, build_llm
from app.logging_setup import get_logger, new_request_id
from app.observability import LatencyBudget
from app.rag.retriever import HybridRetriever
from app.tools.mcp_client import MCPClient
from app.tools.registry import ToolRegistry

log = get_logger("graph")


def build_graph(deps: Deps, checkpointer=None):
    nodes = make_nodes(deps)
    g = StateGraph(AgentState)

    for name, fn in nodes.items():
        g.add_node(name, fn)

    g.add_edge(START, "classify")
    g.add_conditional_edges(
        "classify",
        route_after_classify,
        {
            "rag": "rag",
            "order_tool": "order_tool",
            "billing_tool": "billing_tool",
            "refund_tool": "refund_tool",
            "smalltalk": "smalltalk",
            "escalate": "escalate",
            "respond": "respond",
        },
    )
    for tool_node in ("rag", "order_tool", "billing_tool", "refund_tool", "smalltalk"):
        g.add_edge(tool_node, "respond")
    g.add_edge("respond", "guardrail")
    g.add_conditional_edges(
        "guardrail", route_after_guardrail, {"escalate": "escalate", "end": END}
    )
    g.add_edge("escalate", END)

    return g.compile(
        checkpointer=checkpointer,
        # Part 6.4 — sensitive action se pehle rukna. Human approval ke bina refund nahi.
        interrupt_before=["refund_tool"],
    )


@dataclass
class TurnResult:
    answer: str
    state: dict
    budget: LatencyBudget
    interrupted: bool = False

    @property
    def needs_human(self) -> bool:
        return bool(self.state.get("needs_human"))

    @property
    def sources(self) -> list[str]:
        return list(self.state.get("sources") or [])


class VoiceAgent:
    """Graph ke upar patli service layer — API aur voice gateway dono isse use karte hain."""

    def __init__(
        self,
        *,
        retriever: HybridRetriever,
        tools: ToolRegistry,
        llm: BaseLLM | None = None,
        settings: Settings | None = None,
        mcp: MCPClient | None = None,
    ) -> None:
        self.s = settings or get_settings()
        self.deps = Deps(
            llm=llm or build_llm(self.s),
            retriever=retriever,
            tools=tools,
            settings=self.s,
            mcp=mcp,
        )
        self.graph = None
        self.checkpointer = None

    async def start(self) -> None:
        self.checkpointer = await build_checkpointer(self.s)
        self.graph = build_graph(self.deps, self.checkpointer)

    def _config(self, thread_id: str, *, queue: asyncio.Queue | None = None) -> dict:
        return {
            "configurable": {
                "thread_id": thread_id,  # voicebot mein = call SID
                "sentence_queue": queue,
            },
            "recursion_limit": self.s.max_agent_steps * 4,
        }

    async def arun(
        self,
        *,
        thread_id: str,
        user_text: str,
        base: dict | None = None,
        queue: asyncio.Queue | None = None,
        budget: LatencyBudget | None = None,
        stt_confidence: float = 1.0,
    ) -> TurnResult:
        assert self.graph is not None, "start() call karein"
        budget = budget or LatencyBudget(request_id=new_request_id(), call_id=thread_id)
        seed = dict(base or {})
        seed["messages"] = [{"role": "user", "content": user_text}]
        seed["stt_confidence"] = stt_confidence
        config = self._config(thread_id, queue=queue)

        async with budget.aspan("agent"):
            final = await self.graph.ainvoke(seed, config=config)

        snapshot = await self.graph.aget_state(config)
        interrupted = bool(snapshot.next)
        if interrupted:
            log.info(
                "graph_interrupted",
                fields={"thread_id": thread_id, "next": list(snapshot.next)},
            )
        return TurnResult(
            answer=final.get("answer", ""),
            state=final,
            budget=budget,
            interrupted=interrupted,
        )

    async def aresume(self, *, thread_id: str, approved: bool = True) -> TurnResult:
        """Approval ke baad wahin se aage (Part 6.4 ka human-in-the-loop)."""
        assert self.graph is not None
        config = self._config(thread_id)
        await self.graph.aupdate_state(config, {"approved": approved})
        final = await self.graph.ainvoke(None, config=config)
        return TurnResult(
            answer=final.get("answer", ""),
            state=final,
            budget=LatencyBudget(request_id=new_request_id(), call_id=thread_id),
        )

    async def state_of(self, thread_id: str) -> dict:
        assert self.graph is not None
        snapshot = await self.graph.aget_state(self._config(thread_id))
        return dict(snapshot.values or {})

    @staticmethod
    def seed_state(**kwargs) -> dict:
        return dict(new_state(**kwargs))
