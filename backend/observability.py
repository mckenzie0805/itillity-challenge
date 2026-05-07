"""
backend/observability.py — Langfuse Cloud CallbackHandler factory.

Returns None when tracing is disabled or keys are absent — all call sites
must handle None gracefully (pass callbacks=[h] if h else []).

Langfuse 4.5 ships CallbackHandler at langfuse.langchain.CallbackHandler
(verified at import time).
"""

from __future__ import annotations

from typing import Optional

from backend.config import (
    LANGFUSE_ENABLED,
    LANGFUSE_HOST,
    LANGFUSE_PUBLIC_KEY,
    LANGFUSE_SECRET_KEY,
)


def get_callback_handler(
    session_id: str | None = None,
    user_id: str | None = None,
    trace_name: str | None = None,
) -> Optional[object]:  # returns CallbackHandler | None
    """Return a configured Langfuse CallbackHandler, or None if disabled.

    Parameters are surfaced in the Langfuse UI so reviewers can filter by
    thread/operator during the demo.

    why: returning None (not a no-op stub) forces call sites to be explicit —
    they must write `callbacks=[h] if h else []`, making the feature flag
    visible in code rather than silently swallowed.
    """
    if not LANGFUSE_ENABLED:
        return None
    if not LANGFUSE_PUBLIC_KEY or not LANGFUSE_SECRET_KEY:
        return None

    try:
        from langfuse.langchain import CallbackHandler  # type: ignore[import-untyped]

        kwargs: dict[str, str] = {
            "public_key": LANGFUSE_PUBLIC_KEY,
            "secret_key": LANGFUSE_SECRET_KEY,
            "host": LANGFUSE_HOST,
        }
        if session_id:
            kwargs["session_id"] = session_id
        if user_id:
            kwargs["user_id"] = user_id
        if trace_name:
            kwargs["trace_name"] = trace_name

        return CallbackHandler(**kwargs)

    except Exception:
        # Never let observability failures crash the main path.
        return None
