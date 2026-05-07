"""
backend/agents/memory.py — Memory / Learning agent.

Two modes (controlled by state):
  RECALL  — runs before Recommender, loads active_preferences into state
  PERSIST — runs after HITL resolves, records decisions + induces preference rules

Uses create_react_agent bound to the four memory tools.
"""

from __future__ import annotations

import logging
from typing import Any

from langchain.agents import create_agent

from backend.graph.state import GraphState
from backend.llm import get_llm
from backend.tools.memory_tools import (
    recall_decisions,
    recall_operator_preferences,
    record_decision,
    upsert_preference,
)

logger = logging.getLogger(__name__)

_RECALL_PROMPT = """You manage long-term memory across operator sessions.
MODE: RECALL — load the operator's active preferences and recent decisions.

Steps:
1. Call recall_operator_preferences(operator_id) to get active preference rules.
2. Optionally call recall_decisions(since_days=7) for recent decision context.
3. Return a concise summary — the Recommender reads this.

Do not make up preferences. If none exist, say "No active preferences found."."""

_PERSIST_PROMPT = """You manage long-term memory across operator sessions.
MODE: PERSIST — record decisions from the last HITL resolution.

You will receive the HITL resolution in the conversation. It contains:
- items: list of {ipc_id, status, adjusted_to_cpu_mhz, operator_note}
- induced_rule: optional {rule, scope, reason}

Steps:
1. For each item in the resolution, call record_decision() with thread_id, ipc_id,
   proposed_action, status, and operator_note.
2. If induced_rule is present AND rule is in the closed taxonomy
   (min_cpu_mhz, min_headroom_pct, skip_factory, skip_ipc, prefer_action):
   call upsert_preference() with the rule details.
   If induced_rule is absent or unclear, do NOT invent a rule.
3. Confirm what was persisted.

why: only induced rules from a HITLResolution are persisted — never invent
rules from a single approval. The closed taxonomy prevents rule drift."""

_MEMORY_TOOLS = [
    recall_operator_preferences,
    recall_decisions,
    record_decision,
    upsert_preference,
]


def build_memory_agent(mode: str = "recall") -> object:
    """Build and return the Memory agent for a given mode.

    mode ∈ {"recall", "persist"}
    why: two different system prompts drive radically different behaviour;
    building a fresh agent per invocation is lightweight (lru_cache on LLM).
    """
    llm = get_llm("fast")
    prompt = _RECALL_PROMPT if mode == "recall" else _PERSIST_PROMPT
    return create_agent(
        model=llm,
        tools=_MEMORY_TOOLS,
        system_prompt=prompt,
    )


def run_memory_recall(state: GraphState) -> dict[str, Any]:
    """Execute memory recall and inject active_preferences into state."""
    operator_id = state.get("operator_id", "default")
    agent = build_memory_agent("recall")

    result = agent.invoke(
        {
            "messages": [
                {
                    "role": "user",
                    "content": f"Load preferences for operator_id={operator_id!r}.",
                }
            ]
        }
    )

    # Extract preferences from tool call results
    from backend.persistence.db import get_preferences

    prefs = get_preferences(operator_id)
    logger.info("Memory recall: %d preferences loaded for operator %s", len(prefs), operator_id)

    return {
        "messages": result.get("messages", []),
        "active_preferences": prefs,
    }


def run_memory_persist(state: GraphState) -> dict[str, Any]:
    """Execute memory persist after HITL resolution."""
    resolution = state.get("last_hitl_resolution")
    if not resolution:
        logger.warning("Memory persist called but no last_hitl_resolution in state")
        return {}

    thread_id = state.get("thread_id", "unknown")
    operator_id = state.get("operator_id", "default")

    agent = build_memory_agent("persist")

    import json

    result = agent.invoke(
        {
            "messages": [
                {
                    "role": "user",
                    "content": (
                        f"Persist the following HITL resolution for "
                        f"thread_id={thread_id!r}, operator_id={operator_id!r}:\n"
                        f"{json.dumps(resolution, indent=2)}"
                    ),
                }
            ]
        }
    )

    logger.info(
        "Memory persist complete for thread=%s operator=%s", thread_id, operator_id
    )
    return {"messages": result.get("messages", []), "last_hitl_resolution": None}
