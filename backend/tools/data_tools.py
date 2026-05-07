"""
backend/tools/data_tools.py — Fleet Analyst tools.

All seven tools follow the error contract:
  success → {"ok": True, "data": ...}
  failure → {"ok": False, "error": "<short>", "hint": "<what next>"}

Tools never raise to the agent — all exceptions are caught and returned.
Thresholds are read exclusively from classification.py — no inline numbers.
"""

from __future__ import annotations

import logging
from typing import Any

import numpy as np
from langchain_core.tools import tool

from backend.classification import (
    BUCKET_AT_RISK,
    BUCKET_LOW_CONFIDENCE,
    BUCKET_UNDERUTILIZED,
    classify,
    IPCStats,
)
from backend.data_loader import (
    fleet_date_range,
    get_daily_rows,
    get_ipc_stats,
    get_ipc_stats_map,
    get_stats_df,
)
from backend.persistence.db import insert_snapshot

logger = logging.getLogger(__name__)


# ── 1. load_fleet_snapshot ────────────────────────────────────────────────

@tool
def load_fleet_snapshot() -> dict[str, Any]:
    """Load a summary snapshot of the entire fleet.

    Returns bucket counts, factory breakdown, date range, and the 447-IPC
    data-quality count. Caches to the DB for audit. Cached in the data loader
    for the process lifetime.
    """
    try:
        df = get_stats_df()
        date_min, date_max = fleet_date_range()

        bucket_counts: dict[str, int] = df["bucket"].value_counts().to_dict()
        factory_counts: dict[str, int] = {
            str(k): int(v)
            for k, v in df["factory"].value_counts().items()
        }
        # why: surfacing cpu_specs_changed_count is the 447-IPC differentiator
        cpu_swapped_count = int((df["cpu_specs_seen"] > 1).sum())

        payload: dict[str, Any] = {
            "total_ipcs": int(len(df)),
            "bucket_counts": {k: int(v) for k, v in bucket_counts.items()},
            "factory_counts": factory_counts,
            "date_range": [date_min, date_max],
            "cpu_specs_changed_count": cpu_swapped_count,
            "note": (
                "cpu_specs_changed_count IPCs had their CpuMHz change mid-window "
                "and are classified LOW_CONFIDENCE — use flag_data_quality_issues() "
                "to list them."
            ),
        }
        # Persist to fleet_snapshots for audit trail
        insert_snapshot(payload)
        return {"ok": True, "data": payload}
    except Exception as exc:
        logger.exception("load_fleet_snapshot failed")
        return {"ok": False, "error": str(exc), "hint": "Check that the CSV is loaded correctly."}


# ── 2. query_ipc_metrics ──────────────────────────────────────────────────

