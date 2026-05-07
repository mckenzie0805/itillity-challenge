"""
backend/classification.py — canonical 5-bucket fleet classification.

THIS IS THE SINGLE SOURCE OF TRUTH FOR ALL THRESHOLDS.
No other file may define or re-implement these rules.
Every agent and tool imports classify() from here.

See docs/adr/0001-threshold-heuristic.md for rationale.
"""

from dataclasses import dataclass

# ── Tunable thresholds ────────────────────────────────────────────────────
# Expose as module-level constants so they are easy to defend in Q&A and
# easy to expose later as operator preferences.

UNDER_AVG_MAX: float = 0.10          # mean of daily avg-util must be below this
UNDER_P95_PEAK_MAX: float = 0.40     # 95th-pctile of daily peak-util must be below this
BALANCED_AVG_MIN: float = 0.10
BALANCED_AVG_MAX: float = 0.60
BALANCED_P95_PEAK_MAX: float = 0.80
RISK_PEAK_THRESHOLD: float = 0.80    # a "hot day" = any day with peak-util above this
RISK_HOT_DAYS_MIN: int = 5           # number of hot days that triggers AT_RISK
RISK_AVG_MAX: float = 0.70           # OR mean(avg-util) above this triggers AT_RISK
MIN_OBSERVATION_DAYS: int = 14       # below this we don't trust the verdict
SAFE_DOWNSIZE_PEAK_HEADROOM: float = 0.20  # at the proposed new spec, peak-util must stay ≤ 0.80

# Bucket name constants — use these everywhere to avoid typo drift.
BUCKET_LOW_CONFIDENCE: str = "LOW_CONFIDENCE"
BUCKET_UNDERUTILIZED: str = "UNDERUTILIZED"
BUCKET_BALANCED: str = "BALANCED"
BUCKET_AT_RISK: str = "AT_RISK"
BUCKET_WATCH: str = "WATCH"

ALL_BUCKETS: tuple[str, ...] = (
    BUCKET_LOW_CONFIDENCE,
    BUCKET_UNDERUTILIZED,
    BUCKET_BALANCED,
    BUCKET_AT_RISK,
    BUCKET_WATCH,
)


@dataclass
class IPCStats:
    """Aggregated per-IPC metrics derived from the daily CSV data.

    This is the input contract for classify(). The data_loader is responsible
    for populating every field correctly before passing to classify().
    """

    ipc_id: str
    factory: int
    days_observed: int
    cpu_specs_seen: int        # >1 means CpuMHz changed mid-window (the 447-IPC differentiator)
    mean_avg_util: float       # mean of (AvgValue / cpu_mhz_num) across observed days
    p95_peak_util: float       # 95th percentile of (MaxValue / cpu_mhz_num) across observed days
    days_peak_over_80: int     # days where (MaxValue / cpu_mhz_num) > RISK_PEAK_THRESHOLD
    cpu_mhz: int               # current (max) CpuMHz — used for wasted-MHz ranking


def classify(s: IPCStats) -> str:
    """Map an IPCStats record to one of the five classification buckets.

    Order of evaluation matters — confidence gate fires first, preventing
    unreliable data from leaking into the action queues.

    Returns one of: LOW_CONFIDENCE | AT_RISK | UNDERUTILIZED | BALANCED | WATCH
    """
    # ── Confidence gate ───────────────────────────────────────────────────
    # Never auto-act on IPCs with insufficient data or mid-window CPU swaps.
    # why: cpu_specs_seen > 1 means the denominator for util_* changed
    # mid-window — the aggregated stats are unreliable.
    if s.days_observed < MIN_OBSERVATION_DAYS or s.cpu_specs_seen > 1:
        return BUCKET_LOW_CONFIDENCE

    # ── Sustained pressure / chronic load ─────────────────────────────────
    # Hot for ≥5 days OR mean load > 70% → needs attention, not right-sizing down.
    if s.days_peak_over_80 >= RISK_HOT_DAYS_MIN or s.mean_avg_util > RISK_AVG_MAX:
        return BUCKET_AT_RISK

    # ── Safe to downsize ──────────────────────────────────────────────────
    # Quiet on a typical day AND not stressed even on busy days.
    if s.mean_avg_util < UNDER_AVG_MAX and s.p95_peak_util < UNDER_P95_PEAK_MAX:
        return BUCKET_UNDERUTILIZED

    # ── Comfortable middle ────────────────────────────────────────────────
    if (
        BALANCED_AVG_MIN <= s.mean_avg_util <= BALANCED_AVG_MAX
        and s.p95_peak_util < BALANCED_P95_PEAK_MAX
    ):
        return BUCKET_BALANCED

    # ── Everything else ───────────────────────────────────────────────────
    # Typically low avg with occasional spikes — observe but don't act.
    return BUCKET_WATCH
