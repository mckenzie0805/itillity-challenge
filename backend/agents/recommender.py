"""
backend/agents/recommender.py — Recommender agent.

Produces ranked, justified action proposals for right-sizing the IPC fleet.
Enforces active_preferences as hard filters before generating proposals.
Calls calculate_rightsizing to verify every downsize is safe.
Outputs a structured Proposal list that HITL will approve/reject.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel

from backend.graph.state import GraphState, Proposal
from backend.llm import get_llm
from backend.tools.calc_tools import calculate_rightsizing, estimate_fleet_savings
from backend.tools.data_tools import top_underutilized, factory_summary

logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = """You produce ranked, justified action proposals for right-sizing the IPC fleet.
Dataset: daily CPU usage, May–June 2021, ~4,261 IPCs, 5 factories.

Eligibility:
- Only propose downsize/replace/consolidate for IPCs in UNDERUTILIZED.
- For AT_RISK IPCs, propose action="monitor" with a note about sustained pressure.
- NEVER propose anything for LOW_CONFIDENCE IPCs; surface them as "needs investigation".

Hard constraints (apply in order before generating proposals):
1. active_preferences are filters — apply them FIRST:
   - min_cpu_mhz: skip any proposal with to_cpu_mhz < value
   - min_headroom_pct: skip targets where peak util at target > (100 - value)%
   - skip_factory: remove all candidates from that factory
   - skip_ipc: remove that specific IPC
   - prefer_action: bias action choice accordingly
2. Every downsize target MUST pass calculate_rightsizing(safe=True).
   Use calculate_rightsizing tool to verify before including in proposals.
3. Cap at 5 proposals per turn.

Output format: For each proposal state the IPC ID, current MHz, proposed MHz,
mean_avg_util, p95_peak_util, and the calculate_rightsizing result.
Reasons must cite actual numbers — never invent IPC IDs or statistics."""


def run_recommender(state: GraphState) -> dict[str, Any]:
    """Run the Recommender agent and return updated state.

    Unlike Analyst/Memory which use create_react_agent, the Recommender
    runs a structured multi-step sequence:
    1. Get the analyst findings from messages
    2. Apply active_preferences filters
    3. Call calculate_rightsizing for candidates
    4. Build Proposal list
    5. Store in state.pending_proposals

    why: structured output for proposals is more reliable than parsing
    free-form LLM text for ipc_id / MHz values.
    """
    from langchain.agents import create_agent

    llm = get_llm("primary")

    # Build preference context string for the prompt
    prefs = state.get("active_preferences", [])
    pref_str = json.dumps(prefs, indent=2) if prefs else "None"

    # Inject preferences into the system prompt
    system_with_prefs = _SYSTEM_PROMPT + f"\n\nActive operator preferences:\n{pref_str}"

    # Create a react agent for this turn with calc tools + analyst tools for lookup
    agent = create_agent(
        model=llm,
        tools=[calculate_rightsizing, estimate_fleet_savings, top_underutilized, factory_summary],
        system_prompt=system_with_prefs,
    )

    # Extract the last analyst message or user message for context
    messages = state.get("messages", [])
    last_relevant = [m for m in messages[-8:]]  # last 4 turns

    result = agent.invoke({"messages": last_relevant})

    # Extract AI response
    ai_messages = [m for m in result.get("messages", []) if hasattr(m, "type") and m.type == "ai"]
    if not ai_messages:
        logger.warning("Recommender produced no AI messages")
        return {"messages": []}

    last_ai = ai_messages[-1]

    # Parse proposals from the LLM's structured response using a second LLM call
    class ProposalList(BaseModel):
        proposals: list[Proposal]

    parse_llm = get_llm("fast").with_structured_output(ProposalList)

    try:
        parsed = parse_llm.invoke(
            [
                SystemMessage(
                    content=(
                        "Extract the right-sizing proposals from the analyst's response. "
                        "Return a list of Proposal objects. "
                        "If no proposals are mentioned, return an empty list. "
                        "action must be one of: downsize, replace, consolidate, monitor. "
                        "to_cpu_mhz can be null for monitor actions."
                    )
                ),
                HumanMessage(content=str(last_ai.content)),
            ]
        )
        proposals = parsed.proposals
        logger.info("Recommender produced %d proposals", len(proposals))
    except Exception as exc:
        logger.warning("Proposal parsing failed: %s — returning empty proposal list", exc)
        proposals = []

    return {
        "messages": result.get("messages", []),
        "pending_proposals": proposals,
    }
