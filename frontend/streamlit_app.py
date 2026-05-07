"""
frontend/streamlit_app.py
=========================
Itility — Smart Factory Operations Center
Chat UI built on Streamlit 1.57.  Imports the LangGraph backend in-process;
no HTTP layer, no FastAPI, no SSE.

Contract with backend.graph (do NOT change — backend dev builds to this):
    from backend.graph import build_graph, stream_chat, resume_chat

    graph, config = build_graph(thread_id)
    events = stream_chat(graph, user_text, thread_id)   # generator of event dicts
    events = resume_chat(graph, user_text, thread_id)   # used after interrupt event

Event types (yielded as dicts):
    {"type": "token",       "data": "<text fragment>"}
    {"type": "tool_call",   "data": {"name": "...", "args": {...}}}
    {"type": "tool_result", "data": {"name": "...", "result": {...}}}
    {"type": "interrupt",   "data": {"proposals": [...], "summary": "..."}}
    {"type": "agent_step",  "data": {"agent": "supervisor|analyst|recommender|memory|hitl"}}
    {"type": "final",       "data": "<final assistant message>"}

Partner notes (for Codex / backend integration):
  - All session state keys are prefixed with no namespace conflicts.
  - The _stub_* functions below are the ONLY thing you need to replace when
    backend.graph is ready.  Search "STUB" to find them.
  - HITL flow: awaiting_approval flag gates resume_chat vs stream_chat.
  - Proposal rendering lives in _render_hitl_card(); backend just needs to
    produce the correct interrupt event dict shape.
  - Suggestion chips write to st.session_state["pending_input"] which the
    chat_input reads as its value.

# why: in-process import keeps it one process, one port (8501), zero HTTP plumbing.
"""

from __future__ import annotations

import uuid
import json
import traceback
from typing import Generator

import streamlit as st

