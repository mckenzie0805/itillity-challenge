"""
backend/data_loader.py — loads and caches the IPC fleet CSV.

Key responsibilities:
1. Parse EU formats (semicolon separator, comma decimal, dd/mm/yyyy dates).
2. Normalise CpuMHz: some cells contain European thousands-separator formatted
   numbers (e.g. "28 008 380") — remove spaces and parse as int. This gives
   the raw CpuMHz value per row.
3. Detect IPCs whose CpuMHz changed across the window (cpu_specs_seen > 1).
   These are the 447-IPC differentiator that most candidates miss.
4. Derive per-row util_avg = AvgValue / cpu_mhz_num and
                  util_max = MaxValue / cpu_mhz_num.
5. Build a per-IPC IPCStats summary used by every classification call.
6. Cache everything for the process lifetime via module-level singleton.

See docs/adr/0001-threshold-heuristic.md.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from backend.classification import (
    IPCStats,
    RISK_PEAK_THRESHOLD,
    classify,
)
from backend.config import DATA_CSV_PATH

logger = logging.getLogger(__name__)

# ── Module-level cache ────────────────────────────────────────────────────
_raw_df: pd.DataFrame | None = None
_stats_df: pd.DataFrame | None = None  # one row per IPC
_ipc_stats_map: dict[str, IPCStats] | None = None  # ipc_id → IPCStats
_load_lock = threading.Lock()  # prevents duplicate loads when tools run concurrently


def _parse_cpu_mhz(value: Any) -> int:
    """Parse a CpuMHz cell to an integer.

    Handles:
    - Normal integers: 5600 → 5600
    - European thousands-separator strings: "28 008 380" → 28008380
    - Numeric values that pandas already parsed as int/float
    """
    if isinstance(value, (int, float)):
        return int(value)
    s = str(value).replace(" ", "")
    try:
        return int(s)
    except ValueError:
        logger.warning("Unparseable CpuMHz value %r — defaulting to 1", value)
        return 1  # sentinel: util will be >> 1, triggers LOW_CONFIDENCE or AT_RISK


def load_raw(path: str | None = None) -> pd.DataFrame:
    """Load and return the raw daily-row DataFrame (one row per IPC-day).

    Idempotent: returns the cached copy after the first call.
    """
    global _raw_df
    if _raw_df is not None:
        return _raw_df

    with _load_lock:
        # Double-checked locking — re-check after acquiring the lock
        if _raw_df is not None:
            return _raw_df

        csv_path = path or DATA_CSV_PATH
        logger.info("Loading IPC CSV from %s", csv_path)

        df = pd.read_csv(
            csv_path,
            sep=";",
            decimal=",",
            # why: dayfirst=True handles dd/mm/yyyy format in the 'time' column
            dayfirst=True,
            parse_dates=["time"],
        )

        # ── Normalise column names ────────────────────────────────────────────
        df = df.rename(columns={"Data Factory": "factory"})

        # ── Parse CpuMHz ─────────────────────────────────────────────────────
        # why: space-padded European thousands format must become an int before
        # any arithmetic. Store as cpu_mhz_num to distinguish from raw column.
        df["cpu_mhz_num"] = df["CpuMHz"].apply(_parse_cpu_mhz)

        # ── Derive utilisation ratios ─────────────────────────────────────────
        # Clamp to [0, 1] — TurboBoost or measurement artefacts can push above 1.
        # why: ADR 0001 notes p95(peak_util) > 100% is a known quirk; capping
        # prevents rule misfires in the classifier.
        df["util_avg"] = (df["AvgValue"] / df["cpu_mhz_num"]).clip(0.0, 1.0)
        df["util_max"] = (df["MaxValue"] / df["cpu_mhz_num"]).clip(0.0, 1.0)

        logger.info(
            "Raw CSV loaded: %d rows, %d IPCs, factories %s",
            len(df),
            df["IPC"].nunique(),
            sorted(df["factory"].unique()),
        )
        _raw_df = df

    return _raw_df


def _build_ipc_stats(df: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, IPCStats]]:
    """Aggregate daily rows into one IPCStats record per IPC.

    Returns:
        stats_df   — pandas DataFrame with one row per IPC (for vectorised ops)
        stats_map  — dict[ipc_id, IPCStats] for O(1) per-IPC lookup
    """
    logger.info("Building per-IPC stats (this runs once per process)...")

    # ── Count distinct CpuMHz values per IPC ─────────────────────────────
    # why: an IPC with >1 distinct value had its CPU spec changed mid-window —
    # the denominator for utilisation is inconsistent → LOW_CONFIDENCE.
    # This is the 447-IPC differentiator.
    cpu_spec_counts = (
        df.groupby("IPC")["cpu_mhz_num"]
        .nunique()
        .rename("cpu_specs_seen")
    )

    # ── Per-IPC max CpuMHz (take max of any multi-spec IPCs) ──────────────
    # why: the PLAN specifies "take max" for the cpu_mhz_num used in wasted-
    # MHz ranking and headroom calculations.
    cpu_mhz_max = df.groupby("IPC")["cpu_mhz_num"].max().rename("cpu_mhz")

    # ── Core aggregation ──────────────────────────────────────────────────
    agg = df.groupby("IPC").agg(
        factory=("factory", "first"),
        days_observed=("time", "nunique"),
        mean_avg_util=("util_avg", "mean"),
        # why: p95 of daily peaks, NOT max — filters one-off anomalies while
        # catching IPCs that regularly spike. See ADR 0001.
        p95_peak_util=("util_max", lambda x: float(np.percentile(x, 95))),
        days_peak_over_80=("util_max", lambda x: int((x > RISK_PEAK_THRESHOLD).sum())),
    )

    stats_df = agg.join(cpu_spec_counts).join(cpu_mhz_max).reset_index()
    stats_df = stats_df.rename(columns={"IPC": "ipc_id"})

    # ── Add classification label ──────────────────────────────────────────
    def _classify_row(row: pd.Series) -> str:
        return classify(
            IPCStats(
                ipc_id=row["ipc_id"],
                factory=int(row["factory"]),
                days_observed=int(row["days_observed"]),
                cpu_specs_seen=int(row["cpu_specs_seen"]),
                mean_avg_util=float(row["mean_avg_util"]),
                p95_peak_util=float(row["p95_peak_util"]),
                days_peak_over_80=int(row["days_peak_over_80"]),
                cpu_mhz=int(row["cpu_mhz"]),
            )
        )

    stats_df["bucket"] = stats_df.apply(_classify_row, axis=1)

    # ── Build the fast-lookup dict ────────────────────────────────────────
    stats_map: dict[str, IPCStats] = {
        row["ipc_id"]: IPCStats(
            ipc_id=row["ipc_id"],
            factory=int(row["factory"]),
            days_observed=int(row["days_observed"]),
            cpu_specs_seen=int(row["cpu_specs_seen"]),
            mean_avg_util=float(row["mean_avg_util"]),
            p95_peak_util=float(row["p95_peak_util"]),
            days_peak_over_80=int(row["days_peak_over_80"]),
            cpu_mhz=int(row["cpu_mhz"]),
        )
        for _, row in stats_df.iterrows()
    }

    logger.info(
        "IPC stats built: %d IPCs | buckets: %s",
        len(stats_df),
        stats_df["bucket"].value_counts().to_dict(),
    )
    return stats_df, stats_map


def get_stats_df() -> pd.DataFrame:
    """Return the per-IPC summary DataFrame (one row per IPC). Cached."""
    global _stats_df, _ipc_stats_map
    if _stats_df is not None:
        return _stats_df
    with _load_lock:
        if _stats_df is not None:
            return _stats_df
        df = load_raw()
        _stats_df, _ipc_stats_map = _build_ipc_stats(df)
    return _stats_df


def get_ipc_stats_map() -> dict[str, IPCStats]:
    """Return the ipc_id → IPCStats dict. Cached."""
    global _stats_df, _ipc_stats_map
    if _ipc_stats_map is not None:
        return _ipc_stats_map
    with _load_lock:
        if _ipc_stats_map is not None:
            return _ipc_stats_map
        df = load_raw()
        _stats_df, _ipc_stats_map = _build_ipc_stats(df)
    return _ipc_stats_map


def get_ipc_stats(ipc_id: str) -> IPCStats | None:
    """Return IPCStats for a single IPC, or None if not found."""
    return get_ipc_stats_map().get(ipc_id)


def get_daily_rows(
    ipc_id: str,
    start_date: str | None = None,
    end_date: str | None = None,
) -> pd.DataFrame:
    """Return daily rows for one IPC, optionally filtered by date range.

    Dates should be ISO format (YYYY-MM-DD) if provided.
    """
    df = load_raw()
    sub = df[df["IPC"] == ipc_id].copy()
    if start_date:
        sub = sub[sub["time"] >= pd.Timestamp(start_date)]
    if end_date:
        sub = sub[sub["time"] <= pd.Timestamp(end_date)]
    return sub.sort_values("time")


def fleet_date_range() -> tuple[str, str]:
    """Return (min_date, max_date) as ISO strings from the loaded data."""
    df = load_raw()
    return (
        df["time"].min().strftime("%Y-%m-%d"),
        df["time"].max().strftime("%Y-%m-%d"),
    )
