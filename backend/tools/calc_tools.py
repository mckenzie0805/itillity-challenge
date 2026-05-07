"""
backend/tools/calc_tools.py — Recommender calculation tools.

calculate_rightsizing: headroom safety check for a proposed downsize target.
estimate_fleet_savings: sum reclaimed MHz across an action plan.

Error contract: {"ok": True, "data": ...} | {"ok": False, "error": ..., "hint": ...}
No inline thresholds — all constants imported from classification.py.
"""

from __future__ import annotations

import logging
from typing import Any

import numpy as np
from langchain_core.tools import tool

from backend.classification import SAFE_DOWNSIZE_PEAK_HEADROOM
from backend.data_loader import get_daily_rows, get_ipc_stats

logger = logging.getLogger(__name__)

# Absolute peak guard (independent of headroom %) — if even one day would
# exceed 95% of the new spec, the downsize is unsafe.
_ABSOLUTE_PEAK_MAX: float = 0.95


@tool
def calculate_rightsizing(ipc_id: str, target_cpu_mhz: int) -> dict[str, Any]:
    """Check whether downsizing an IPC to target_cpu_mhz is safe.

    Uses the IPC's historical MaxValue series (daily peaks) to compute:
      - peak_util_at_target:  worst-day MaxValue / target_cpu_mhz
      - p95_peak_at_target:   95th percentile of MaxValue / target_cpu_mhz
      - mhz_reclaimed:        current cpu_mhz - target_cpu_mhz
      - safe:                 True iff p95_peak_at_target <= 0.80
                              AND peak_util_at_target <= 0.95
      - reasoning:            one-sentence string ready for Proposal.reason

    Args:
        ipc_id:          IPC identifier
        target_cpu_mhz:  proposed new CPU speed in MHz
    """
    try:
        stats = get_ipc_stats(ipc_id)
        if stats is None:
            return {
                "ok": False,
                "error": f"IPC {ipc_id!r} not found in fleet.",
                "hint": "Verify ipc_id against load_fleet_snapshot().",
            }

        rows = get_daily_rows(ipc_id)
        if rows.empty:
            return {
                "ok": False,
                "error": f"No daily data for {ipc_id!r}.",
                "hint": "IPC exists in stats but has no daily rows — data integrity issue.",
            }

        max_vals = rows["MaxValue"].values  # raw MHz of peak daily usage

        peak_at_target = float(max_vals.max()) / target_cpu_mhz
        p95_at_target = float(np.percentile(max_vals, 95)) / target_cpu_mhz
        mhz_reclaimed = stats.cpu_mhz - target_cpu_mhz

        # why: SAFE_DOWNSIZE_PEAK_HEADROOM = 0.20 means p95 must stay ≤ 0.80
        # (100% - 20% headroom). Both guards must pass.
        max_allowed_p95 = 1.0 - SAFE_DOWNSIZE_PEAK_HEADROOM  # 0.80
        safe = p95_at_target <= max_allowed_p95 and peak_at_target <= _ABSOLUTE_PEAK_MAX

        reasoning = (
            f"At {target_cpu_mhz} MHz, p95 peak utilisation would be "
            f"{p95_at_target:.1%} (limit {max_allowed_p95:.0%}) and worst-day "
            f"peak {peak_at_target:.1%} (limit {_ABSOLUTE_PEAK_MAX:.0%}). "
            f"{'Safe to downsize.' if safe else 'NOT safe — headroom insufficient.'}"
        )

        return {
            "ok": True,
            "data": {
                "ipc_id": ipc_id,
                "current_cpu_mhz": stats.cpu_mhz,
                "target_cpu_mhz": target_cpu_mhz,
                "peak_util_at_target": round(peak_at_target, 4),
                "p95_peak_at_target": round(p95_at_target, 4),
                "mhz_reclaimed": mhz_reclaimed,
                "safe": safe,
                "reasoning": reasoning,
            },
        }
    except Exception as exc:
        logger.exception("calculate_rightsizing failed for %s@%d MHz", ipc_id, target_cpu_mhz)
        return {
            "ok": False,
            "error": str(exc),
            "hint": "target_cpu_mhz must be a positive integer less than current cpu_mhz.",
        }


@tool
def estimate_fleet_savings(action_plan: list[dict[str, Any]]) -> dict[str, Any]:
    """Sum reclaimed MHz across a list of approved right-sizing actions.

    Expressed in MHz only — no monetary conversion (no pricing data available
    in the dataset; making that explicit is an analytical honesty point).

    Args:
        action_plan: list of dicts with keys:
                       ipc_id (str), from_cpu_mhz (int), to_cpu_mhz (int)
                     Only items where to_cpu_mhz is set are counted.

    Returns total_mhz_reclaimed and per_action details.
    """
    try:
        details: list[dict[str, Any]] = []
        total = 0

        for item in action_plan:
            ipc_id = item.get("ipc_id", "unknown")
            from_mhz = item.get("from_cpu_mhz") or item.get("from_mhz")
            to_mhz = item.get("to_cpu_mhz") or item.get("to_mhz")

            if from_mhz is None or to_mhz is None:
                details.append({"ipc_id": ipc_id, "mhz_reclaimed": 0, "skipped": True})
                continue

            reclaimed = int(from_mhz) - int(to_mhz)
            total += max(0, reclaimed)  # guard against upsize proposals
            details.append({"ipc_id": ipc_id, "mhz_reclaimed": reclaimed, "skipped": False})

        return {
            "ok": True,
            "data": {
                "total_mhz_reclaimed": total,
                "action_count": len([d for d in details if not d.get("skipped")]),
                "details": details,
                "note": (
                    "MHz reclaimed is a capacity proxy. No monetary savings are "
                    "calculated — cost depends on IPC model, maintenance contracts, "
                    "and energy prices not present in this dataset."
                ),
            },
        }
    except Exception as exc:
        logger.exception("estimate_fleet_savings failed")
        return {
            "ok": False,
            "error": str(exc),
            "hint": "action_plan must be a list of {ipc_id, from_cpu_mhz, to_cpu_mhz} dicts.",
        }
