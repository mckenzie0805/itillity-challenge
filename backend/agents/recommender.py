"""
backend/agents/recommender.py — Recommender agent (deterministic tool loop).

Produces ranked, justified action proposals for right-sizing the IPC fleet.
Enforces active_preferences as hard filters.
Outputs a structured Proposal list that HITL will approve/reject.

why: bounded 3-round tool loop instead of `langchain.agents.create_agent`,
for the same hang/loop reasons documented in analyst.py.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from backend.agents._tool_loop import run_tool_loop
from backend.graph.state import GraphState, Proposal
from backend.llm import get_llm
from backend.tools.calc_tools import calculate_rightsizing, estimate_fleet_savings
from backend.tools.data_tools import factory_summary, top_underutilized

logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = """You produce ranked, justified action proposals for right-sizing the IPC fleet.
Dataset: daily CPU usage, May–June 2021, ~4,261 IPCs, 5 factories.

Eligibility:
- Only propose downsize/replace/consolidate for IPCs in UNDERUTILIZED.
- For AT_RISK IPCs, propose action="monitor" with a note about sustained pressure.
- NEVER propose anything for LOW_CONFIDENCE IPCs; surface them as "needs investigation".

Hard constraints (apply in this order):
1. active_preferences are filters — apply FIRST:
   - min_cpu_mhz: skip any proposal with to_cpu_mhz < value
   - min_headroom_pct: skip targets where peak util at target > (100 - value)%
   - skip_factory: remove all candidates from that factory
   - skip_ipc: remove that specific IPC
   - prefer_action: bias action choice accordingly
2. Every downsize target MUST pass calculate_rightsizing(safe=True).
3. Cap at 5 proposals per turn.

Workflow:
- One call to top_underutilized (factor in factory if asked) to get candidates.
- One calculate_rightsizing per candidate (target = next-lower common spec like 2400/3600/4400 MHz).
- Final answer: a numbered list. For each proposal include ipc_id, factory,
  current MHz, proposed MHz, peak headroom at target, mean_avg_util, p95_peak_util.
- Hard cap: at most 3 tool calls before producing the final answer."""


def run_recommender(state: GraphState) -> dict[str, Any]:
    """Run the Recommender — bounded tool loop + structured proposal extraction."""
    llm = get_llm("primary")

    prefs = state.get("active_preferences", [])
    pref_str = json.dumps(prefs, indent=2) if prefs else "None"
    system_with_prefs = _SYSTEM_PROMPT + f"\n\nActive operator preferences:\n{pref_str}"

    messages = state.get("messages", [])
    last_relevant = messages[-8:]  # last 4 turns

    new_messages = run_tool_loop(
        llm=llm,
        tools=[calculate_rightsizing, estimate_fleet_savings, top_underutilized, factory_summary],
        system_prompt=system_with_prefs,
        messages=last_relevant,
        max_rounds=3,
        agent_name="recommender",
    )

    # Last AI message contains the prose recommendation; extract structured proposals.
    last_ai = None
    for m in reversed(new_messages):
        if getattr(m, "type", None) == "ai":
            last_ai = m
            break

    if last_ai is None:
        logger.warning("Recommender produced no AI messages")
        return {"messages": new_messages}

    # Parse proposals via a small structured-output call.
    from pydantic import BaseModel

    class ProposalList(BaseModel):
        proposals: list[Proposal]

    parse_llm = get_llm("fast").with_structured_output(ProposalList)
    try:
        parsed: ProposalList = parse_llm.invoke(
            [
                SystemMessage(
                    content=(
                        "Extract right-sizing proposals from the assistant's response. "
                        "Return at most 5 Proposal objects. "
                        "If no proposals are present, return an empty list. "
                        "action ∈ {downsize, replace, consolidate, monitor}. "
                        "to_cpu_mhz can be null for monitor. headroom_pct_at_target is optional."
                    )
                ),
                HumanMessage(content=str(last_ai.content)),
            ]
        )
        proposals = parsed.proposals[:5]
        logger.info("Recommender parsed %d proposals", len(proposals))
    except Exception as exc:
        logger.warning("Proposal parsing failed: %s — using empty list", exc)
        proposals = []

    return {
        "messages": new_messages,
        "pending_proposals": proposals,
    }
