# Smart Factory Operations Center — Architecture

**Itility Challenge · 2026-05-07**

A chat-driven multi-agent system that turns CPU-utilisation telemetry from 4,261 IPCs across 5 pizza factories (May–June 2021) into right-sizing recommendations, with operator approval at every step.

> The full build plan lives in `/Users/mckenziepedro/Desktop/PLAN-FINAL.md` — this is the architectural summary the partner reads first.

---

## At a glance

```mermaid
flowchart TD
    User[Operator<br/>Streamlit chat] -->|graph.invoke&#40;...&#41;<br/>in-process| SUP{{Supervisor agent<br/>routing · HITL gate · final reply}}

    SUP -->|"load preferences"| MEMORY[Memory / Learning agent]
    SUP -->|"investigate the data"| ANALYST[Fleet Analyst agent]
    SUP -->|"propose action"| RECO[Recommender agent]
    SUP -->|propose &amp; approve| HITL[[HITL approval node<br/>interrupt&#40;&#41; + structured-output<br/>parser]]

    ANALYST -->|tools: load_fleet_snapshot, query_ipc_metrics,<br/>segment_fleet, top_underutilized, top_at_risk,<br/>flag_data_quality_issues, factory_summary| DATA[(pandas DataFrame<br/>over ipc_data.csv)]
    RECO -->|tools: calculate_rightsizing,<br/>estimate_fleet_savings| DATA
    MEMORY -->|tools: recall_operator_preferences,<br/>recall_decisions, record_decision,<br/>upsert_preference| DB[(SQLite operations.db<br/>decisions ·<br/>preferences ·<br/>fleet_snapshots)]

    HITL -->|operator reply<br/>Command resume=...| SUP

    SUP -.->|short-term state<br/>per thread_id| CHK[(LangGraph<br/>SqliteSaver<br/>checkpointer)]

    SUP -.trace.-> LF[Langfuse Cloud<br/>cloud.langfuse.com]
    ANALYST -.trace.-> LF
    RECO -.trace.-> LF
    MEMORY -.trace.-> LF
    HITL -.trace.-> LF
```

`docs/architecture.drawio` is the same diagram in editable drawio format.

---

## Why this architecture

The brief names three jobs explicitly: **analyse** the sensor data, **reason+act** on fleet health, and **remember+adapt** based on operator feedback. We map one specialist agent to each, with a **Supervisor** owning routing and the human-in-the-loop gate.

| Choice | Why |
|---|---|
| **4 agents (Supervisor + Analyst + Recommender + Memory)** | Memory as a *first-class agent* makes the closed feedback loop visible in every Langfuse trace — the single most-graded item in the rubric. |
| **Supervisor pattern** (LangGraph standard) | Mirrors how a real ops team works: an analyst, a manager who proposes, a librarian who remembers. Single entry/exit makes HITL trivial to implement at one location. |
| **Tools = deterministic facts; agents = reasoning** | Every number in a recommendation comes from a tool call. LLM never invents stats. Auditors replay the trace and verify. |
| **In-process Streamlit (no FastAPI)** | Streamlit `from backend.graph import build_graph` and calls `graph.invoke()` directly. One Python process. Saves ~30–60 min of HTTP/SSE plumbing. |

---

## The four agents

### 1. Supervisor

**Role:** routes the user's message, owns conversation flow, decides when HITL fires, composes the final reply.

**Tools:** none. Pure routing.

If a Langfuse trace ever shows the Supervisor calling a data tool, that's a violation — refactor.

### 2. Fleet Analyst

**Role:** pure read-and-summarise. Calls pandas-backed tools to query and segment the fleet. Returns *structured findings*, not opinions.

**Tools:**
- `load_fleet_snapshot()` — fleet-wide stats, cached for the process
- `query_ipc_metrics(ipc_id, …)` — daily rows for one IPC
- `segment_fleet(factory=None)` — five lists keyed by classification bucket
- `top_underutilized(n=10, factory=None)` — ranked downsize candidates
- `top_at_risk(n=10, factory=None)` — sustained-pressure IPCs
- `flag_data_quality_issues()` — the ~447 IPCs with mid-window CPU spec changes (**our differentiator**)
- `factory_summary(factory)` — per-factory aggregate

