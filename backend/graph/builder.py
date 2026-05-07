"""
backend/graph/builder.py — compile the LangGraph StateGraph.

Topology:
  START → supervisor → {analyst, recommender, memory, hitl, END}
  analyst   → supervisor (loop back for next routing decision)
  recommender → supervisor
  memory    → supervisor
  hitl      → supervisor (after interrupt+resume)

The graph uses SqliteSaver for persistence, so conversations survive
backend restarts. Each Streamlit session uses a unique thread_id as
the checkpoint key.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph

from backend.config import LANGGRAPH_STATE_PATH
from backend.graph.nodes import (
    analyst_node,
    hitl_node,
    memory_node,
    recommender_node,
    supervisor_node,
)
from backend.graph.state import GraphState

logger = logging.getLogger(__name__)


def _get_next(state: GraphState) -> str:
    """Conditional edge: read next_agent from state and route accordingly.

    why: the supervisor writes next_agent; the conditional edge reads it.
    This separates routing logic (in the supervisor) from graph topology.
    """
    next_agent = state.get("next_agent", "end")
    if next_agent == "end" or next_agent is None:
        return END
    return next_agent  # type: ignore[return-value]


def build_graph(thread_id: str) -> tuple[object, dict]:
    """Build, compile, and return the LangGraph graph + config dict.

    Args:
        thread_id: unique conversation ID (set per Streamlit session)

    Returns:
        (compiled_graph, config_dict)
        config_dict is {"configurable": {"thread_id": thread_id}}
        and must be passed to every graph.invoke() / graph.stream() call.

    why: returning the config alongside the graph simplifies call sites —
    the frontend never needs to construct the config dict manually.
    """
    # ── Ensure the DB directory exists ───────────────────────────────────
    db_path = Path(LANGGRAPH_STATE_PATH)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    # ── Build the state graph ─────────────────────────────────────────────
    graph = StateGraph(GraphState)

    # Register nodes
    graph.add_node("supervisor", supervisor_node)
    graph.add_node("analyst", analyst_node)
    graph.add_node("recommender", recommender_node)
    graph.add_node("memory", memory_node)
    graph.add_node("hitl", hitl_node)

    # Entry point
    graph.add_edge(START, "supervisor")

    # Supervisor → conditional routing
    graph.add_conditional_edges(
        "supervisor",
        _get_next,
        {
            "analyst": "analyst",
            "recommender": "recommender",
            "memory": "memory",
            "hitl": "hitl",
            END: END,
        },
    )

    # All specialist nodes loop back to supervisor for next routing decision
    graph.add_edge("analyst", "supervisor")
    graph.add_edge("recommender", "supervisor")
    graph.add_edge("memory", "supervisor")
    graph.add_edge("hitl", "supervisor")

    # ── Compile with SqliteSaver checkpointer ────────────────────────────
    # why: SqliteSaver (vs MemorySaver) survives backend restarts —
    # critical for HITL flows that may resume after a server restart.
    # We open the connection directly (not via from_conn_string context manager)
    # so it lives for the lifetime of the compiled graph, not just graph build.
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    checkpointer = SqliteSaver(conn)
    checkpointer.setup()  # create checkpoint tables if they don't exist
    compiled = graph.compile(checkpointer=checkpointer, interrupt_before=["hitl"])

    config: dict = {"configurable": {"thread_id": thread_id}}

    logger.info("Graph compiled for thread_id=%s", thread_id)
    return compiled, config
