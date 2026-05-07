"""
backend/graph/nodes.py — node functions for the LangGraph StateGraph.

Each node wraps one agent or the HITL approval step.
Nodes receive the full GraphState and return a partial state dict.

Node registry:
  supervisor_node   — routes next_agent
  analyst_node      — Fleet Analyst react agent
  recommender_node  — Recommender agent + proposal extraction
  memory_node       — Memory agent (recall or persist mode)
  hitl_node         — interrupt() + HITLResolution structured-output parser
"""

from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.types import interrupt

from backend.agents.analyst import build_analyst_agent
from backend.agents.memory import run_memory_persist, run_memory_recall
from backend.agents.recommender import run_recommender
from backend.agents.supervisor import route
from backend.graph.state import GraphState, Proposal
from backend.llm import get_llm

logger = logging.getLogger(__name__)


# ── Supervisor node ────────────────────────────────────────────────────────

def supervisor_node(state: GraphState) -> dict[str, Any]:
    """Route to the next agent based on conversation state."""
    return route(state)


# ── Analyst node ───────────────────────────────────────────────────────────

def analyst_node(state: GraphState) -> dict[str, Any]:
    """Run the Fleet Analyst react agent."""
    agent = build_analyst_agent()
    messages = state.get("messages", [])

    result = agent.invoke({"messages": messages[-10:]})  # last 5 turns

    new_messages = result.get("messages", [])
    logger.info("Analyst node complete, produced %d messages", len(new_messages))

    return {
        "messages": new_messages,
        "fleet_snapshot_cached": True,
    }


# ── Recommender node ───────────────────────────────────────────────────────

def recommender_node(state: GraphState) -> dict[str, Any]:
    """Run the Recommender agent and populate pending_proposals."""
    return run_recommender(state)


# ── Memory node ────────────────────────────────────────────────────────────

def memory_node(state: GraphState) -> dict[str, Any]:
    """Run Memory in recall or persist mode depending on state.

    why: mode selection at the node level keeps the graph topology simple —
    one memory node that self-determines whether to recall or persist based
    on last_hitl_resolution presence.
    """
    if state.get("last_hitl_resolution") is not None:
        logger.info("Memory node: PERSIST mode")
        return run_memory_persist(state)
    else:
        logger.info("Memory node: RECALL mode")
        return run_memory_recall(state)


# ── HITL approval node ─────────────────────────────────────────────────────

# HITL resolution schema — defined here where it's used, referenced in docs
from pydantic import BaseModel
from typing import Literal


class HITLItem(BaseModel):
    ipc_id: str
    status: Literal["approved", "rejected", "adjusted"]
    adjusted_to_cpu_mhz: int | None = None
    operator_note: str | None = None


class InducedRule(BaseModel):
    rule: Literal["min_cpu_mhz", "min_headroom_pct", "skip_factory", "skip_ipc", "prefer_action"]
    scope: dict
    reason: str


class HITLResolution(BaseModel):
    items: list[HITLItem]
    induced_rule: InducedRule | None = None