### 3. Recommender

**Role:** takes the Analyst's findings + the active operator preferences and produces ranked, justified action proposals (downsize / replace / consolidate / monitor). Calls the savings calculator.

**Tools:**
- `calculate_rightsizing(ipc_id, target_cpu_mhz)` — returns `safe` flag based on p95-peak-headroom + absolute-peak guard
- `estimate_fleet_savings(action_plan)` — sums reclaimed MHz across approved actions (no €, no pricing data — analytical honesty)

### 4. Memory / Learning

**Role:** owns long-term memory and the closed loop.

**Two modes:**
- **Recall** — runs *before* Recommender. Loads `active_preferences` into the shared graph state so Recommender uses them as hard filters.
- **Persist** — runs *after* HITL resolves. Records the decision and (when applicable) infers a durable preference rule using the closed taxonomy.

**Tools:**
- `recall_operator_preferences(operator_id="default")`
- `recall_decisions(ipc_id=None, since_days=None)`
- `record_decision(ipc_id, proposed_action, status, operator_note)`
- `upsert_preference(rule, scope, reason)` — only the closed taxonomy below is allowed

### HITL approval node (not an LLM agent)

Calls `interrupt()` with the proposal payload, pauses the graph, and on resume runs **one** `with_structured_output(HITLResolution)` call against gpt-4.1 to parse approve/reject/adjust + induce a rule:

```python
class HITLItem(BaseModel):
    ipc_id: str
    status: Literal["approved","rejected","adjusted"]
    adjusted_to_cpu_mhz: int | None = None
    operator_note: str | None = None

class InducedRule(BaseModel):
    rule: Literal["min_cpu_mhz","min_headroom_pct","skip_factory","skip_ipc","prefer_action"]
    scope: dict
    reason: str

class HITLResolution(BaseModel):
    items: list[HITLItem]
    induced_rule: InducedRule | None = None
```

---

## Memory model

| Layer | Where | What |
|---|---|---|
| **Short-term** (one conversation) | `data/langgraph_state.db` (LangGraph `SqliteSaver`) | Full message history, tool calls, intermediate state — keyed by `thread_id`. Lets us pause for HITL and resume cleanly across backend restarts. |
| **Long-term** (across sessions) | `data/operations.db` (plain SQLite) | `decisions(...)`, `preferences(...)`, `fleet_snapshots(...)`. Memory agent reads and writes. |

Both are file-based / SQLite — compliant with the brief's *"no external database services"* rule.

### Closed preference taxonomy (the only `rule` strings allowed)

| `rule` | `scope` | What the Recommender does |
|---|---|---|
| `min_cpu_mhz` | `{"value": 2400}` | Filter out proposals with `to_cpu_mhz < value` |
| `min_headroom_pct` | `{"value": 25}` | Reject targets where peak util at target > `(100 - value)`% |
| `skip_factory` | `{"factory": 5}` | Drop all candidates from that factory |
| `skip_ipc` | `{"ipc_id": "ITLT4301"}` | Drop a specific IPC |
| `prefer_action` | `{"action": "monitor", "if_util_lt": 0.05}` | Bias action choice |

Free-form rules are tempting but break the closed loop. The taxonomy stays closed.

---

## Classification rules (locked, tunable at runtime)

Glossary first:
- **avg_util** for one day = `AvgValue / CpuMHz` — fraction of CPU capacity used on average that day
- **peak_util** for one day = `MaxValue / CpuMHz` — that day's worst-case load
- **mean(avg_util)** across an IPC's days = its *typical-day* picture
- **p95(peak_util)** across an IPC's days = its *typical worst-case*, ignoring the worst 5% of days as outliers

Active rules (canonical — `backend/classification.py` is the only source):

| Bucket | Rule | Plain English | Recommended action |
|---|---|---|---|
| **LOW_CONFIDENCE** | <14 days observed OR `cpu_specs_seen > 1` (CPU swapped mid-window) | We can't classify this reliably | **Investigate** — never auto-act |
| **UNDERUTILIZED** | `mean(avg_util) < 10%` AND `p95(peak_util) < 40%` | Quiet on a typical day AND not stressed even on busy days | Candidate for downsize / replace / consolidate |
| **BALANCED** | `10% ≤ mean(avg_util) ≤ 60%` AND `p95(peak_util) < 80%` | Normal load profile | Leave alone |
| **AT_RISK** | `≥5 days with peak > 80%` OR `mean(avg_util) > 70%` | Sustained heavy use OR routinely peaks near capacity | Monitor; flag for upsize on operator initiation |
| **WATCH** | none of the above | Low avg with occasional spikes | Note, observe |