@tool
def query_ipc_metrics(
    ipc_id: str,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    """Return daily metric rows for a single IPC.

    Args:
        ipc_id: IPC identifier (e.g. "ITLT4301")
        start_date: ISO date string YYYY-MM-DD, optional
        end_date:   ISO date string YYYY-MM-DD, optional

    Returns rows with fields: time, AvgValue, MinValue, MaxValue, CpuMHz,
    cpu_mhz_num, util_avg, util_max.
    """
    try:
        rows = get_daily_rows(ipc_id, start_date, end_date)
        if rows.empty:
            return {
                "ok": False,
                "error": f"IPC {ipc_id!r} not found or no rows in date range.",
                "hint": "Check the IPC ID against load_fleet_snapshot() output.",
            }
        cols = ["time", "AvgValue", "MinValue", "MaxValue", "CpuMHz", "cpu_mhz_num", "util_avg", "util_max"]
        available_cols = [c for c in cols if c in rows.columns]
        records = rows[available_cols].copy()
        records["time"] = records["time"].dt.strftime("%Y-%m-%d")
        return {"ok": True, "data": records.to_dict(orient="records")}
    except Exception as exc:
        logger.exception("query_ipc_metrics failed for %s", ipc_id)
        return {"ok": False, "error": str(exc), "hint": "Verify ipc_id and date format (YYYY-MM-DD)."}


# ── 3. segment_fleet ──────────────────────────────────────────────────────

@tool
def segment_fleet(factory: int | None = None) -> dict[str, Any]:
    """Segment the fleet by classification bucket.

    Args:
        factory: filter to a specific factory (1–5), or None for all factories.

    Returns a dict keyed by bucket name, each value a list of
    {ipc_id, factory, mean_avg_util, p95_peak_util, days_observed, cpu_mhz}.
    """
    try:
        df = get_stats_df()
        if factory is not None:
            df = df[df["factory"] == factory]

        result: dict[str, Any] = {}
        for bucket in df["bucket"].unique():
            sub = df[df["bucket"] == bucket][
                ["ipc_id", "factory", "mean_avg_util", "p95_peak_util", "days_observed", "cpu_mhz"]
            ].copy()
            sub["mean_avg_util"] = sub["mean_avg_util"].round(4)
            sub["p95_peak_util"] = sub["p95_peak_util"].round(4)
            result[bucket] = sub.to_dict(orient="records")

        counts = {b: len(v) for b, v in result.items()}
        return {"ok": True, "data": {"counts": counts, "segments": result}}
    except Exception as exc:
        logger.exception("segment_fleet failed")
        return {"ok": False, "error": str(exc), "hint": "factory must be an integer 1–5 or None."}


# ── 4. top_underutilized ──────────────────────────────────────────────────

@tool
def top_underutilized(n: int = 10, factory: int | None = None) -> dict[str, Any]:
    """Return the top-N most wasteful UNDERUTILIZED IPCs.

    Ranked by wasted MHz = (1 - mean_avg_util) * cpu_mhz descending.
    Excludes LOW_CONFIDENCE IPCs.

    Args:
        n:       number of results (default 10)
        factory: optional factory filter (1–5)
    """
    try:
        df = get_stats_df()
        df = df[df["bucket"] == BUCKET_UNDERUTILIZED]
        if factory is not None:
            df = df[df["factory"] == factory]

        if df.empty:
            return {"ok": True, "data": []}

        df = df.copy()
        # why: wasted_mhz is the right-sizing opportunity metric — pure MHz
        # without a price assumption (analytical honesty)
        df["wasted_mhz"] = ((1 - df["mean_avg_util"]) * df["cpu_mhz"]).astype(int)
        df = df.sort_values("wasted_mhz", ascending=False).head(n)

        cols = ["ipc_id", "factory", "mean_avg_util", "p95_peak_util", "days_observed", "cpu_mhz", "wasted_mhz"]
        records = df[cols].copy()
        records["mean_avg_util"] = records["mean_avg_util"].round(4)
        records["p95_peak_util"] = records["p95_peak_util"].round(4)
        return {"ok": True, "data": records.to_dict(orient="records")}
    except Exception as exc:
        logger.exception("top_underutilized failed")
        return {"ok": False, "error": str(exc), "hint": "n must be a positive integer; factory 1–5 or None."}


# ── 5. top_at_risk ────────────────────────────────────────────────────────

@tool
def top_at_risk(n: int = 10, factory: int | None = None) -> dict[str, Any]:
    """Return the top-N most stressed AT_RISK IPCs.

    Ranked by days_peak_over_80 desc, then mean_avg_util desc.

    Args:
        n:       number of results (default 10)
        factory: optional factory filter (1–5)
    """
    try:
        df = get_stats_df()
        df = df[df["bucket"] == BUCKET_AT_RISK]
        if factory is not None:
            df = df[df["factory"] == factory]

        if df.empty:
            return {"ok": True, "data": []}

        df = df.sort_values(
            ["days_peak_over_80", "mean_avg_util"],
            ascending=[False, False],
        ).head(n)

        cols = ["ipc_id", "factory", "mean_avg_util", "p95_peak_util", "days_peak_over_80", "cpu_mhz"]
        records = df[cols].copy()
        records["mean_avg_util"] = records["mean_avg_util"].round(4)
        records["p95_peak_util"] = records["p95_peak_util"].round(4)
        return {"ok": True, "data": records.to_dict(orient="records")}
    except Exception as exc:
        logger.exception("top_at_risk failed")
        return {"ok": False, "error": str(exc), "hint": "n must be a positive integer; factory 1–5 or None."}


# ── 6. flag_data_quality_issues ───────────────────────────────────────────

@tool
def flag_data_quality_issues() -> dict[str, Any]:
    """Return IPCs in LOW_CONFIDENCE because their CpuMHz changed mid-window.

    This is the 447-IPC differentiator: these IPCs had their CPU spec replaced
    between May and June 2021, making the utilisation ratios unreliable.
    They need manual investigation before any right-sizing action.
    """
    try:
        df = get_stats_df()
        # why: distinguish LOW_CONFIDENCE due to cpu spec change (the differentiator)
        # from LOW_CONFIDENCE due to insufficient observation days
        cpu_swapped = df[
            (df["bucket"] == BUCKET_LOW_CONFIDENCE) & (df["cpu_specs_seen"] > 1)
        ]
        low_days = df[
            (df["bucket"] == BUCKET_LOW_CONFIDENCE) & (df["cpu_specs_seen"] == 1)
        ]

        cpu_swapped_records = cpu_swapped[
            ["ipc_id", "factory", "cpu_specs_seen", "days_observed", "cpu_mhz"]
        ].to_dict(orient="records")

        return {
            "ok": True,
            "data": {
                "cpu_spec_changed": cpu_swapped_records,
                "cpu_spec_changed_count": len(cpu_swapped_records),
                "insufficient_days_count": len(low_days),
                "note": (
                    "cpu_spec_changed IPCs cannot be classified reliably — "
                    "CpuMHz changed at least once between May and June 2021. "
                    "Recommend manual hardware audit before any right-sizing."
                ),
            },
        }
    except Exception as exc:
        logger.exception("flag_data_quality_issues failed")
        return {"ok": False, "error": str(exc), "hint": "Load the fleet snapshot first."}


# ── 7. factory_summary ────────────────────────────────────────────────────

@tool
def factory_summary(factory: int) -> dict[str, Any]:
    """Return a per-factory aggregate summary.

    Includes: count per bucket, median utilisation, top-3 wasted-MHz IPCs.

    Args:
        factory: factory number (1–5)
    """
    try:
        df = get_stats_df()
        fdf = df[df["factory"] == factory]
        if fdf.empty:
            return {
                "ok": False,
                "error": f"No IPCs found for factory {factory}.",
                "hint": "Valid factories are 1–5.",
            }

        bucket_counts: dict[str, int] = {
            str(k): int(v) for k, v in fdf["bucket"].value_counts().items()
        }
        median_util = float(fdf["mean_avg_util"].median())

        # Top-3 wasted-MHz from UNDERUTILIZED bucket
        under = fdf[fdf["bucket"] == BUCKET_UNDERUTILIZED].copy()
        under["wasted_mhz"] = ((1 - under["mean_avg_util"]) * under["cpu_mhz"]).astype(int)
        top3 = under.sort_values("wasted_mhz", ascending=False).head(3)[
            ["ipc_id", "wasted_mhz", "mean_avg_util", "cpu_mhz"]
        ].to_dict(orient="records")

        return {
            "ok": True,
            "data": {
                "factory": factory,
                "total_ipcs": int(len(fdf)),
                "bucket_counts": bucket_counts,
                "median_mean_avg_util": round(median_util, 4),
                "top3_wasted_mhz": top3,
            },
        }
    except Exception as exc:
        logger.exception("factory_summary failed for factory %s", factory)
        return {"ok": False, "error": str(exc), "hint": "factory must be an integer 1–5."}
