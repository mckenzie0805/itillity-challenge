"""
backend/tools/memory_tools.py — Memory / Learning agent tools.

Four tools for reading and writing long-term memory:
  recall_operator_preferences — load active rules before the Recommender runs
  recall_decisions             — load decision history for context
  record_decision              — write a HITL outcome to SQLite
  upsert_preference            — write a durable preference rule (closed taxonomy)

All tools follow the standard error contract.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from langchain_core.tools import tool

from backend.config import OPERATOR_ID
from backend.persistence.db import (
    get_decisions,
    get_preferences,
    insert_decision,
    upsert_preference as db_upsert_preference,
)

logger = logging.getLogger(__name__)

# Closed taxonomy — the only rule strings the system understands.
# Defined here for tool-level validation; db.py enforces the same set.
_ALLOWED_RULES = frozenset(
    ["min_cpu_mhz", "min_headroom_pct", "skip_factory", "skip_ipc", "prefer_action"]
)


@tool
def recall_operator_preferences(operator_id: str = "default") -> dict[str, Any]:
    """Retrieve all active preference rules for an operator.

    Called BEFORE the Recommender so it can apply hard filters.

    Returns a list of preference dicts with: rule, scope, reason, ts.
    """
    try:
        prefs = get_preferences(operator_id)
        return {
            "ok": True,
            "data": {
                "operator_id": operator_id,
                "preferences": prefs,
                "count": len(prefs),
            },
        }
    except Exception as exc:
        logger.exception("recall_operator_preferences failed")
        return {
            "ok": False,
            "error": str(exc),
            "hint": "Check that operations.db is accessible.",
        }


@tool
def recall_decisions(
    ipc_id: str | None = None,
    operator_id: str = "default",
    since_days: int | None = None,
) -> dict[str, Any]:
    """Retrieve decision history for context.

    Args:
        ipc_id:      filter to a specific IPC (None = all)
        operator_id: defaults to "default"
        since_days:  only return decisions from the last N days (None = all)
    """
    try:
        decisions = get_decisions(
            ipc_id=ipc_id, operator_id=operator_id, since_days=since_days
        )
        return {"ok": True, "data": {"decisions": decisions, "count": len(decisions)}}
    except Exception as exc:
        logger.exception("recall_decisions failed")
        return {
            "ok": False,
            "error": str(exc),
            "hint": "Check operations.db. Try since_days=30 to limit scope.",
        }


@tool
def record_decision(
    thread_id: str,
    ipc_id: str,
    proposed_action: dict[str, Any],
    status: Literal["approved", "rejected", "adjusted"],
    operator_id: str = "default",
    operator_note: str | None = None,
) -> dict[str, Any]:
    """Record an operator decision for one IPC.

    Args:
        thread_id:       LangGraph thread (session) identifier
        ipc_id:          IPC identifier
        proposed_action: dict with keys: type, from_mhz, to_mhz
        status:          "approved" | "rejected" | "adjusted"
        operator_id:     defaults to "default"
        operator_note:   free-text note from the operator

    why: log fact of decision, not the contents of operator_note, to
    comply with the GDPR principle of data minimisation in observability.
    """
    try:
        valid_statuses = {"approved", "rejected", "adjusted"}
        if status not in valid_statuses:
            return {
                "ok": False,
                "error": f"Invalid status {status!r}. Must be one of {sorted(valid_statuses)}.",
                "hint": "Use 'approved', 'rejected', or 'adjusted'.",
            }

        rowid = insert_decision(
            thread_id=thread_id,
            operator_id=operator_id,
            ipc_id=ipc_id,
            proposed_action=proposed_action,
            status=status,
            operator_note=operator_note,
        )
        return {
            "ok": True,
            "data": {"rowid": rowid, "ipc_id": ipc_id, "status": status},
        }
    except Exception as exc:
        logger.exception("record_decision failed for %s", ipc_id)
        return {
            "ok": False,
            "error": str(exc),
            "hint": "Verify thread_id, ipc_id, and status are correct types.",
        }


@tool
def upsert_preference(
    rule: str,
    scope: dict[str, Any],
    reason: str,
    operator_id: str = "default",
) -> dict[str, Any]:
    """Insert or update a durable operator preference rule.

    Only the closed taxonomy is accepted:
      min_cpu_mhz      → scope: {"value": 2400}
      min_headroom_pct → scope: {"value": 25}
      skip_factory     → scope: {"factory": 5}
      skip_ipc         → scope: {"ipc_id": "ITLT4301"}
      prefer_action    → scope: {"action": "monitor", "if_util_lt": 0.05}

    why: closed taxonomy prevents free-form strings from breaking the
    Recommender's filter logic — the loop stays closed and auditable.
    """
    try:
        if rule not in _ALLOWED_RULES:
            return {
                "ok": False,
                "error": f"Unknown rule {rule!r}. Allowed: {sorted(_ALLOWED_RULES)}.",
                "hint": (
                    "Map the operator's intent to one of: "
                    "min_cpu_mhz, min_headroom_pct, skip_factory, skip_ipc, prefer_action."
                ),
            }

        db_upsert_preference(
            operator_id=operator_id,
            rule=rule,
            scope=scope,
            reason=reason,
        )
        return {
            "ok": True,
            "data": {
                "rule": rule,
                "scope": scope,
                "reason": reason,
                "operator_id": operator_id,
            },
        }
    except Exception as exc:
        logger.exception("upsert_preference failed: rule=%s scope=%s", rule, scope)
        return {
            "ok": False,
            "error": str(exc),
            "hint": "Check rule is in the closed taxonomy and scope is a valid dict.",
        }
