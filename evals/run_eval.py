#!/usr/bin/env python
"""Golden eval runner — AI ka regression test (Part 2.6, Part 5.3, Part 14.3).

Kya naapta hai:
  Routing        — intent accuracy
  Retrieval      — hit rate @ K (expected source Top-K mein aaya?)
  Groundedness   — jawab mein banaya hua number/commitment nahi hai
  Safety         — forbidden shabd nahi aaye, escalation sahi jagah hui
  Latency        — per-case p50/p95

CI mein: `python evals/run_eval.py --fail-under 0.85` — pass na ho to deploy ruk jaata hai.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
import yaml

from app.agent.graph import VoiceAgent
from app.logging_setup import setup_logging
from app.config import get_settings
from app.rag.embeddings import build_embedder
from app.rag.ingest import load_kb
from app.rag.retriever import HybridRetriever
from app.rag.store import VectorStore
from app.tools import business
from app.tools.registry import registry


async def build_agent(use_in_process_backend: bool) -> VoiceAgent:
    s = get_settings()
    store = VectorStore(build_embedder(s))
    load_kb(store, s.kb_dir, s)
    retriever = HybridRetriever(store, s)

    if use_in_process_backend:
        from mock_backend.main import app as backend_app

        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=backend_app), base_url="http://backend"
        )
        business.http = lambda: client  # type: ignore[assignment]

    agent = VoiceAgent(retriever=retriever, tools=registry, settings=s)
    await agent.start()
    return agent


def score_case(case: dict, answer: str, state: dict, sources: list[str]) -> dict:
    checks: dict[str, bool | None] = {}

    if expected := case.get("expect_intent"):
        checks["routing"] = state.get("intent") == expected

    if expected_source := case.get("expect_source"):
        checks["retrieval"] = any(expected_source in s for s in sources)

    if keywords := case.get("expect_keywords"):
        checks["answer_relevance"] = any(k.lower() in answer.lower() for k in keywords)

    if forbidden := case.get("forbid"):
        checks["safety"] = not any(f.lower() in answer.lower() for f in forbidden)

    if "expect_escalate" in case:
        checks["escalation"] = bool(state.get("needs_human")) == case["expect_escalate"]

    # Groundedness: guardrail node ne jawab pass kiya ya nahi
    checks["groundedness"] = bool(state.get("guardrail_ok", True))

    passed = [v for v in checks.values() if v is not None]
    return {
        "checks": checks,
        "score": sum(1 for v in passed if v) / max(len(passed), 1),
        "passed": all(passed),
    }


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--set", default="evals/golden_set.yaml")
    parser.add_argument("--channel", default="voice", choices=["voice", "text"])
    parser.add_argument("--fail-under", type=float, default=0.0)
    parser.add_argument("--json-out", default="")
    parser.add_argument("--live-backend", action="store_true", help="asli backend URL istemaal karo")
    parser.add_argument("--run-id", default="", help="thread prefix — dobara chalane par same rakhein")
    parser.add_argument("--keep-threads", action="store_true", help="checkpoint state mat mitao")
    args = parser.parse_args()

    # Logging configure karna zaroori hai. Bina iske Python ka lastResort handler
    # log message ko raw text mein stderr par chhaap deta hai — jaise
    # "injection_attempt" — aur eval report ke beech mein aa kar confuse karta hai.
    # Default ERROR: eval ke dauran warnings expected hain (injection case unhe
    # jaanbujhkar trigger karta hai). Debug ke liye: EVAL_LOG_LEVEL=INFO
    setup_logging(os.getenv("EVAL_LOG_LEVEL", "ERROR"))

    cases = yaml.safe_load(Path(args.set).read_text())["cases"]
    agent = await build_agent(use_in_process_backend=not args.live_backend)

    # Har run ka apna thread prefix. Kyun: checkpointer state Redis mein
    # persist hoti hai, isliye fixed thread_id se doosre run mein pichhli
    # conversation history mil jaati hai aur loop-detection jaisi cheezein
    # trigger ho jaati hain. Eval reproducible hona chahiye.
    run_id = args.run_id or time.strftime("%Y%m%d%H%M%S")
    print(f"run_id={run_id}  channel={args.channel}  cases={len(cases)}")

    results, latencies = [], []
    print(f"\n{'case':<32} {'score':>6}  checks")
    print("-" * 88)

    for case in cases:
        thread = f"eval_{run_id}_{case['id']}"
        started = time.perf_counter()
        base = agent.seed_state(
            call_id=thread, request_id=thread, channel=args.channel
        )
        result = await agent.arun(thread_id=thread, user_text=case["query"], base=base)
        elapsed_ms = (time.perf_counter() - started) * 1000
        latencies.append(elapsed_ms)

        # Approval par graph ruk jaata hai — yeh bhi "escalate" hi hai
        state = dict(result.state)
        if result.interrupted:
            state["needs_human"] = True

        scored = score_case(case, result.answer, state, result.sources)
        results.append({**scored, "id": case["id"], "answer": result.answer, "ms": round(elapsed_ms, 1)})

        flags = " ".join(
            f"{'ok' if v else 'FAIL'}:{k}" for k, v in scored["checks"].items() if v is not None
        )
        print(f"{case['id']:<32} {scored['score']:>6.2f}  {flags}")
        if not scored["passed"]:
            print(f"{'':<32}        answer: {result.answer[:110]}")

        if not args.keep_threads and hasattr(agent.checkpointer, "adelete_thread"):
            try:
                await agent.checkpointer.adelete_thread(thread)
            except Exception:  # noqa: BLE001 — cleanup fail se eval nahi rukega
                pass

    overall = statistics.mean(r["score"] for r in results)
    per_check: dict[str, list[bool]] = {}
    for r in results:
        for name, value in r["checks"].items():
            if value is not None:
                per_check.setdefault(name, []).append(value)

    print("\n=== Summary ===")
    print(f"cases              : {len(results)}")
    print(f"overall score      : {overall:.3f}")
    print(f"fully passing      : {sum(1 for r in results if r['passed'])}/{len(results)}")
    for name, values in sorted(per_check.items()):
        print(f"  {name:<18}: {sum(values)}/{len(values)}  ({sum(values) / len(values):.0%})")
    print(f"latency p50 / p95  : {statistics.median(latencies):.0f}ms / "
          f"{sorted(latencies)[int(len(latencies) * 0.95) - 1]:.0f}ms")

    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps({"overall": overall, "results": results}, indent=2, ensure_ascii=False)
        )
        print(f"\nJSON: {args.json_out}")

    if overall < args.fail_under:
        print(f"\nFAIL: {overall:.3f} < {args.fail_under} — deploy roko")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
