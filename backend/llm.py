"""
backend/llm.py — single source of truth for the AzureChatOpenAI factory.

All agents call get_llm(role) — never instantiate AzureChatOpenAI elsewhere.
lru_cache(maxsize=4) ensures we don't create a new HTTP client per call.

Roles:
  "primary"  → Supervisor, Recommender (higher-stakes reasoning)
  "fast"     → Analyst, Memory, HITL parser
Today both resolve to the same Itility deployment (one deployment per group).
The role parameter is preserved so we can split deployments later without
touching any call site.
"""

import os
from functools import lru_cache

from langchain_openai import AzureChatOpenAI

# why: ensure .env is loaded before the factory runs even when imported directly
from backend.config import (  # noqa: F401 — side-effect: loads .env
    DATA_CSV_PATH,
)


@lru_cache(maxsize=4)
def get_llm(role: str = "primary", temperature: float = 0.1) -> AzureChatOpenAI:
    """Return a cached AzureChatOpenAI instance for the given role.

    role ∈ {"primary", "fast"}.  Both map to the same Itility deployment today;
    the AZURE_OPENAI_DEPLOYMENT_PRIMARY / _FAST env vars allow splitting later.
    """
    # why: fall back to the generic deployment if the role-specific var is absent
    deployment_env = (
        "AZURE_OPENAI_DEPLOYMENT_FAST"
        if role == "fast"
        else "AZURE_OPENAI_DEPLOYMENT_PRIMARY"
    )
    return AzureChatOpenAI(
        azure_deployment=os.environ.get(deployment_env, os.environ["AZURE_OPENAI_DEPLOYMENT"]),
        azure_endpoint=os.environ["AZURE_OPENAI_ENDPOINT"],
        api_version=os.environ["AZURE_OPENAI_API_VERSION"],
        api_key=os.environ["AZURE_OPENAI_API_KEY"],  # type: ignore[arg-type]
        temperature=temperature,
    )
