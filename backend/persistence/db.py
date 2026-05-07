"""
backend/persistence/db.py — SQLite helpers for long-term memory.

Provides:
- migrate()             idempotent schema creation
- get_conn()            returns a sqlite3 connection to SQLITE_PATH
- insert_decision()     write an operator decision
- get_decisions()       query decision history
- upsert_preference()   insert or replace a closed-taxonomy preference rule
- get_preferences()     read active preferences for an operator
- insert_snapshot()     write a fleet snapshot
"""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

from backend.config import SQLITE_PATH

logger = logging.getLogger(__name__)

_SCHEMA_PATH = Path(__file__).parent / "schema.sql"


def get_conn() -> sqlite3.Connection:
    """Return a sqlite3 connection to the operations database.

    isolation_level=None → autocommit mode so callers don't need to
    manage transactions for simple single-statement ops.
    check_same_thread=False is safe here because we serialize access
    through the single LangGraph event loop.
    """
    db_path = Path(SQLITE_PATH)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def migrate() -> None:
    """Idempotently create all tables from schema.sql.

    Safe to call on every startup — CREATE TABLE IF NOT EXISTS handles
    the case where tables already exist.
    """
    schema = _SCHEMA_PATH.read_text()
    conn = get_conn()
    try:
        # Split on ';' and execute each statement separately because sqlite3
        # executescript() doesn't mix well with WAL pragma.
        for statement in schema.split(";"):
            stmt = statement.strip()
            if stmt:
                conn.execute(stmt)
        logger.info("DB migration complete: %s", SQLITE_PATH)
    finally:
        conn.close()


# ── Decisions ─────────────────────────────────────────────────────────────

def insert_decision(
    thread_id: str,
    operator_id: str,
    ipc_id: str,
    proposed_action: dict[str, Any],
    status: str,
    operator_note: str | None = None,
) -> int:
    """Insert a decision row and return its rowid."""
    conn = get_conn()
    try:
        cur = conn.execute(
            """
            INSERT INTO decisions (thread_id, operator_id, ipc_id, proposed_action, status, operator_note)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                thread_id,
                operator_id,
                ipc_id,
                json.dumps(proposed_action),
                status,
                operator_note,
            ),
        )
        # why: log fact of access to operator data, not the operator note itself
        logger.info(
            "Decision recorded: ipc=%s status=%s thread=%s",
            ipc_id,
            status,
            thread_id,
        )
        return cur.lastrowid or 0
    finally:
        conn.close()


def get_decisions(
    ipc_id: str | None = None,
    operator_id: str = "default",
    since_days: int | None = None,
) -> list[dict[str, Any]]:
    """Return decision rows as dicts, optionally filtered."""
    conn = get_conn()
    try:
        parts = ["SELECT * FROM decisions WHERE operator_id = ?"]
        params: list[Any] = [operator_id]
        if ipc_id:
            parts.append("AND ipc_id = ?")
            params.append(ipc_id)
        if since_days is not None:
            parts.append("AND ts >= datetime('now', ?)")
            params.append(f"-{since_days} days")
        parts.append("ORDER BY ts DESC")
        rows = conn.execute(" ".join(parts), params).fetchall()
        result = []
        for row in rows:
            d = dict(row)
            try:
                d["proposed_action"] = json.loads(d["proposed_action"])
            except (json.JSONDecodeError, TypeError):
                pass
            result.append(d)
        return result
    finally:
        conn.close()


# ── Preferences ───────────────────────────────────────────────────────────

_ALLOWED_RULES = frozenset(
    ["min_cpu_mhz", "min_headroom_pct", "skip_factory", "skip_ipc", "prefer_action"]
)


def upsert_preference(
    operator_id: str,
    rule: str,
    scope: dict[str, Any],
    reason: str | None = None,
) -> None:
    """Insert or replace a preference rule for an operator.

    Only the five closed-taxonomy rule types are accepted; raises ValueError
    for unknown rules so callers discover bugs immediately.

    why: closed taxonomy prevents free-form strings from drifting into the
    preference store and breaking the Recommender's filter logic.
    """
    if rule not in _ALLOWED_RULES:
        raise ValueError(
            f"Unknown preference rule {rule!r}. Allowed: {sorted(_ALLOWED_RULES)}"
        )
    scope_json = json.dumps(scope, sort_keys=True)
    conn = get_conn()
    try:
        conn.execute(
            """
            INSERT INTO preferences (operator_id, rule, scope, reason)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(operator_id, rule, scope) DO UPDATE SET
                reason = excluded.reason,
                ts     = CURRENT_TIMESTAMP
            """,
            (operator_id, rule, scope_json, reason),
        )
        logger.info(
            "Preference upserted: operator=%s rule=%s scope=%s",
            operator_id,
            rule,
            scope_json,
        )
    finally:
        conn.close()


def get_preferences(operator_id: str = "default") -> list[dict[str, Any]]:
    """Return all active preferences for an operator."""
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM preferences WHERE operator_id = ? ORDER BY ts DESC",
            (operator_id,),
        ).fetchall()
        result = []
        for row in rows:
            d = dict(row)
            try:
                d["scope"] = json.loads(d["scope"])
            except (json.JSONDecodeError, TypeError):
                pass
            result.append(d)
        return result
    finally:
        conn.close()


# ── Fleet snapshots ───────────────────────────────────────────────────────

def insert_snapshot(payload: dict[str, Any]) -> int:
    """Store a fleet snapshot and return its rowid."""
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO fleet_snapshots (payload) VALUES (?)",
            (json.dumps(payload),),
        )
        return cur.lastrowid or 0
    finally:
        conn.close()