def hitl_node(state: GraphState) -> dict[str, Any]:
    """Pause for operator approval, then parse the resolution.

    Flow:
    1. Format pending_proposals as a readable message for the operator.
    2. Call interrupt() — graph pauses, Streamlit shows the message.
    3. On resume, operator_reply is available via the Command.
    4. Run one with_structured_output(HITLResolution) call to parse it.
    5. Return updated state: last_hitl_resolution, cleared pending_proposals.

    why: interrupt() is placed here — not in the supervisor — because the
    HITL node is the single gate for all proposal approvals. This keeps
    the approval logic co-located with the resolution parsing.
    """
    proposals: list[Proposal] = state.get("pending_proposals", [])

    if not proposals:
        logger.warning("HITL node reached with no pending proposals — skipping")
        return {"next_agent": "end"}

    # ── Step 1: Format proposals for the operator ─────────────────────────
    proposal_lines = []
    for i, p in enumerate(proposals, 1):
        action = p.get("action", "downsize")
        ipc_id = p.get("ipc_id", "?")
        factory = p.get("factory", "?")
        from_mhz = p.get("from_cpu_mhz", "?")
        to_mhz = p.get("to_cpu_mhz", "N/A")
        reason = p.get("reason", "")
        headroom = p.get("headroom_pct_at_target")
        headroom_str = f" (headroom at target: {headroom:.1%})" if headroom is not None else ""

        proposal_lines.append(
            f"{i}. **{ipc_id}** (Factory {factory}) — {action.upper()}: "
            f"{from_mhz} MHz → {to_mhz} MHz{headroom_str}\n   {reason}"
        )

    proposal_text = "\n".join(proposal_lines)
    hitl_message = (
        f"I have {len(proposals)} right-sizing proposal(s) for your review:\n\n"
        f"{proposal_text}\n\n"
        "Please reply with your decision, for example:\n"
        "• 'approve all' or 'approve 1, 3; reject 2'\n"
        "• 'adjust IPC-X to 4400 MHz'\n"
        "• 'never go below 2400 MHz' (this will save a preference rule)"
    )

    # ── Step 2: interrupt() — graph pauses here ───────────────────────────
    # why: interrupt() is the LangGraph primitive for human-in-the-loop;
    # the payload is surfaced to the frontend via the streamed state.
    operator_reply: str = interrupt(
        {
            "proposals": proposals,
            "message": hitl_message,
            "ipc_ids": [p.get("ipc_id") for p in proposals],
        }
    )

    # ── Step 3–4: Parse operator reply with structured output ─────────────
    llm = get_llm("fast")
    parse_llm = llm.with_structured_output(HITLResolution)

    ipc_list = ", ".join(p.get("ipc_id", "?") for p in proposals)
    parse_prompt = (
        f"The operator was shown these proposals: {ipc_list}.\n\n"
        f"Their reply: {operator_reply!r}\n\n"
        "Parse this into a HITLResolution. "
        "For each IPC mentioned, determine status (approved/rejected/adjusted) and "
        "any adjustment value. "
        "If the reply implies a durable rule (e.g. 'never below 2400 MHz', "
        "'skip factory 5'), extract it as induced_rule using the closed taxonomy: "
        "min_cpu_mhz, min_headroom_pct, skip_factory, skip_ipc, prefer_action. "
        "If no clear rule is stated, leave induced_rule as null. "
        "If the reply is ambiguous (e.g. 'approve all'), approve all listed IPCs."
    )

    try:
        resolution: HITLResolution = parse_llm.invoke(
            [HumanMessage(content=parse_prompt)]
        )
    except Exception as exc:
        logger.exception("HITLResolution parsing failed: %s", exc)
        # Fallback: approve all, no induced rule
        resolution = HITLResolution(
            items=[
                HITLItem(ipc_id=p.get("ipc_id", "?"), status="approved")
                for p in proposals
            ],
            induced_rule=None,
        )

    logger.info(
        "HITL resolved: %d items, induced_rule=%s",
        len(resolution.items),
        resolution.induced_rule,
    )

    # Build the assistant confirmation message
    confirm_lines = []
    for item in resolution.items:
        note = f" — {item.operator_note}" if item.operator_note else ""
        adj = f" (adjusted to {item.adjusted_to_cpu_mhz} MHz)" if item.adjusted_to_cpu_mhz else ""
        confirm_lines.append(f"• {item.ipc_id}: {item.status.upper()}{adj}{note}")

    rule_line = ""
    if resolution.induced_rule:
        rule_line = (
            f"\n\nPreference saved: **{resolution.induced_rule.rule}** "
            f"with scope {json.dumps(resolution.induced_rule.scope)} — "
            f"{resolution.induced_rule.reason}"
        )

    confirm_msg = (
        "Decisions recorded:\n" + "\n".join(confirm_lines) + rule_line
    )

    return {
        "messages": [AIMessage(content=confirm_msg)],
        "pending_proposals": [],
        "last_hitl_resolution": resolution.model_dump(),
        "next_agent": "memory",  # why: after HITL always persist via memory agent
    }
