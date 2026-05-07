"""
backend/observability.py — Langfuse Cloud integration.

Langfuse 4.5 pattern:
- Initialize the Langfuse singleton once at module import (with creds + host).
- The LangChain CallbackHandler() takes no args — it pulls config from the
  singleton automatically.

Returns None when tracing is disabled or keys are absent — all call sites
must handle None gracefully (pass `callbacks=[h] if h else []`).
"""

from __future__ import annotations

import logging
from typing import Optional

from backend.config import (
    LANGFUSE_ENABLED,
    LANGFUSE_HOST,
    LANGFUSE_PUBLIC_KEY,
    LANGFUSE_SECRET_KEY,
)

logger = logging.getLogger(__name__)

# why: initialize the Langfuse singleton at import time so the CallbackHandler
# instances picked up later don't need creds passed in. Langfuse 4.x looks up
# the singleton by `get_client()` from inside CallbackHandler.
_langfuse_initialized = False


def _init_langfuse() -> bool:
    """Initialize the Langfuse singleton once. Idempotent."""
    global _langfuse_initialized
    if _langfuse_initialized:
        return True
    if not LANGFUSE_ENABLED:
        return False
    if not LANGFUSE_PUBLIC_KEY or not LANGFUSE_SECRET_KEY:
        logger.warning("Langfuse: keys missing, tracing disabled")
        return False

    try:
        from langfuse import Langfuse

        Langfuse(
            public_key=LANGFUSE_PUBLIC_KEY,
            secret_key=LANGFUSE_SECRET_KEY,
            host=LANGFUSE_HOST,
        )
        _langfuse_initialized = True
        logger.info("Langfuse Cloud initialized: host=%s", LANGFUSE_HOST)
        return True
    except Exception as e:  # never let observability crash the main path
        logger.warning("Langfuse init failed (%s); tracing disabled", e)
        return False


def get_callback_handler(
    session_id: str | None = None,
    user_id: str | None = None,
    trace_name: str | None = None,
) -> Optional[object]:
    """Return a configured Langfuse CallbackHandler, or None if disabled.

    The session_id / user_id / trace_name parameters are ignored at handler
    creation in Langfuse 4.x but the callsite signature is preserved so we
    don't break callers — these can be set on the trace via metadata.
    """
    if not _init_langfuse():
        return None

    try:
        from langfuse.langchain import CallbackHandler

        return CallbackHandler()
    except Exception as e:
        logger.warning("Langfuse handler creation failed (%s)", e)
        return None


def flush_langfuse() -> None:
    """Force flush any buffered events. Call at process shutdown."""
    if not _langfuse_initialized:
        return
    try:
        from langfuse import get_client

        get_client().flush()
    except Exception:
        pass