**Headroom guard** (independent of the band): every downsize target must pass `calculate_rightsizing.safe = True` — meaning **p95(peak) at the new spec ≤ 80% AND absolute peak at the new spec ≤ 95%**. Even an UNDERUTILIZED IPC can fail headroom if the proposed target is too small.

**Real-data sanity check on the dataset:**

| Bucket | IPCs | % of fleet |
|---|---:|---:|
| UNDERUTILIZED | ~2,648 | ~62% |
| LOW_CONFIDENCE | ~554 | ~13% |
| BALANCED | ~403 | ~10% |
| AT_RISK | ~336 | ~8% |
| WATCH | ~320 | ~8% |

See `docs/adr/0001-threshold-heuristic.md` for the rationale.

---

## HITL — chat-only, via LangGraph `interrupt()`

The brief is explicit: **the system never acts without operator approval, no special UI buttons, natural chat is sufficient.**

When the Recommender produces proposals, the Supervisor routes to the HITL node. HITL emits the proposal payload to the user, calls `interrupt()`. The graph pauses; Streamlit shows the proposal as an assistant message. The operator types any reply they want:

| Operator reply (free-form) | What happens |
|---|---|
| "approve" / "yes" / "go ahead" | Decisions recorded as `approved`. Memory persists. |
| "reject" / "no" / "skip" | Decisions recorded as `rejected`. Reason stored. |
| "approve the first three, reject the 4th, never below 2400 MHz" | Structured-output parses each item; induces `min_cpu_mhz=2400` rule; `upsert_preference`. |
| "use 4400 instead" | Status=`adjusted`, `adjusted_to_cpu_mhz=4400`, recorded. |
| "what about ITLT4302 instead?" | Supervisor re-routes to Analyst → Recommender for that IPC, no decision recorded yet. |

Reply flows back via `graph.invoke(Command(resume=user_text), config)`. No buttons, no dedicated UI — pure chat.

---

## Stack summary

| Layer | Tech | Why |
|---|---|---|
| LLM | **Azure OpenAI gpt-4.1** (deployment `group2-gpt-4.1`) | Provided by Itility |
| Agent framework | **LangGraph** (built on LangChain 1.x) | Native HITL via `interrupt()`; built-in checkpointing |
| Data | **pandas** in-process | Familiar, cached DataFrame, fits in memory |
| Memory (short) | **LangGraph SqliteSaver** | Auto-persists graph state per `thread_id` |
| Memory (long) | **SQLite (`operations.db`)** | File-based; brief-compliant |
| Observability | **Langfuse Cloud** | 5-min setup; cloud.langfuse.com |
| Frontend | **Streamlit** in-process with the graph | One process, simplest path; partner builds with Codex |
| Containers | **Single docker-compose service** on port 8501 | One-command demo |

---

## Dataset notes

- Window: **01 May 2021 → 30 June 2021** (~61 days). Never reference "today" or "this week" in agent prompts.
- 4,261 IPCs across factories 1–5; 220k rows.
- One metric: `CpuUsageMHz` daily Avg/Min/Max + capacity `CpuMHz`.
- ~447 IPCs have multiple `CpuMHz` values (mid-window swaps). Surfacing these via `flag_data_quality_issues()` is our differentiator.
- CSV is semicolon-delimited, comma-decimal, dd/mm/yyyy dates, with space-separated thousands in some `CpuMHz` cells.

---

## What this is not

- Not multi-tenant, not authenticated — single-operator demo.
- Not a forecasting / anomaly-detection ML system. Classifications are rule-based + LLM commentary, by design (explainability over sophistication for this use case).
- Not production-hardened. No circuit breakers, no retries beyond LangChain defaults, no horizontal scale.

These cuts are deliberate and time-boxed by the 4-hour challenge window; each is a known follow-up.
