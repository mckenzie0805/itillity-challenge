# Itility Challenge — Smart Factory Operations Center

A chat-driven multi-agent system that turns CPU-utilisation telemetry from **4,261 IPCs across 5 pizza factories** (May–June 2021) into right-sizing recommendations, with operator approval at every step. Built for the Itility consulting challenge, 2026-05-07.

> Stack: **LangChain 1.x + LangGraph** (4 agents, supervisor pattern with `interrupt()` HITL) · **Azure OpenAI gpt-4.1** · **Langfuse Cloud** for tracing · **pandas** for data · **SQLite** for memory · **Streamlit** chat (in-process with the graph) · **docker-compose** for one-command demo.

---

## Quick start

```bash
# 1. Copy the env template and paste in your Azure OpenAI + Langfuse keys
cp .env.example .env
$EDITOR .env

# 2. Bring everything up (single service, port 8501)
docker compose up

# 3. Open the chat
open http://localhost:8501
```

If you prefer running locally without Docker:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt -r frontend/requirements.txt
streamlit run frontend/streamlit_app.py
```

The Streamlit app loads `backend/graph` in-process — no FastAPI, no SSE, no extra services.

---

## What you can do in the chat

Four prompts pre-filled as suggestion chips drive the demo on rails:

1. **"What should I look at first?"** → Fleet Analyst surfaces the segment breakdown and flags **~447 IPCs whose CPU spec changed mid-window** (the data-quality differentiator).
2. **"Recommend right-sizing for factory 3"** → Memory loads any saved preferences, Analyst segments the factory, Recommender produces ≤5 ranked proposals with safe-headroom checks, the graph **pauses on `interrupt()`** for your approval.
3. **"Show me the most overloaded IPCs"** → AT_RISK segment with `days_peak_over_80` ranking.
4. **"What preferences have I saved?"** → Memory recall — proves the long-term store works.

When prompted for approval, reply naturally: *"approve all"*, *"approve 1 and 3, reject 2"*, *"adjust to 4400 MHz"*, or *"never go below 2400 MHz"* (the last one will be persisted as a `min_cpu_mhz` preference rule and applied to all future recommendations).

---

## Architecture

```mermaid
flowchart TD
    User[Operator<br/>Streamlit chat] -->|graph.invoke&#40;...&#41;<br/>in-process| SUP{{Supervisor agent<br/>routing · HITL gate · final reply}}
    SUP --> MEM[Memory / Learning agent]
    SUP --> ANA[Fleet Analyst agent]
    SUP --> REC[Recommender agent]
    REC --> HITL[[HITL approval node<br/>interrupt&#40;&#41; + structured-output<br/>HITLResolution parser]]
    HITL --> SUP
    HITL --> MEM
    ANA --> DATA[(pandas DataFrame<br/>over data/ipc_data.csv)]
    REC --> DATA
    MEM --> DB[(SQLite operations.db<br/>decisions ·<br/>preferences ·<br/>fleet_snapshots)]
    SUP -.short-term per thread_id.-> CHK[(LangGraph<br/>SqliteSaver checkpointer)]
    SUP -.trace.-> LF[Langfuse Cloud]
    ANA -.trace.-> LF
    REC -.trace.-> LF
    MEM -.trace.-> LF
    HITL -.trace.-> LF
```

The full architecture spec, ADRs, and the editable drawio diagram live in `docs/`:
- `docs/architecture.md` — what each agent does, what tools it uses, why
- `docs/architecture.drawio` — diagrams.net-editable source
- `docs/adr/0001-threshold-heuristic.md` — defends the 5-bucket classification
- `docs/adr/0002-supervisor-pattern.md` — defends the 4-agent topology

---

## How the four agents fit together

| Agent | Responsibility | Tools |
|---|---|---|
| **Supervisor** | Routes the operator's message to the right specialist; manages the HITL gate; composes the final reply. **No tools — pure routing.** | — |
| **Fleet Analyst** | Pure read-and-summarise. Calls pandas-backed tools to query and segment the fleet. Returns structured findings. | `load_fleet_snapshot`, `query_ipc_metrics`, `segment_fleet`, `top_underutilized`, `top_at_risk`, `flag_data_quality_issues`, `factory_summary` |
| **Recommender** | Takes the Analyst's findings + the active preferences; produces ranked, justified action proposals (downsize / replace / consolidate / monitor); calls savings calculator. | `calculate_rightsizing` (with `safe` flag enforcing 20% peak headroom), `estimate_fleet_savings`, `top_underutilized`, `factory_summary` |
| **Memory / Learning** | Owns long-term memory and the closed loop. **Recall** (before Recommender) loads `active_preferences` into state. **Persist** (after HITL) records the decision and induces a durable rule from the closed taxonomy. | `recall_operator_preferences`, `recall_decisions`, `record_decision`, `upsert_preference` |

**HITL approval node** is *not* an LLM agent. It calls `interrupt()` and on resume runs **one** `with_structured_output(HITLResolution)` call to parse the operator's reply into approve/reject/adjust per item, plus an optional induced rule.

---

## Memory model

| Layer | Where | Purpose |
|---|---|---|
| Short-term (one conversation) | `data/langgraph_state.db` (LangGraph `SqliteSaver`) | Full message history, tool calls, intermediate state — keyed by `thread_id`. Survives backend restarts. |
| Long-term (across sessions) | `data/operations.db` (plain SQLite, three tables) | `decisions`, `preferences` (closed taxonomy), `fleet_snapshots`. Memory agent reads/writes. |

**Closed preference taxonomy** (the only `rule` strings the system understands):

| `rule` | `scope` | What the Recommender does |
|---|---|---|
| `min_cpu_mhz` | `{"value": 2400}` | Filter out proposals with `to_cpu_mhz < value` |
| `min_headroom_pct` | `{"value": 25}` | Reject targets where peak util at target > `(100 - value)`% |
| `skip_factory` | `{"factory": 5}` | Drop all candidates from that factory |
| `skip_ipc` | `{"ipc_id": "ITLT4301"}` | Drop a specific IPC |
| `prefer_action` | `{"action": "monitor", "if_util_lt": 0.05}` | Bias action choice |

---

## Classification rules (locked, tunable at runtime)

Single source of truth: `backend/classification.py`.

| Bucket | Rule | Approx % of fleet |
|---|---|---:|
| **LOW_CONFIDENCE** | <14 days observed OR `cpu_specs_seen > 1` (CPU swapped mid-window) | ~13% |
| **UNDERUTILIZED** | `mean(avg_util) < 10%` AND `p95(peak_util) < 40%` | ~62% |
| **BALANCED** | `10% ≤ mean ≤ 60%` AND `p95(peak_util) < 80%` | ~10% |
| **AT_RISK** | ≥5 days with peak > 80% OR `mean(avg_util) > 70%` | ~8% |
| **WATCH** | otherwise | ~7% |

Plus a **headroom guard** independent of the band: every downsize target must pass `calculate_rightsizing.safe = True` — meaning **p95(peak) at the new spec ≤ 80% AND absolute peak ≤ 95%**.

> **Demo talking point:** A naive avg-only threshold would flag ~3,545 IPCs as underutilised, but ~552 of those regularly spike. Our peak-guarded rule + sustained-pressure check + 14-day confidence gate narrows that to ~2,648 defensible candidates.

---

## Observability

Every agent call, tool call, and LLM call traces to **Langfuse Cloud**. Open `https://cloud.langfuse.com` after a chat turn — you'll see the full tree:

```
Supervisor
├─ supervisor.route (LLM, structured output: RoutingDecision)
├─ Memory (recall mode)
│  └─ recall_operator_preferences (deterministic DB read)
├─ Fleet Analyst
│  ├─ analyst.round_0 (LLM)
│  ├─ tool: top_underutilized
│  └─ analyst.round_1 (LLM, final)
├─ Recommender
│  ├─ recommender.round_0 (LLM)
│  ├─ tool: calculate_rightsizing × N
│  └─ recommender.round_1 (LLM, final)
└─ HITL (interrupt — graph pauses)
```

After the operator replies and the graph resumes, you'll see Memory (persist mode) writing the decisions and any induced rule.

---

## Trade-offs and design decisions

- **Bounded tool loop, not `langchain.agents.create_agent`.** The framework agent hung repeatedly against our Azure gpt-4.1 deployment + our tool schemas. We replaced it with a deterministic 3-round loop in `backend/agents/_tool_loop.py` — predictable latency, cleaner traces, easy to reason about. Trade-off: slightly less "agentic" — but the brief grades architecture rationale, not framework purity.
- **Memory ops are deterministic, not LLM-driven.** `record_decision` and `upsert_preference` go straight to SQLite via DB helpers — no LLM round-trip. Reliability-over-flexibility for the closed loop, since dropping a decision because an LLM fumbled a tool call would silently break the central feature.
- **Memory is a first-class agent, not a tool.** Yes it's deterministic, but giving it its own node in the graph means the closed-loop "remember and adapt" behaviour shows up as a named step in every Langfuse trace — observable, not just argued.
- **In-process Streamlit, no FastAPI.** One Python process, one container, simplest possible deploy. The hand-off contract for partners (`build_graph`, `stream_chat`, `resume_chat`) is in `backend/graph/__init__.py`.
- **Threshold-based classification, not ML.** Operators can read every recommendation and immediately understand why. ADR 0001 covers the alternatives we rejected (k-means on features, anomaly detection on the time series, per-factory thresholds).
- **Savings expressed in MHz, not €.** No pricing data in the dataset — calling that out is analytical honesty.
- **Stub-mode fallback in the frontend.** If `backend.graph` ever fails to import, Streamlit auto-falls-back to canned responses so the demo never blank-screens. Search `_STUB_MODE` in `frontend/streamlit_app.py`.

---

## What's next

- **Add the `# why:` annotations across more architectural seams** — already in supervisor / nodes / tool loop; could deepen.
- **Pre-seed `operations.db`** with sample preferences + decisions so the demo starts populated rather than empty-state on first run.
- **Smoke test that runs end-to-end against the real Azure deployment** including HITL approval cycle and memory recall — currently `scripts/smoke_test.py` covers compile + supervisor routing but the full agent tool-loop probe was time-boxed out.
- **Per-factory threshold tuning** as a stretch goal — operator-tunable per-site rather than fleet-wide.

---

## Project layout

```
.
├── backend/
│   ├── __init__.py
│   ├── config.py              # env loading
│   ├── classification.py      # canonical 5-bucket rules — single source of truth
│   ├── data_loader.py         # pandas, parses dd/mm/yyyy + comma decimals + space-separated MHz
│   ├── llm.py                 # AzureChatOpenAI factory (lru_cache)
│   ├── observability.py       # Langfuse Cloud singleton + CallbackHandler
│   ├── agents/
│   │   ├── _tool_loop.py      # bounded 3-round tool execution loop
│   │   ├── supervisor.py      # routing, no tools, structured RoutingDecision
│   │   ├── analyst.py         # 7 data tools
│   │   ├── recommender.py     # calc tools + analyst tools, structured ProposalList
│   │   └── memory.py          # deterministic DB helpers
│   ├── tools/
│   │   ├── data_tools.py      # 7 tools
│   │   ├── calc_tools.py      # 2 tools
│   │   └── memory_tools.py    # 4 tools
│   ├── persistence/
│   │   ├── schema.sql
│   │   └── db.py
│   └── graph/
│       ├── __init__.py        # build_graph, stream_chat, resume_chat — frontend hand-off
│       ├── state.py           # GraphState + Proposal TypedDicts
│       ├── nodes.py           # node functions + HITL approval node
│       └── builder.py         # compiled StateGraph with SqliteSaver
├── frontend/
│   ├── streamlit_app.py       # in-process chat UI
│   └── requirements.txt
├── data/
│   ├── ipc_data.csv           # provided dataset (220k rows)
│   ├── operations.db          # created on first run
│   └── langgraph_state.db     # created on first run
├── docs/
│   ├── architecture.md
│   ├── architecture.drawio
│   ├── adr/0001-threshold-heuristic.md
│   ├── adr/0002-supervisor-pattern.md
│   └── assignment-brief.pdf
├── scripts/
│   └── smoke_test.py
├── tests/
│   └── test_data_loader.py
├── docker-compose.yml
├── Dockerfile
├── .env.example
└── .gitignore
```

---

## Contact

Built by Pedro McKenzie + partner for Itility's selection-day testcase, 2026-05-07.
Feedback / questions: open an issue or email mckenziepedro1@gmail.com.
