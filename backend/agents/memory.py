"""
backend/agents/memory.py — Memory / Learning agent.

Two modes (controlled by state):
  RECALL  — runs before Recommender, loads active_preferences into state
  PERSIST — runs after HITL resolves, records decisions + induces preference rules

Implementation note: instead of an LLM-driven tool loop we go DIRECT to the DB
helpers for reliability — Memory ops are deterministic, no reasoning needed.
We still emit a single AI summary message so it shows up in the trace tree.

why: the brief specifically asks for memory to "remember and adapt"; making
this a thin deterministic wrapper means the closed loop never silently
drops a decision because an LLM agent fumbled a tool call.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.messages import AIMessage

from backend.graph.state import GraphState
from backend.persistence.db import (
    get_decisions,
    get_preferences,
    insert_decision,
    upsert_preference as upsert_preference_row,
)

logger = logging.getLogger(__name__)


def run_memory_recall(state: GraphState) -> dict[str, Any]:
    """RECALL mode — load active preferences and recent decisions into state."""
    operator_id = state.get("operator_id", "default")

    prefs = get_preferences(operator_id)
    recent = get_decisions(operator_id=operator_id, since_days=14)

    if prefs:
        summary = (
            f"Loaded **{len(prefs)} preference(s)** and **{len(recent)} recent decision(s)** "
            f"for operator {operator_id!r}."
        )
        for p in prefs:
            summary += f"\n  • {p.get('rule')} = {p.get('scope')}"
    else:
        summary = (
            f"No active preferences for operator {operator_id!r}. "
            f"Found {len(recent)} recent decision(s)."
        )

    logger.info("Memory recall: prefs=%d decisions=%d operator=%s",
                len(prefs), len(recent), operator_id)

    return {
        "messages": [AIMessage(content=summary, name="memory")],
        "active_preferences": prefs,
    }


def run_memory_persist(state: GraphState) -> dict[str, Any]:
    """PERSIST mode — write decisions and induced preferences from HITL resolution."""
    resolution = state.get("last_hitl_resolution") or {}
    items = resolution.get("items", [])
    induced = resolution.get("induced_rule")

    thread_id = state.get("thread_id", "unknown")
    operator_id = state.get("operator_id", "default")

    proposals = state.get("pending_proposals", [])
    proposals_by_id = {p.get("ipc_id"): p for p in proposals}

    written_decisions = 0
    for item in items:
        ipc_id = item.get("ipc_id")
        if not ipc_id:
            continue
        proposal_action = proposals_by_id.get(ipc_id, {})
        action_payload = {
            "type": proposal_action.get("action", "downsize"),
            "from_mhz": proposal_action.get("from_cpu_mhz"),
            "to_mhz": item.get("adjusted_to_cpu_mhz") or proposal_action.get("to_cpu_mhz"),
        }
        try:
            insert_decision(
                thread_id=thread_id,
                operator_id=operator_id,
                ipc_id=ipc_id,
                proposed_action=action_payload,
                status=item.get("status", "approved"),
                operator_note=item.get("operator_note"),
            )
            written_decisions += 1
        except Exception as exc:
            logger.exception("insert_decision failed for %s: %s", ipc_id, exc)

    rule_msg = ""
    if induced and induced.get("rule"):
        try:
            upsert_preference as upsert_preference_row(
                operator_id=operator_id,
                rule=induced["rule"],
                scope=induced.get("scope") or {},
                reason=induced.get("reason") or "",
            )
            rule_msg = (
                f"\nPreference saved: **{induced['rule']}** "
                f"(scope={json.dumps(induced.get('scope') or {})}) — "
                f"{induced.get('reason') or ''}"
            )
        except Exception as exc:
            logger.exception("upsert_preference failed: %s", exc)

    summary = f"Persisted {written_decisions} decision(s) for operator {operator_id!r}.{rule_msg}"
    logger.info("Memory persist: %d decisions, induced_rule=%s", written_decisions, bool(induced))

    return {
        "messages": [AIMessage(content=summary, name="memory")],
        "last_hitl_resolution": None,
    }
