"""
backend/graph/__init__.py — public interface for the frontend.

Exports exactly three functions that the Streamlit frontend imports:
  build_graph(thread_id)                   → (compiled_graph, config_dict)
  stream_chat(graph, user_text, thread_id) → generator yielding events
  resume_chat(graph, user_text, thread_id) → generator yielding events after interrupt

These are the only symbols the frontend needs. All internals stay private.
Contract is frozen — the partner builds Streamlit against this exact interface.
"""

from __future__ import annotations

import logging
from typing import Any, Generator

from langchain_core.messages import HumanMessage
from langgraph.types import Command

from backend.config import OPERATOR_ID
from backend.graph.builder import build_graph as _build_graph
from backend.graph.state import GraphState
from backend.observability import get_callback_handler
from backend.persistence.db import migrate

logger = logging.getLogger(__name__)

# Run migration on import so the DB is ready before any tool call
migrate()


def build_graph(thread_id: str) -> tuple[object, dict]:
    """Build the LangGraph graph and return (compiled_graph, config_dict).

    Must be called once per session. The returned graph and config are
    passed to stream_chat and resume_chat for every subsequent turn.

    Args:
        thread_id: unique per-session identifier (e.g. str(uuid4()))
    """
    return _build_graph(thread_id)


def stream_chat(
    graph: object,
    user_text: str,
    thread_id: str,
) -> Generator[dict[str, Any], None, None]:
    """Send a user message and stream graph events.

    Yields dicts. The frontend should look for:
      - event["messages"]: list of messages with .content for display
      - "__interrupt__" key in event: means HITL node fired, show proposal
        and call resume_chat() with the operator's reply.

    Args:
        graph:      compiled graph from build_graph()
        user_text:  operator's input text
        thread_id:  same thread_id used in build_graph()
    """
    config = {"configurable": {"thread_id": thread_id}}

    # Attach Langfuse callback if configured
    cb = get_callback_handler(
        session_id=thread_id,
        user_id=OPERATOR_ID,
        trace_name="stream_chat",
    )
    if cb:
        config["callbacks"] = [cb]  # type: ignore[assignment]

    initial_state: dict[str, Any] = {
        "messages": [HumanMessage(content=user_text)],
        "operator_id": OPERATOR_ID,
        "thread_id": thread_id,
        "active_preferences": [],
        "pending_proposals": [],
        "last_hitl_resolution": None,
        "fleet_snapshot_cached": False,
        "next_agent": None,
    }

    logger.info("stream_chat: thread=%s message_len=%d", thread_id, len(user_text))

    for event in graph.stream(initial_state, config, stream_mode="values"):  # type: ignore[union-attr]
        yield event


def resume_chat(
    graph: object,
    user_text: str,
    thread_id: str,
) -> Generator[dict[str, Any], None, None]:
    """Resume an interrupted graph with the operator's reply.

    Called when the frontend detects an interrupt and the operator has
    typed their approval/rejection/adjustment reply.

    Args:
        graph:      compiled graph from build_graph() — same instance
        user_text:  operator's reply (e.g. "approve 1, reject 2, never below 2400 MHz")
        thread_id:  same thread_id
    """
    config = {"configurable": {"thread_id": thread_id}}

    cb = get_callback_handler(
        session_id=thread_id,
        user_id=OPERATOR_ID,
        trace_name="resume_chat",
    )
    if cb:
        config["callbacks"] = [cb]  # type: ignore[assignment]

    logger.info("resume_chat: thread=%s reply_len=%d", thread_id, len(user_text))

    # why: Command(resume=value) feeds the operator reply back to the
    # interrupt() call inside hitl_node. This is the LangGraph HITL resume primitive.
    for event in graph.stream(  # type: ignore[union-attr]
        Command(resume=user_text),
        config,
        stream_mode="values",
    ):
        yield event
