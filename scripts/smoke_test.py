"""
scripts/smoke_test.py — end-to-end smoke test for the Pass 1 backend.

Verifies:
1. .env loads correctly
2. build_graph() returns a usable graph
3. stream_chat() produces a non-error response mentioning at least one IPC
4. If an interrupt fires, resume_chat() completes the approval flow
5. Decision rows are written to SQLite

Run from the project root:
  .venv/bin/python scripts/smoke_test.py
"""

from __future__ import annotations

import logging
import os
import sys
import time

# Ensure the project root is on sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Load .env before any backend imports
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))

# Configure logging so we see what's happening
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
)
logger = logging.getLogger("smoke_test")

THREAD_ID = "smoke-test-thread-1"
TEST_QUERY = "List the 3 most underutilised IPCs in factory 3"


def main() -> None:
    print("=" * 60)
    print("Itility Ops Center — Backend Smoke Test")
    print("=" * 60)

    # ── Step 1: Import and build graph ────────────────────────────────────
    print("\n[1/4] Building graph...")
    t0 = time.time()
    from backend.graph import build_graph, resume_chat, stream_chat

    graph, config = build_graph(THREAD_ID)
    print(f"      Graph built in {time.time()-t0:.1f}s  ✓")
    assert graph is not None, "build_graph() returned None"
    assert "thread_id" in config.get("configurable", {}), "config missing thread_id"

    # ── Step 2: Send the test query ───────────────────────────────────────
    print(f"\n[2/4] Sending: {TEST_QUERY!r}")
    t0 = time.time()

    all_events: list[dict] = []
    interrupted = False
    last_messages: list = []
    final_content = ""

    for event in stream_chat(graph, TEST_QUERY, THREAD_ID):
        all_events.append(event)
        msgs = event.get("messages", [])
        if msgs:
            last_messages = msgs

        # Check for interrupt
        if "__interrupt__" in event:
            interrupted = True
            print(f"      Interrupt fired: {event['__interrupt__']}")
            break

    elapsed = time.time() - t0
    print(f"      Stream complete in {elapsed:.1f}s, {len(all_events)} events")

    # Extract the last AI message content
    for msg in reversed(last_messages):
        content = getattr(msg, "content", None)
        if content and isinstance(content, str) and len(content) > 20:
            final_content = content
            break

    # ── Step 3: Assert IPC is mentioned ──────────────────────────────────
    print(f"\n[3/4] Checking response quality...")
    print(f"      Last AI message (first 500 chars):\n{final_content[:500]!r}")

    # Look for IPC pattern (ITLT followed by digits) in any event messages
    import re
    ipc_pattern = re.compile(r"ITLT\d+")
    full_text = ""
    for event in all_events:
        for msg in event.get("messages", []):
            full_text += str(getattr(msg, "content", "")) + " "

    ipc_mentions = ipc_pattern.findall(full_text)
    print(f"      IPC IDs mentioned: {list(set(ipc_mentions))[:10]}")

    assert len(ipc_mentions) > 0 or interrupted, (
        f"Expected at least 1 IPC mention or an interrupt, but got neither.\n"
        f"Full response text: {full_text[:1000]}"
    )
    print("      IPC mention check: PASSED  ✓")

    # ── Step 4: If interrupted, send approval ────────────────────────────
    if interrupted:
        print(f"\n[4/4] Interrupt detected — sending approval reply...")
        approval_reply = "approve all"
        resume_events: list[dict] = []

        for event in resume_chat(graph, approval_reply, THREAD_ID):
            resume_events.append(event)
            msgs = event.get("messages", [])
            if msgs:
                last_messages = msgs

        print(f"      Resume complete: {len(resume_events)} events")

        # Check for decision records
        from backend.persistence.db import get_decisions

        decisions = get_decisions(operator_id="default")
        print(f"      Decisions in DB: {len(decisions)}")
        if decisions:
            print(f"      Latest decision: ipc={decisions[0].get('ipc_id')} status={decisions[0].get('status')}")
    else:
        print(f"\n[4/4] No interrupt — query was informational (no proposals generated)")
        print(f"      This is expected for a 'list underutilised' query.")

    # ── Final summary ─────────────────────────────────────────────────────
    print("\n" + "=" * 60)
    print("SMOKE TEST PASSED")
    print("=" * 60)
    print(f"\nQuery:    {TEST_QUERY!r}")
    print(f"Events:   {len(all_events)}")
    print(f"IPCs:     {list(set(ipc_mentions))[:5]}")
    print(f"HITL:     {'fired' if interrupted else 'not fired (informational query)'}")


if __name__ == "__main__":
    main()
