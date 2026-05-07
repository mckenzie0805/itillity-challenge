"""
backend/agents/supervisor.py — routing-only Supervisor agent.

No tools. Pure routing: given GraphState, returns the next_agent label.
Uses a structured-output call so the output is always a valid literal.

why: keeping the Supervisor tool-free is an explicit ADR 0002 constraint —
if a Langfuse trace ever shows the Supervisor calling a data tool, that is
a violation. The structured output schema enforces the routing decision is
the *only* output from this node.
"""

from __future__ import annotations

import logging

from langchain_core.messages import SystemMessage
from pydantic import BaseModel
from typing import Literal

from backend.graph.state import GraphState
from backend.llm import get_llm

logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = """You orchestrate a 3-agent team that helps an operator right-size a fleet of Industrial PCs (IPCs).

Your ONLY output is a routing decision — pick the next agent from the list below.
NEVER call tools yourself.

Routing rules (apply in order):
1. If pending_proposals is non-empty → "hitl"
2. If the last user message looks like a direct reply to pending proposals
   (approve / reject / adjust / yes / no) AND pending_proposals is non-empty → "hitl"
3. If last_hitl_resolution is set (proposals just resolved) → "memory" (to persist decisions)
4. If the user asks for recommendations, right-sizing, or "what should I do" →
   first "memory" (load prefs), then after memory returns → "analyst" (if no snapshot),
   then → "recommender"
5. If the user asks for analysis, anomalies, segmentation, "what should I look at" → "analyst"
6. If the user asks about saved preferences or decisions → "memory"
7. If the user is just chatting or the question is already answered → "end"

Dataset scope: data covers May–June 2021 only. Never reference "today" or "this week"."""

_ROUTING_PROMPT = """Given the current conversation and state, decide the next agent.

State summary:
- pending_proposals: {pending_count}
- last_hitl_resolution: {hitl_resolved}
- fleet_snapshot_cached: {snapshot_cached}
- active_preferences_count: {prefs_count}

User's last message: {last_message}

Return exactly one routing decision."""


class RoutingDecision(BaseModel):
    """Structured output for supervisor routing."""
    next_agent: Literal["analyst", "recommender", "memory", "hitl", "end"]
    reasoning: str  # one sentence — logged but not shown to user


def route(state: GraphState) -> dict:
    """Run the supervisor routing call and return state update.

    Returns {"next_agent": <str>} to update GraphState.
    """
    messages = state.get("messages", [])
    last_message = ""
    for m in reversed(messages):
        if hasattr(m, "type") and m.type == "human":
            last_message = str(m.content)
            break

    # Fast-path: if proposals are pending, go to HITL regardless of message
    # why: prevents the supervisor from re-routing when the user's reply is
    # actually an approval/rejection of the pending proposal.
    pending_count = len(state.get("pending_proposals", []))
    if pending_count > 0:
        logger.info("Supervisor fast-path: pending_proposals=%d → hitl", pending_count)
        return {"next_agent": "hitl"}

    llm = get_llm("primary")
    structured_llm = llm.with_structured_output(RoutingDecision)

    routing_content = _ROUTING_PROMPT.format(
        pending_count=pending_count,
        hitl_resolved=state.get("last_hitl_resolution") is not None,
        snapshot_cached=state.get("fleet_snapshot_cached", False),
        prefs_count=len(state.get("active_preferences", [])),
        last_message=last_message[:500],  # truncate for prompt safety
    )

    # why: only feed HumanMessages + plain AIMessages (no tool_calls / ToolMessages)
    # to the routing LLM. Mixing in orphan ToolMessages triggers
    # "messages with role 'tool' must be a response to a preceding 'tool_calls'"
    # from Azure OpenAI. The Supervisor only needs the conversational arc.
    history_for_routing = []
    for m in messages[-12:]:
        mtype = getattr(m, "type", None)
        if mtype == "human":
            history_for_routing.append(m)
        elif mtype == "ai" and not getattr(m, "tool_calls", None):
            history_for_routing.append(m)

    response: RoutingDecision = structured_llm.invoke(
        [
            SystemMessage(content=_SYSTEM_PROMPT),
            *history_for_routing[-6:],
            SystemMessage(content=routing_content),
        ]
    )

    logger.info(
        "Supervisor routed to %r — reasoning: %s",
        response.next_agent,
        response.reasoning,
    )
    return {"next_agent": response.next_agent}
