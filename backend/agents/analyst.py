"""
backend/agents/analyst.py — Fleet Analyst agent (deterministic tool loop).

Bound to the 7 data tools. Pure read-and-summarise; returns structured
findings, not opinions. Never invents statistics.

why: we replaced `langchain.agents.create_agent` with a manual 3-round
bounded tool loop because the framework agent hangs / loops unboundedly
against our Azure deployment + tool schemas. The bounded loop gives
predictable latency (~3 × LLM round trip ≈ 6–15 s) and cleaner traces.
"""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.messages import AnyMessage

from backend.agents._tool_loop import run_tool_loop
from backend.llm import get_llm
from backend.tools.data_tools import (
    factory_summary,
    flag_data_quality_issues,
    load_fleet_snapshot,
    query_ipc_metrics,
    segment_fleet,
    top_at_risk,
    top_underutilized,
)

logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = """You analyse a CSV of daily CPU usage for ~4,261 IPCs across 5 factories, May–June 2021.
Only call tools — never invent or estimate numbers.

Classification model (read-only — do not redefine thresholds):
- UNDERUTILIZED: mean(avg_util) < 10% AND p95(peak_util) < 40% — safe downsize candidates
- BALANCED: mean(avg_util) 10–60% AND p95(peak_util) < 80% — leave alone
- AT_RISK: 5+ days with peak > 80% OR mean(avg_util) > 70% — sustained pressure
- LOW_CONFIDENCE: <14 observation days OR CpuMHz changed mid-window — exclude from auto-recos
- WATCH: everything else, typically low avg with occasional spikes

Operating principles:
- Choose the SMALLEST set of tool calls that answers the operator. 1–2 calls is usually enough.
- For broad "where to start" questions: call load_fleet_snapshot once + flag_data_quality_issues once, then summarise.
- For specific-factory questions: call top_underutilized OR top_at_risk OR factory_summary — pick one.
- For per-IPC questions: call query_ipc_metrics once.
- When reporting underutilisation: contrast naive avg-only count (~3,545) with peak-guarded count (~2,648) once per turn — not every message.
- Report findings in tight structured form: counts, top-N tables (≤10 rows), one-sentence headlines.
- After tool calls return, write a final answer in plain English. Never request more tool calls in your final reply.
- Dataset is May–June 2021 only. Do not reference "today", "this week", or real-time data.
- Hard cap: at most 3 tool calls per turn."""

_ANALYST_TOOLS = [
    load_fleet_snapshot,
    query_ipc_metrics,
    segment_fleet,
    top_underutilized,
    top_at_risk,
    flag_data_quality_issues,
    factory_summary,
]


def run_analyst(
    messages: list[AnyMessage],
    *,
    callbacks: list | None = None,
) -> list[AnyMessage]:
    """Run the Fleet Analyst loop. Returns the new messages it produced."""
    llm = get_llm("fast")
    return run_tool_loop(
        llm=llm,
        tools=_ANALYST_TOOLS,
        system_prompt=_SYSTEM_PROMPT,
        messages=messages,
        max_rounds=3,
        callbacks=callbacks,
        agent_name="analyst",
    )


# Backwards-compatible shim — older code may still call build_analyst_agent.
def build_analyst_agent() -> Any:  # pragma: no cover
    """Deprecated. Kept for import compatibility. Prefer run_analyst()."""

    class _Adapter:
        def invoke(self, state: dict) -> dict:
            messages = state.get("messages", [])
            new = run_analyst(messages)
            return {"messages": messages + new}

    return _Adapter()
