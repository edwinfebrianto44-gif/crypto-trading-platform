"""Offline smoke test: LangGraph 1.3.0 for the "/beli" flow (rule parse -> optional LLM parse -> confirm -> record).

Shows what LangGraph adds: checkpointed state per thread and human-in-the-loop via interrupt()/Command(resume=).
The LLM node is a fake (no network). Also times the same flow as a plain-Python state machine.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from importlib.metadata import version
from pathlib import Path
from typing import TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

sys.path.insert(0, str(Path(__file__).resolve().parent))
import botlogic as bl  # noqa: E402


class FlowState(TypedDict, total=False):
    text: str
    intent: dict | None
    source: str
    decision: str
    reply: str
    ledger: list[dict]


LLM_CALLS = 0


def parse_rule(state: FlowState) -> FlowState:
    it = bl.parse_trade_nl(state["text"])
    if it is None:
        return {"intent": None}
    return {"intent": {"intent": it.intent, "asset": it.asset, "amount_idr": str(it.amount_idr)}, "source": "rule"}


async def parse_llm(state: FlowState) -> FlowState:
    global LLM_CALLS
    LLM_CALLS += 1
    await asyncio.sleep(0)  # stands in for a Gemini call returning schema-valid JSON
    return {"intent": {"intent": "beli", "asset": "ETH", "amount_idr": "50000"}, "source": "llm"}


def route_after_rule(state: FlowState) -> str:
    return "confirm" if state.get("intent") else "parse_llm"


def confirm(state: FlowState) -> FlowState:
    decision = interrupt({"summary": state["intent"], "buttons": ["Konfirmasi", "Batal"]})
    return {"decision": decision}


def record(state: FlowState) -> FlowState:
    if state["decision"] == "Konfirmasi":
        return {"ledger": [*state.get("ledger", []), state["intent"]], "reply": "Transaksi tercatat."}
    return {"reply": "Dibatalkan."}


def build(checkpointer: InMemorySaver):
    g = StateGraph(FlowState)
    g.add_node("parse_rule", parse_rule)
    g.add_node("parse_llm", parse_llm)
    g.add_node("confirm", confirm)
    g.add_node("record", record)
    g.add_edge(START, "parse_rule")
    g.add_conditional_edges("parse_rule", route_after_rule, ["confirm", "parse_llm"])
    g.add_edge("parse_llm", "confirm")
    g.add_edge("confirm", "record")
    g.add_edge("record", END)
    return g.compile(checkpointer=checkpointer)


def plain_flow(text: str, decision: str) -> dict:
    """The same flow without a framework: two steps, state kept by the caller (e.g. Redis hash)."""
    it = bl.parse_trade_nl(text)
    intent = {"intent": it.intent, "asset": it.asset, "amount_idr": str(it.amount_idr)} if it else \
        {"intent": "beli", "asset": "ETH", "amount_idr": "50000"}
    pending = {"intent": intent}  # step 1 result, persisted until the button press
    return {"ledger": [pending["intent"]]} if decision == "Konfirmasi" else {"reply": "Dibatalkan."}


async def main() -> int:
    saver = InMemorySaver()
    graph = build(saver)
    out: dict = {"langgraph": version("langgraph"), "langchain-core": version("langchain-core")}

    cfg = {"configurable": {"thread_id": "chat-123456789-1003"}}
    first = await graph.ainvoke({"text": "Saya membeli BTC Rp10.000", "ledger": []}, cfg)
    snap = await graph.aget_state(cfg)
    out["run1_interrupt_payload"] = [i.value for i in first.get("__interrupt__", [])]
    out["run1_next_nodes"] = list(snap.next)
    resumed = await graph.ainvoke(Command(resume="Konfirmasi"), cfg)
    out["run1_final"] = {"reply": resumed.get("reply"), "ledger": resumed.get("ledger"), "source": resumed.get("source")}
    out["run1_checkpoints_stored"] = len([c async for c in saver.alist(cfg)])

    cfg2 = {"configurable": {"thread_id": "chat-123456789-1010"}}
    await graph.ainvoke({"text": "tolong catat beli eth 50 ribu kemarin", "ledger": []}, cfg2)
    r2 = await graph.ainvoke(Command(resume="Batal"), cfg2)
    out["run2_final"] = {"reply": r2.get("reply"), "source": r2.get("source"), "llm_calls": LLM_CALLS}

    n = 200
    t0 = time.perf_counter()
    for i in range(n):
        c = {"configurable": {"thread_id": f"bench-{i}"}}
        await graph.ainvoke({"text": "Saya membeli BTC Rp10.000", "ledger": []}, c)
        await graph.ainvoke(Command(resume="Konfirmasi"), c)
    lg_ms = (time.perf_counter() - t0) / n * 1000
    t0 = time.perf_counter()
    for _ in range(n):
        plain_flow("Saya membeli BTC Rp10.000", "Konfirmasi")
    plain_ms = (time.perf_counter() - t0) / n * 1000
    out["bench_ms_per_flow"] = {"langgraph_inmemory": round(lg_ms, 3), "plain_python": round(plain_ms, 4)}
    out["checks"] = {
        "interrupt_paused_at_confirm": out["run1_next_nodes"] == ["confirm"],
        "resume_recorded_once": out["run1_final"]["ledger"] == [{"intent": "beli", "asset": "BTC", "amount_idr": "10000"}],
        "llm_fallback_used_for_unparsed_text": out["run2_final"] == {"reply": "Dibatalkan.", "source": "llm", "llm_calls": 1},
    }
    print(json.dumps(out, indent=1, default=str))
    return 0 if all(out["checks"].values()) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
