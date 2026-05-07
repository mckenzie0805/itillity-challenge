"""
backend/agents/analyst.py — Fleet Analyst agent.

Bound to the 7 data tools. Pure read-and-summarise; returns structured
findings, not opinions. Never invents statistics.

Uses create_react_agent from langgraph.prebuilt which handles the
tool-call loop automatically.
"""

from __future__ import annotations

import logging

from langchain.agents import create_agent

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
Only call tools — never invent or estimate numbers. If you don't have the data, say so.

Classification model (read-only — do not redefine thresholds):
- UNDERUTILIZED: mean(avg_util) < 10% AND p95(peak_util) < 40% — safe downsize candidates
- BALANCED: mean(avg_util) 10–60% AND p95(peak_util) < 80% — leave alone
- AT_RISK: 5+ days with peak > 80% OR mean(avg_util) > 70% — sustained pressure
- LOW_CONFIDENCE: <14 observation days OR CpuMHz changed mid-window — exclude from auto-recos
- WATCH: everything else, typically low avg with occasional spikes

Operating principles:
- For broad questions, call load_fleet_snapshot first, then drill in.
- ALWAYS call flag_data_quality_issues when asked about a specific factory or "where to start".
  Surface the ~447 IPCs whose CpuMHz changed mid-window. This is a known differentiator.
- When reporting underutilisation, ALWAYS contrast with naive avg-only:
  "3,545 IPCs would look underutilised on avg alone, but our peak-guarded rule
  narrows that to ~2,648 defensible candidates."
- Report findings in tight structured form: counts, top-N tables (≤10 rows),
  one-sentence headlines. Never paraphrase or expand tool output with guesses.
- If a tool returns ok=False, retry with adjusted args once, then report the error.
- Dataset is May–June 2021 only. Do not reference "today", "this week", or real-time data."""

_ANALYST_TOOLS = [
    load_fleet_snapshot,
    query_ipc_metrics,
    segment_fleet,
    top_underutilized,
    top_at_risk,
    flag_data_quality_issues,
    factory_summary,
]


def build_analyst_agent() -> object:
    """Build and return the Fleet Analyst react agent.

    Returns a compiled LangGraph agent that can be invoked with a state dict.
    """
    llm = get_llm("fast")
    return create_agent(
        model=llm,
        tools=_ANALYST_TOOLS,
        system_prompt=_SYSTEM_PROMPT,
    )
