# ADR 0001 — Health classification: 5 buckets with confidence gate and sustained-pressure rule

**Status:** Accepted · 2026-05-07

## Context

The brief asks us to identify IPCs that are *underutilised* (right-size down) and *at risk of overload* (right-size up). The dataset has one metric — `CpuUsageMHz` daily Avg/Min/Max — plus the IPC's `CpuMHz` capacity. ~61 days of daily data per IPC, 4,261 IPCs across 5 factories, May–June 2021.

We need a classification rule defensible to a hardware-procurement committee at an industrial client.

## Decision

Use **rule-based classification with five buckets** in `backend/classification.py` as the canonical source of truth for every agent and tool:

```
LOW_CONFIDENCE   <14 days observed OR cpu_specs_seen > 1
UNDERUTILIZED    mean(avg_util) < 10% AND p95(peak_util) < 40%
BALANCED         10% ≤ mean(avg_util) ≤ 60% AND p95(peak_util) < 80%
AT_RISK          ≥5 days with peak > 80% OR mean(avg_util) > 70%
WATCH            (none of the above — typically low avg with occasional spikes)
```

Plus a **headroom guard** independent of the band: every downsize target must pass `calculate_rightsizing.safe = True` — meaning **p95(peak) at the new spec ≤ 80% AND absolute peak at the new spec ≤ 95%**. Even an UNDERUTILIZED IPC fails if the proposed target is too small.

## Consequences

**Positive:**
- Operators read a recommendation and immediately understand *why* — no opaque ML clusters.
- Trivial to tune via the constants at the top of `classification.py`.
- Defensible to procurement: *"we recommend retirement when the typical-day load is below 10% AND even the worst 5% of days stayed below 40%, AND the IPC reported consistently for ≥14 days on a single CPU spec."*
- The **`LOW_CONFIDENCE` bucket** catches the ~447 IPCs whose `CpuMHz` changed mid-window — surfaced via `flag_data_quality_issues()` as a known differentiator in the demo.
- The **sustained-pressure rule** (`days_peak_over_80 ≥ 5`) catches chronic load far better than a percentile snapshot. A naive avg-only flag would label 3,545 IPCs underutilised; ours narrows to ~2,648.
- Threshold values live in one place — agents `classify()` only, never inline.

**Negative:**
- Doesn't catch subtle behavioural shifts (e.g. an IPC slowly creeping up over months) — we look at aggregates over the full window.
- Threshold values are an opinion. We sanity-checked them against the actual distribution: ~62% UNDERUTILIZED, ~13% LOW_CONFIDENCE, ~10% BALANCED, ~8% AT_RISK, ~8% WATCH.

## Alternatives considered

- **k-means / DBSCAN on (mean, p95, std)**: produces clusters but boundaries shift with each retraining and don't carry semantic meaning. Hard to defend to non-data-scientists. Rejected.
- **Anomaly-detection on the time series**: useful for *change detection*, not *current-state classification*. Different problem.
- **Per-factory thresholds**: more accurate but invisible to a single operator and harder to demo. Possible follow-up.
- **Avg-only thresholds (no p95-peak guard)**: ~15% of "underutilised" IPCs regularly spike and would be unsafe to downsize. Rejected on safety grounds.

## Notes

A small number of IPCs show p95(peak_util) > 100% — likely TurboBoost or measurement quirk. The classifier caps `peak_util` at 1.0 for banding to avoid rule misfires.

The five preference rules in the closed taxonomy (`min_cpu_mhz`, `min_headroom_pct`, `skip_factory`, `skip_ipc`, `prefer_action`) modify how the Recommender uses these classifications — they don't override the underlying buckets. That separation keeps the classifier stable and the policy layer adjustable.
