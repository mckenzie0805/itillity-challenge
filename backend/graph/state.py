"""
backend/graph/state.py — LangGraph GraphState TypedDict.

Implement verbatim from PLAN-FINAL §4. Any change to this file must be
reviewed against all graph nodes and the frontend hand-off contract.
"""

from __future__ import annotations

from typing import Annotated, Literal, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


class Proposal(TypedDict):
    """A single right-sizing recommendation produced by the Recommender."""

    ipc_id: str
    factory: int
    action: Literal["downsize", "replace", "consolidate", "monitor"]
    from_cpu_mhz: int
    to_cpu_mhz: int | None
    reason: str
    headroom_pct_at_target: float | None  # peak util at the new spec, e.g. 0.62


class GraphState(TypedDict):
    """Full conversation + agent state carried across graph nodes.

    messages: append-only via add_messages — the entire conversation history.
    All other fields are overwrite-on-assign.
    """

    messages: Annotated[list[AnyMessage], add_messages]
    operator_id: str                      # "default" unless multi-user is added
    thread_id: str                        # set by Streamlit per session
    active_preferences: list[dict]        # populated by Memory before Recommender
    pending_proposals: list[Proposal]     # set by Recommender, drained by HITL
    last_hitl_resolution: dict | None     # {items: [...], induced_rule: ...}
    fleet_snapshot_cached: bool           # True after first load_fleet_snapshot() call
    # why: next_agent drives the supervisor's routing decision;
    # "end" means compose a final reply, not terminate the graph.
    next_agent: Literal["analyst", "recommender", "memory", "hitl", "end"] | None
