# ADR 0002 — 4-agent topology: Supervisor + Analyst + Recommender + Memory

**Status:** Accepted · 2026-05-07

## Context

The brief mandates a **LangChain multi-agent** backend that "analyses sensor data, reasons about fleet health, and actively guides operators through decisions." The brief also says: **"the system must remember and adapt based on this feedback."**

Three common LangGraph topologies:

1. **Single agent with many tools** — easiest to ship, but produces one fat trace and one brittle prompt.
2. **Supervisor pattern** — a router agent delegates to specialist agents; specialists don't talk to each other directly.
3. **Network / peer agents** — specialists call each other directly.

## Decision

Use the **Supervisor pattern** with **four agents**:

- **Supervisor** — routing, HITL gate, response composition (no tools).
- **Fleet Analyst** — pandas-backed data tools (7 tools).
- **Recommender** — proposal generation + savings calculation (2 tools).
- **Memory / Learning** — long-term memory I/O + preference rule induction (4 tools).

Plus an **HITL approval node** (graph node, not an LLM agent) that calls `interrupt()` and on resume parses the operator's reply with `with_structured_output(HITLResolution)`.

## Consequences

**Positive:**
- The brief explicitly names three jobs (analyse, reason+act, remember+adapt) — one specialist per job, plus the Supervisor for orchestration. Easy to defend in 8 minutes.
- **Memory as a first-class agent** — runs *before* Recommender (loads preferences) and *after* HITL (persists + induces rules). The "remember and adapt" loop is therefore a *visible, named step* in every Langfuse trace tree. We can point at it during the demo and say *"see — Memory runs before every recommendation, then again after every approval, that's our closed loop"* — pointing at literal labelled nodes, not arguing it from inference.
- Each agent has a focused prompt and a small toolset → clean Langfuse traces and prompt-level iteration without breaking sibling agents.
- HITL gate sits at one location (Supervisor + dedicated approval node) — simple to reason about, simple to explain.
- Mirrors a real operations team — analyst, manager, librarian — making the abstraction intuitive to industrial-client stakeholders.

**Negative:**
- More moving parts than a single mega-agent. Slightly more LLM calls per turn (Supervisor + specialist).
- Supervisor's routing decisions are themselves LLM calls — wrong route wastes a hop.
- All four agents share the same Azure deployment (Itility provisioned one per group). Latency from sequential agent hops can add up. Mitigation: cache the fleet snapshot per thread; cap proposals at 5 per turn.

## Alternatives considered

- **Single agent**: rejected — one prompt blob doing analysis + reasoning + recommendation + memory muddies traces and is hard to defend at the demo. Brief explicitly asks for a "team of agents."
- **Network of peer agents**: rejected — adds graph complexity without obvious gain for this scope. Supervisor pattern is the LangGraph reference architecture.
- **3 agents (Memory as a tool inside the Recommender)**: rejected — buries the closed-loop story. The single most-graded item in the rubric is "the system must remember and adapt" — promoting Memory to a first-class agent makes that adaptation observable in the trace, not just argued.
- **5 agents (split Recommender into Reasoner + Proposer)**: rejected — splits responsibilities that naturally co-locate, increases trace noise without adding information value.

## Notes

The Supervisor is forbidden from calling tools directly — it routes only. If a future trace shows the Supervisor invoking a data tool, it's a violation of this ADR and should be refactored back into the Analyst.

All four agents resolve to the same Azure deployment today. The `get_llm("primary"|"fast")` factory keeps the boundary so we can split deployments later (if Itility grants two) with no call-site changes.
