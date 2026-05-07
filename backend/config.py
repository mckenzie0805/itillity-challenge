"""
backend/config.py — centralised configuration loaded once from .env.

All other modules import from here. Never reference os.environ directly
except in this file (and llm.py which reads secrets directly for AzureChatOpenAI).
"""

import os
from pathlib import Path

from dotenv import load_dotenv

# Load .env from the project root (two levels up from this file when running
# scripts, or from cwd when Streamlit runs from the project root).
_project_root = Path(__file__).parent.parent
_env_path = _project_root / ".env"
load_dotenv(dotenv_path=_env_path, override=False)


# ── Paths ──────────────────────────────────────────────────────────────────
DATA_CSV_PATH: str = os.environ.get("DATA_CSV_PATH", str(_project_root / "data" / "ipc_data.csv"))
SQLITE_PATH: str = os.environ.get("SQLITE_PATH", str(_project_root / "data" / "operations.db"))
LANGGRAPH_STATE_PATH: str = os.environ.get(
    "LANGGRAPH_STATE_PATH", str(_project_root / "data" / "langgraph_state.db")
)

# ── Operator / session defaults ───────────────────────────────────────────
OPERATOR_ID: str = os.environ.get("OPERATOR_ID", "default")

# ── Langfuse ──────────────────────────────────────────────────────────────
LANGFUSE_ENABLED: bool = os.environ.get("LANGFUSE_ENABLED", "false").lower() == "true"
LANGFUSE_PUBLIC_KEY: str = os.environ.get("LANGFUSE_PUBLIC_KEY", "")
LANGFUSE_SECRET_KEY: str = os.environ.get("LANGFUSE_SECRET_KEY", "")
LANGFUSE_HOST: str = os.environ.get("LANGFUSE_HOST", "https://cloud.langfuse.com")