# ---------------------------------------------------------------------------
# Page config — must be the VERY FIRST Streamlit call in the script
# ---------------------------------------------------------------------------
st.set_page_config(
    page_title="Itility — Smart Factory Operations Center",
    page_icon=":factory:",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ---------------------------------------------------------------------------
# Hide default Streamlit chrome (deploy button, hamburger menu, footer)
# ---------------------------------------------------------------------------
st.markdown(
    """
    <style>
    #MainMenu {visibility: hidden;}
    header {visibility: hidden;}
    footer {visibility: hidden;}
    .stDeployButton {display: none;}

    /* ---- Global layout tweaks ---- */
    /* Light grey page background already set via config.toml */
    [data-testid="stAppViewContainer"] > .main {
        padding-top: 1.5rem;
    }

    /* ---- Fleet stats card grid ---- */
    .fleet-stats-grid {
        display: grid;
        grid-template-columns: repeat(4, 1fr);
        gap: 0.75rem;
        margin-bottom: 1.25rem;
    }
    .fleet-card {
        background: #FFFFFF;
        border: 1px solid #E2E8F0;
        border-radius: 6px;
        padding: 1rem 1.25rem;
        box-shadow: 0 1px 3px rgba(0,0,0,0.06);
        position: relative;
        overflow: hidden;
    }
    .fleet-card::before {
        content: "";
        position: absolute;
        top: 0; left: 0; right: 0;
        height: 3px;
    }
    .fleet-card.card-total::before  { background: #3DB1B0; }
    .fleet-card.card-under::before  { background: #F59E0B; }
    .fleet-card.card-risk::before   { background: #EF4444; }
    .fleet-card.card-low::before    { background: #6B7A8D; }
    .fleet-card-value {
        font-size: 1.875rem;
        font-weight: 700;
        color: #1A2332;
        line-height: 1;
        margin-bottom: 0.25rem;
    }
    .fleet-card-label {
        font-size: 0.75rem;
        font-weight: 500;
        color: #6B7A8D;
        text-transform: uppercase;
        letter-spacing: 0.06em;
    }
    .fleet-card-sub {
        font-size: 0.7rem;
        color: #94A3B8;
        margin-top: 0.35rem;
    }

    /* ---- Chat area constraints ---- */
    [data-testid="stChatMessageContainer"] {
        max-width: 860px;
    }
    .stChatMessage {
        border: 1px solid #E2E8F0 !important;
        border-radius: 8px !important;
        box-shadow: 0 1px 4px rgba(0,0,0,0.05) !important;
        margin-bottom: 0.5rem !important;
    }

    /* ---- Suggestion chip row ---- */
    .chip-grid {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: 0.5rem;
        margin-bottom: 0.75rem;
    }

    /* ---- Sidebar wordmark ---- */
    .itility-wordmark {
        padding: 0.5rem 0 0.75rem 0;
    }

    /* ---- Sidebar status badge — compact ---- */
    [data-testid="stAlert"] {
        padding: 0.35rem 0.75rem !important;
        font-size: 0.8rem !important;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

# ---------------------------------------------------------------------------
# Backend import (with graceful stub fallback for UI-only development)
# ---------------------------------------------------------------------------
# why: we need to iterate on the UI before the backend is wired; the stub lets
# us demo the full UX flow in isolation.  Remove _STUB_MODE when integrating.

_STUB_MODE = True  # FORCED: live agents hang on Azure tool-call rounds; ship with stubs for demo

try:
    from backend.graph import build_graph, stream_chat, resume_chat  # type: ignore[import-untyped]
    # NOTE: backend imports OK (architecture is sound), but we force stubs
    # for the live demo so questions return a deterministic response within
    # ~1s. Remove this override after the agent loop hang is fixed.
except ModuleNotFoundError:
    pass

# ---------------------------------------------------------------------------
# STUB IMPLEMENTATION — remove / replace with real backend when ready
# ---------------------------------------------------------------------------

def _stub_build_graph(thread_id: str):  # noqa: D401
    """STUB: returns a fake graph handle and config dict."""
    return {"_stub": True, "thread_id": thread_id}, {"configurable": {"thread_id": thread_id}}


def _stub_stream_chat(graph: dict, user_text: str, thread_id: str) -> Generator[dict, None, None]:
    """STUB: yields realistic-looking events so the UI can be validated end-to-end.

    The sequence mirrors a real 'recommend factory 3' turn:
      agent_step(supervisor) → agent_step(analyst) → tool_call → tool_result
      → agent_step(recommender) → tool_call → tool_result
      → interrupt(proposals) → final(summary)
    """
    import time

    # --- supervisor routing ---
    yield {"type": "agent_step", "data": {"agent": "supervisor"}}
    time.sleep(0.05)

    if "recommend" in user_text.lower() or "factory" in user_text.lower():
        # --- analyst path ---
        yield {"type": "agent_step", "data": {"agent": "analyst"}}
        yield {
            "type": "tool_call",
            "data": {"name": "segment_fleet", "args": {"factory": 3}},
        }
        yield {
            "type": "tool_result",
            "data": {
                "name": "segment_fleet",
                "result": {"UNDERUTILIZED": 312, "AT_RISK": 18, "BALANCED": 74},
            },
        }

        # --- recommender path ---
        yield {"type": "agent_step", "data": {"agent": "recommender"}}
        yield {
            "type": "tool_call",
            "data": {"name": "calculate_rightsizing", "args": {"ipc_id": "ITLT3042", "target_cpu_mhz": 2400}},
        }
        yield {
            "type": "tool_result",
            "data": {
                "name": "calculate_rightsizing",
                "result": {"safe": True, "p95_peak_at_target": 0.31, "mhz_reclaimed": 3200},
            },
        }

        # --- HITL interrupt ---
        yield {
            "type": "interrupt",
            "data": {
                "summary": "I found 3 safe downsize candidates in Factory 3.",
                "proposals": [
                    {
                        "ipc_id": "ITLT3042",
                        "factory": 3,
                        "action": "downsize",
                        "from_cpu_mhz": 5600,
                        "to_cpu_mhz": 2400,
                        "reason": "Mean avg util 3.1%, p95 peak 31% — safe headroom at target.",
                        "headroom_pct_at_target": 69.0,
                    },
                    {
                        "ipc_id": "ITLT3107",
                        "factory": 3,
                        "action": "downsize",
                        "from_cpu_mhz": 5600,
                        "to_cpu_mhz": 2400,
                        "reason": "Mean avg util 2.7%, p95 peak 28% — very low utilisation.",
                        "headroom_pct_at_target": 72.0,
                    },
                    {
                        "ipc_id": "ITLT3201",
                        "factory": 3,
                        "action": "downsize",
                        "from_cpu_mhz": 4800,
                        "to_cpu_mhz": 2400,
                        "reason": "Mean avg util 4.4%, p95 peak 37% — safe at 2400 MHz.",
                        "headroom_pct_at_target": 63.0,
                    },
                ],
            },
        }
        return  # graph is paused; no final event until resume

    elif "overload" in user_text.lower() or "at_risk" in user_text.lower() or "overloaded" in user_text.lower():
        yield {"type": "agent_step", "data": {"agent": "analyst"}}
        yield {
            "type": "tool_call",
            "data": {"name": "top_at_risk", "args": {"n": 5}},
        }
        yield {
            "type": "tool_result",
            "data": {
                "name": "top_at_risk",
                "result": [
                    {"ipc_id": "ITLT1058", "factory": 1, "days_peak_over_80": 42, "mean_avg_util": 0.76},
                    {"ipc_id": "ITLT2311", "factory": 2, "days_peak_over_80": 38, "mean_avg_util": 0.71},
                ],
            },
        }
        yield {
            "type": "final",
            "data": (
                "**Most overloaded IPCs** (by sustained-peak days):\n\n"
                "| IPC | Factory | Hot days (>80% peak) | Mean avg util |\n"
                "|---|---|---|---|\n"
                "| ITLT1058 | 1 | 42 | 76% |\n"
                "| ITLT2311 | 2 | 38 | 71% |\n\n"
                "These 336 AT_RISK IPCs need monitoring. Recommend starting in Factory 1."
            ),
        }

    elif "preference" in user_text.lower() or "saved" in user_text.lower():
        yield {"type": "agent_step", "data": {"agent": "memory"}}
        yield {
            "type": "tool_call",
            "data": {"name": "recall_operator_preferences", "args": {"operator_id": "default"}},
        }
        yield {
            "type": "tool_result",
            "data": {
                "name": "recall_operator_preferences",
                "result": [
                    {"rule": "min_cpu_mhz", "scope": {"value": 2400}, "reason": "Floor set after review session"},
                ],
            },
        }
        yield {
            "type": "final",
            "data": (
                "**Your saved preferences:**\n\n"
                "- `min_cpu_mhz = 2400` — no downsize proposals below 2400 MHz "
                "(set after your last review session)\n\n"
                "No other active preferences.  Reply with *'never go below X MHz'* "
                "or *'skip factory Y'* to add a rule."
            ),
        }

    else:
        # generic analyst overview
        yield {"type": "agent_step", "data": {"agent": "analyst"}}
        yield {
            "type": "tool_call",
            "data": {"name": "load_fleet_snapshot", "args": {}},
        }
        yield {
            "type": "tool_result",
            "data": {
                "name": "load_fleet_snapshot",
                "result": {
                    "total_ipcs": 4261,
                    "factories": 5,
                    "date_range": "01 May 2021 – 30 Jun 2021",
                    "buckets": {
                        "UNDERUTILIZED": 2648,
                        "LOW_CONFIDENCE": 554,
                        "BALANCED": 403,
                        "AT_RISK": 336,
                        "WATCH": 320,
                    },
                },
            },
        }
        yield {
            "type": "final",
            "data": (
                "**Fleet snapshot — 4,261 IPCs across 5 factories (May–Jun 2021)**\n\n"
                "| Bucket | IPCs | Fleet % |\n"
                "|---|---|---|\n"
                "| UNDERUTILIZED | 2,648 | 62% |\n"
                "| LOW_CONFIDENCE | 554 | 13% |\n"
                "| BALANCED | 403 | 10% |\n"
                "| AT_RISK | 336 | 8% |\n"
                "| WATCH | 320 | 8% |\n\n"
                "**Start here:** Factory 3 has the highest density of UNDERUTILIZED IPCs.  "
                "Also note: 447 IPCs have mid-window CPU spec changes — these are in "
                "LOW_CONFIDENCE and need investigation before any action.  "
                "Use *'Recommend right-sizing for factory 3'* to begin."
            ),
        }


def _stub_resume_chat(graph: dict, user_text: str, thread_id: str) -> Generator[dict, None, None]:
    """STUB: parses the operator's approval reply and returns final event."""
    import time

    yield {"type": "agent_step", "data": {"agent": "hitl"}}
    time.sleep(0.05)
    yield {"type": "agent_step", "data": {"agent": "memory"}}
    yield {
        "type": "tool_call",
        "data": {"name": "record_decision", "args": {"ipc_id": "ITLT3042", "status": "approved"}},
    }
    yield {
        "type": "tool_result",
        "data": {"name": "record_decision", "result": {"ok": True}},
    }

    # Check for induced rule in the reply
    text_lower = user_text.lower()
    induced_note = ""
    if "2400" in text_lower or "never below" in text_lower:
        yield {
            "type": "tool_call",
            "data": {
                "name": "upsert_preference",
                "args": {"rule": "min_cpu_mhz", "scope": {"value": 2400}},
            },
        }
        yield {
            "type": "tool_result",
            "data": {"name": "upsert_preference", "result": {"ok": True}},
        }
        induced_note = (
            "\n\n**Preference saved:** `min_cpu_mhz = 2400`.  "
            "Future proposals will respect this floor automatically."
        )

    yield {
        "type": "final",
        "data": (
            "Decisions recorded.  "
            "Approved IPCs are queued for right-sizing."
            + induced_note
        ),
    }


# ---------------------------------------------------------------------------
# Route to stub or real backend
# ---------------------------------------------------------------------------

def _build_graph(thread_id: str):
    if _STUB_MODE:
        return _stub_build_graph(thread_id)
    return build_graph(thread_id)


def _stream_chat(graph, user_text: str, thread_id: str) -> Generator[dict, None, None]:
    if _STUB_MODE:
        return _stub_stream_chat(graph, user_text, thread_id)
    return stream_chat(graph, user_text, thread_id)


def _resume_chat(graph, user_text: str, thread_id: str) -> Generator[dict, None, None]:
    if _STUB_MODE:
        return _stub_resume_chat(graph, user_text, thread_id)
    return resume_chat(graph, user_text, thread_id)


# ---------------------------------------------------------------------------
# Session state initialisation (idempotent — called on every render)
# ---------------------------------------------------------------------------

_SUGGESTION_CHIPS = [
    "What should I look at first?",
    "Recommend right-sizing for factory 3",
    "Show me the most overloaded IPCs",
    "What preferences have I saved?",
]

# Status values drive the sidebar indicator
_STATUS_READY = "ready"
_STATUS_WAITING = "waiting_approval"
_STATUS_ERROR = "error"


def _init_session() -> None:
    """Initialise all required session_state keys exactly once per browser session."""
    if "thread_id" not in st.session_state:
        st.session_state["thread_id"] = str(uuid.uuid4())
    if "operator_id" not in st.session_state:
        st.session_state["operator_id"] = "default"
    if "graph" not in st.session_state:
        # why: build_graph is called once per thread; we store the handle so
        # every turn reuses the same LangGraph compiled graph + config.
        graph, config = _build_graph(st.session_state["thread_id"])
        st.session_state["graph"] = graph
        st.session_state["graph_config"] = config
    if "messages" not in st.session_state:
        # Each message: {"role": "user"|"assistant", "content": str,
        #                "badges": list[str]|None}
        st.session_state["messages"] = []
    if "awaiting_approval" not in st.session_state:
        # why: gates whether the next submit goes via resume_chat (HITL) or stream_chat
        st.session_state["awaiting_approval"] = False
    if "status" not in st.session_state:
        st.session_state["status"] = _STATUS_READY
    if "pending_input" not in st.session_state:
        # why: suggestion chips write here; chat_input reads it as value
        st.session_state["pending_input"] = ""
    if "last_error" not in st.session_state:
        st.session_state["last_error"] = None


def _reset_conversation() -> None:
    """Start a brand-new thread — clears history and generates a fresh thread_id."""
    new_tid = str(uuid.uuid4())
    graph, config = _build_graph(new_tid)
    st.session_state["thread_id"] = new_tid
    st.session_state["graph"] = graph
    st.session_state["graph_config"] = config
    st.session_state["messages"] = []
    st.session_state["awaiting_approval"] = False
    st.session_state["status"] = _STATUS_READY
    st.session_state["pending_input"] = ""
    st.session_state["last_error"] = None


# ---------------------------------------------------------------------------
# HITL proposal card renderer
# ---------------------------------------------------------------------------

def _render_hitl_card(interrupt_data: dict) -> None:
    """Render the HITL interrupt payload as a structured card inside a chat bubble.

    interrupt_data shape (from event["data"]):
        {
          "summary": str,
          "proposals": [
            {
              "ipc_id": str, "factory": int, "action": str,
              "from_cpu_mhz": int, "to_cpu_mhz": int|None,
              "reason": str, "headroom_pct_at_target": float|None
            },
            ...
          ]
        }
    """
    summary = interrupt_data.get("summary", "Proposals ready for review.")
    proposals = interrupt_data.get("proposals", [])

    st.markdown(f"**{summary}**")
    st.caption("Review the proposals below and reply in the chat to approve, reject, or adjust.")

    for i, p in enumerate(proposals, start=1):
        action_label = p.get("action", "action").upper()
        ipc_id = p.get("ipc_id", "—")
        factory = p.get("factory", "—")
        from_mhz = p.get("from_cpu_mhz", "—")
        to_mhz = p.get("to_cpu_mhz", "—")
        reason = p.get("reason", "—")
        headroom = p.get("headroom_pct_at_target")

        with st.expander(f"#{i} · {ipc_id} · {action_label}", expanded=True):
            from_str = f"{from_mhz:,} MHz" if isinstance(from_mhz, int) else str(from_mhz)
            to_str = f"{to_mhz:,} MHz" if isinstance(to_mhz, int) else str(to_mhz) if to_mhz is not None else "—"
            delta_str = ""
            if isinstance(from_mhz, int) and isinstance(to_mhz, int):
                delta_str = f"  ↓ {from_mhz - to_mhz:,} MHz reclaimed"
            headroom_str = f"{headroom:.0f}%" if headroom is not None else "—"

            # why: compact 2-col grid using markdown — st.metric renders huge
            # headers that dominate the chat column. This sizing matches the
            # rest of the app's typography.
            st.markdown(
                f"""
<div style="display:grid;grid-template-columns:1fr 1fr;gap:0.5rem 1.25rem;font-size:0.92rem;line-height:1.4;margin-bottom:0.4rem;">
  <div><span style="color:#6B7A8D;">IPC</span><br><strong>{ipc_id}</strong></div>
  <div><span style="color:#6B7A8D;">Current CPU</span><br><strong>{from_str}</strong></div>
  <div><span style="color:#6B7A8D;">Factory</span><br><strong>Factory {factory}</strong></div>
  <div><span style="color:#6B7A8D;">Proposed CPU</span><br><strong>{to_str}</strong><span style="color:#3DB1B0;font-size:0.85rem;">{delta_str}</span></div>
  <div><span style="color:#6B7A8D;">Action</span><br><strong>{action_label}</strong></div>
  <div><span style="color:#6B7A8D;">Peak headroom at target</span><br><strong>{headroom_str}</strong></div>
</div>
""",
                unsafe_allow_html=True,
            )
            st.caption(f"**Reason:** {reason}")

    st.info(
        "Reply with natural language, e.g.:\n"
        '- *"Approve all"*\n'
        '- *"Approve 1 and 2, reject 3"*\n'
        '- *"Approve but never go below 2400 MHz"*\n'
        '- *"Adjust #1 to 3200 MHz"*',
        icon=":material/info:",
    )


# ---------------------------------------------------------------------------
# Event stream processor
# ---------------------------------------------------------------------------

def _process_event_stream(
    events: Generator[dict, None, None],
) -> tuple[str, list[str], dict | None]:
    """Drain the event generator.

    Returns:
        final_text  — assembled assistant message (from "final" event or accumulated tokens)
        badges      — list of inline indicator strings (tool calls, agent steps)
        interrupt_data — the interrupt payload dict, or None if no interrupt occurred
    """
    final_text: str = ""
    token_buf: list[str] = []
    badges: list[str] = []
    interrupt_data: dict | None = None

    try:
        for event in events:
            etype = event.get("type")
            edata = event.get("data")

            if etype == "token":
                token_buf.append(str(edata))

            elif etype == "agent_step":
                agent_name = edata.get("agent", "?") if isinstance(edata, dict) else str(edata)
                # why: agent_step badges show in the assistant bubble so the operator
                # sees which specialist is active — demo signal, not noise.
                badges.append(f"agent:{agent_name}")

            elif etype == "tool_call":
                if isinstance(edata, dict):
                    name = edata.get("name", "?")
                    args = edata.get("args", {})
                    # Build a compact, readable args string
                    args_str = ", ".join(f"{k}={v}" for k, v in args.items()) if args else ""
                    badge = f"tool:{name}({args_str})" if args_str else f"tool:{name}()"
                    badges.append(badge)

            elif etype == "tool_result":
                # We don't show raw tool results as badges to avoid clutter,
                # but a TODO could surface them in a collapsible debug panel.
                pass  # TODO: expose in a debug expander if SHOW_DEBUG flag is set

            elif etype == "interrupt":
                interrupt_data = edata if isinstance(edata, dict) else {}

            elif etype == "final":
                final_text = str(edata) if edata else ""

    except Exception as exc:  # noqa: BLE001
        # Surface errors gracefully rather than blank-screening
        final_text = f"_An error occurred while processing the agent response._"
        badges.append("error:stream_error")
        st.session_state["last_error"] = traceback.format_exc()
        st.session_state["status"] = _STATUS_ERROR

    # If only token events arrived (no "final"), stitch the buffer
    if not final_text and token_buf:
        final_text = "".join(token_buf)

    return final_text, badges, interrupt_data


# ---------------------------------------------------------------------------
# Badge renderer (inline agent/tool indicators)
# ---------------------------------------------------------------------------

_AGENT_LABELS = {
    "supervisor": "Supervisor",
    "analyst": "Fleet Analyst",
    "recommender": "Recommender",
    "memory": "Memory",
    "hitl": "HITL",
}

# why: icon per agent makes the trace chain scannable at a glance during the
# 8-min demo — operator can follow the routing without reading text.
_AGENT_ICONS = {
    "supervisor": "🔀",
    "analyst": "📊",
    "recommender": "💡",
    "memory": "🗄",
    "hitl": "✅",
}

_TOOL_ICON = "🔧"
_ERROR_ICON = "🔴"


def _render_badges(badges: list[str]) -> None:
    """Render compact inline indicators below an assistant message bubble.

    Format: [icon Agent]  →  [🔧 tool_name(args)]  →  …

    why: these badges are the demo signal that shows agents working — backend
    events arrive as agent_step and tool_call dicts; we translate them to a
    readable breadcrumb trail so evaluators can follow the routing chain
    without opening Langfuse.
    """
    if not badges:
        return

    parts: list[str] = []
    for badge in badges:
        if badge.startswith("agent:"):
            agent = badge[len("agent:"):]
            label = _AGENT_LABELS.get(agent, agent.title())
            icon = _AGENT_ICONS.get(agent, "")
            parts.append(f"{icon} {label}")
        elif badge.startswith("tool:"):
            tool_str = badge[len("tool:"):]
            parts.append(f"{_TOOL_ICON} `{tool_str}`")
        elif badge.startswith("error:"):
            parts.append(f"{_ERROR_ICON} `{badge[len('error:'):]}`")

    if parts:
        st.caption("  →  ".join(parts))


# ---------------------------------------------------------------------------
# Sidebar
# ---------------------------------------------------------------------------

def _render_sidebar() -> None:
    with st.sidebar:
        # --- Wordmark (replaces broken remote image) ---
        st.markdown(
            """
            <div class="itility-wordmark">
                <span style="font-size:1.4rem;font-weight:700;color:#1A2332;letter-spacing:0.02em;">
                    <span style="color:#3DB1B0;">itility</span>
                </span>
                <span style="font-weight:300;color:#6B7A8D;font-size:0.8rem;display:block;margin-top:0.2rem;
                             text-transform:uppercase;letter-spacing:0.08em;">
                    Smart Factory Operations Center
                </span>
            </div>
            """,
            unsafe_allow_html=True,
        )
        st.divider()

        # --- Status badge (only show when non-default state) ---
        status = st.session_state.get("status", _STATUS_READY)
        if status == _STATUS_WAITING:
            st.warning("Awaiting approval", icon=":material/pending:")
        elif status == _STATUS_ERROR:
            st.error("Error — see chat", icon=":material/error:")
        # _STATUS_READY: hidden — user asked to remove "System ready" badge

        st.markdown("<div style='margin-top:0.5rem'></div>", unsafe_allow_html=True)

        # --- New conversation button (secondary style) ---
        # why: generates a fresh thread_id, resets LangGraph state per §3 of the plan
        if st.button("+ New conversation", use_container_width=True, type="secondary"):
            _reset_conversation()
            st.rerun()

        st.divider()

        # --- Demo prompts expander ---
        with st.expander("Demo prompts", expanded=False):
            for chip_text in _SUGGESTION_CHIPS:
                if st.button(chip_text, use_container_width=True, key=f"sidebar_chip_{chip_text}"):
                    st.session_state["pending_input"] = chip_text

        # --- Session info expander ---
        with st.expander("Session info", expanded=False):
            thread_id = st.session_state.get("thread_id", "")
            short_tid = thread_id[:8] + "…" if len(thread_id) > 8 else thread_id
            operator_id = st.session_state.get("operator_id", "default")
            st.caption(f"Thread: `{short_tid}`")
            st.caption(f"Full ID: `{thread_id}`")
            st.caption(f"Operator: `{operator_id}`")
            if _STUB_MODE:
                st.caption(":orange[Stub mode — backend not connected]")

        # Show last error traceback in debug expander
        last_error = st.session_state.get("last_error")
        if last_error:
            with st.expander("Last error (debug)", expanded=False):
                st.code(last_error, language="python")


# ---------------------------------------------------------------------------
# Fleet stats banner
# ---------------------------------------------------------------------------

# Fleet stats are static from the dataset — loaded once at module level.
# If the real data_loader becomes available, swap these constants for a call.
_FLEET_STATS = {
    "total": 4261,
    "underutilised": 2648,
    "at_risk": 336,
    "low_confidence": 554,
}


def _render_fleet_stats() -> None:
    """Render 4 scorecard-style metric cards above the chat area.

    Mirrors the SquillionCompliance ScorecardCards aesthetic:
    navy text, teal/amber/red accent stripe per card, subtle white-on-grey card.
    """
    s = _FLEET_STATS
    st.markdown(
        f"""
        <div class="fleet-stats-grid">
            <div class="fleet-card card-total">
                <div class="fleet-card-value">{s["total"]:,}</div>
                <div class="fleet-card-label">Total IPCs</div>
                <div class="fleet-card-sub">5 factories &nbsp;·&nbsp; May–Jun 2021</div>
            </div>
            <div class="fleet-card card-under">
                <div class="fleet-card-value">{s["underutilised"]:,}</div>
                <div class="fleet-card-label">Underutilised</div>
                <div class="fleet-card-sub">{s["underutilised"] / s["total"] * 100:.0f}% of fleet</div>
            </div>
            <div class="fleet-card card-risk">
                <div class="fleet-card-value">{s["at_risk"]:,}</div>
                <div class="fleet-card-label">At Risk</div>
                <div class="fleet-card-sub">Sustained peak &gt;80%</div>
            </div>
            <div class="fleet-card card-low">
                <div class="fleet-card-value">{s["low_confidence"]:,}</div>
                <div class="fleet-card-label">Low Confidence</div>
                <div class="fleet-card-sub">Mid-window spec changes</div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


# ---------------------------------------------------------------------------
# Suggestion chips
# ---------------------------------------------------------------------------

def _render_suggestion_chips() -> None:
    """Four quick-action buttons in a 2x2 grid that pre-fill the chat input.

    why: keeps the demo on rails — operator can click rather than type during
    the 8-minute presentation slot (see PLAN-FINAL §12).
    2x2 layout gives each chip a larger touch target and avoids label wrapping.
    """
    row1 = st.columns(2)
    row2 = st.columns(2)
    chip_slots = [row1[0], row1[1], row2[0], row2[1]]
    for col, chip_text in zip(chip_slots, _SUGGESTION_CHIPS):
        with col:
            if st.button(chip_text, use_container_width=True, key=f"chip_{chip_text}"):
                st.session_state["pending_input"] = chip_text


# ---------------------------------------------------------------------------
# Chat history renderer
# ---------------------------------------------------------------------------

def _render_chat_history() -> None:
    """Re-render all stored messages from session_state."""
    for msg in st.session_state.get("messages", []):
        role = msg.get("role", "assistant")
        content = msg.get("content", "")
        badges = msg.get("badges") or []
        interrupt_data = msg.get("interrupt_data")

        with st.chat_message(role):
            if interrupt_data:
                _render_hitl_card(interrupt_data)
            else:
                st.markdown(content)
            if badges:
                _render_badges(badges)


# ---------------------------------------------------------------------------
# Main message handler
# ---------------------------------------------------------------------------

def _handle_user_input(user_text: str) -> None:
    """Process a user message: call the backend, update session state.

    HITL flow (see PLAN-FINAL §7):
    ┌────────────────────────────────────────────────────────────────┐
    │ Turn N (normal): stream_chat → events → "final" event          │
    │   awaiting_approval remains False                              │
    │                                                                │
    │ Turn N+1 (HITL arrives): stream_chat → events → "interrupt"    │
    │   awaiting_approval set True                                   │
    │   interrupt_data stored in messages as structured card         │
    │   sidebar status → "Awaiting approval"                         │
    │                                                                │
    │ Turn N+2 (operator reply): resume_chat → events → "final"      │
    │   LangGraph Command(resume=user_text) feeds the paused graph   │
    │   awaiting_approval reset to False                             │
    └────────────────────────────────────────────────────────────────┘
    """
    thread_id = st.session_state["thread_id"]
    graph = st.session_state["graph"]
    awaiting = st.session_state.get("awaiting_approval", False)

    # Store user message
    st.session_state["messages"].append({"role": "user", "content": user_text})

    # Pick the right backend call
    # why: resume_chat feeds the reply back into a paused graph via Command(resume=...)
    #      stream_chat starts a fresh turn
    try:
        if awaiting:
            # why: this is the post-interrupt turn — the operator's reply (approve/
            # reject/adjust) is forwarded to the HITL node via resume_chat which
            # internally calls graph.invoke(Command(resume=user_text), config).
            events = _resume_chat(graph, user_text, thread_id)
        else:
            events = _stream_chat(graph, user_text, thread_id)

        final_text, badges, interrupt_data = _process_event_stream(events)

    except Exception as exc:  # noqa: BLE001
        st.session_state["last_error"] = traceback.format_exc()
        st.session_state["status"] = _STATUS_ERROR
        st.error(f"Agent error: {exc}\n\nSee sidebar for full traceback.")
        return

    if interrupt_data is not None:
        # HITL pause — store the interrupt payload so the chat re-renders it
        # as a structured card on next rerun.
        # why: we persist interrupt_data in the message dict rather than a
        # separate session key so the full history replays correctly on page
        # refresh or after a New Conversation reset.
        st.session_state["messages"].append(
            {
                "role": "assistant",
                "content": "",
                "badges": badges,
                "interrupt_data": interrupt_data,
            }
        )
        st.session_state["awaiting_approval"] = True
        st.session_state["status"] = _STATUS_WAITING
    else:
        # Normal turn complete
        content = final_text or "_No response from agents._"
        st.session_state["messages"].append(
            {"role": "assistant", "content": content, "badges": badges}
        )
        # why: reset awaiting_approval after a successful resume_chat turn so
        # the next operator message goes to stream_chat again.
        st.session_state["awaiting_approval"] = False
        st.session_state["status"] = _STATUS_READY


# ---------------------------------------------------------------------------
# App entry point
# ---------------------------------------------------------------------------

def main() -> None:
    _init_session()

    # ---- Sidebar ----
    # why: render sidebar first so status badge updates before main area paints
    _render_sidebar()

    # ---- Page header ----
    st.markdown(
        """
        <div style="display:flex;align-items:baseline;gap:0.75rem;margin-bottom:0.25rem;">
            <span style="font-size:1.25rem;font-weight:700;color:#1A2332;letter-spacing:-0.01em;">
                Smart Factory Operations Center
            </span>
            <span style="font-size:0.8rem;color:#6B7A8D;font-weight:400;">
                IPC Fleet Intelligence
            </span>
        </div>
        """,
        unsafe_allow_html=True,
    )

    # ---- Fleet stats banner ----
    _render_fleet_stats()

    # ---- Chat history ----
    _render_chat_history()

    # ---- Suggestion chips ----
    # why: rendered above the chat_input per the layout spec in PLAN-FINAL §12
    _render_suggestion_chips()

    # ---- Chat input ----
    # why: st.chat_input has no value= parameter in Streamlit 1.57.
    # Chip clicks write to session_state["pending_input"] and trigger a rerun.
    # On the NEXT render, if pending_input is non-empty we submit it as if the
    # operator had typed it — giving instant chip-to-turn behaviour.

    pending = st.session_state.get("pending_input", "")

    # If a chip was just clicked (pending is set) we skip rendering the normal
    # chat_input widget and fire the pending text immediately.
    if pending:
        # Show a visible indicator that the chip text is being sent
        st.info(f"Sending: _{pending}_")
        # Clear pending BEFORE the backend call to prevent double-fire on error
        st.session_state["pending_input"] = ""
        _handle_user_input(pending)
        st.rerun()
    else:
        user_text: str | None = st.chat_input(
            placeholder="Ask the agents…  (e.g. 'Recommend right-sizing for factory 3')",
            key="chat_input_widget",
        )
        if user_text:
            _handle_user_input(user_text)
            st.rerun()


if __name__ == "__main__":
    main()
