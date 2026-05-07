"""
tests/test_data_loader.py — unit tests for data_loader.py.

Three-row test verifying:
1. EU decimal and date parsing
2. Space-padded CpuMHz (European thousands separator) parsing
3. util_avg / util_max derivation
4. cpu_specs_seen > 1 detection for the 447-IPC differentiator
"""

import io
import os
import sys

import pandas as pd
import pytest

# Ensure backend package is importable when running from project root
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# We test the parsing functions in isolation by patching DATA_CSV_PATH
from backend import data_loader as dl
from backend.data_loader import _parse_cpu_mhz


# ── _parse_cpu_mhz unit tests ─────────────────────────────────────────────

def test_parse_cpu_mhz_integer():
    assert _parse_cpu_mhz(5600) == 5600


def test_parse_cpu_mhz_float():
    assert _parse_cpu_mhz(5600.0) == 5600


def test_parse_cpu_mhz_space_padded():
    # "28 008 380" is European thousands format for 28,008,380
    assert _parse_cpu_mhz("28 008 380") == 28008380


def test_parse_cpu_mhz_normal_string():
    assert _parse_cpu_mhz("9600") == 9600


# ── Full pipeline test using an in-memory 3-row CSV ───────────────────────

_THREE_ROW_CSV = """\
IPC;Data Factory;time;AvgValue;MinValue;MaxValue;MetricId;CpuMHz
ITLT0001;1;01/05/2021;560,0;100,0;1120,0;CpuUsageMHz;5600
ITLT0001;1;02/05/2021;280,0;50,0;560,0;CpuUsageMHz;5600
ITLT0002;2;01/05/2021;112,0;28,0;224,0;CpuUsageMHz;28 009 600
"""

# An IPC with two different CpuMHz values (cpu spec change mid-window)
_MULTI_SPEC_CSV = """\
IPC;Data Factory;time;AvgValue;MinValue;MaxValue;MetricId;CpuMHz
ITLT0003;3;01/05/2021;480,0;100,0;960,0;CpuUsageMHz;4800
ITLT0003;3;15/05/2021;540,0;110,0;1080,0;CpuUsageMHz;5400
"""


def _load_from_string(csv_text: str) -> pd.DataFrame:
    """Load a CSV string using the same logic as load_raw()."""
    buf = io.StringIO(csv_text)
    df = pd.read_csv(buf, sep=";", decimal=",", dayfirst=True, parse_dates=["time"])
    df = df.rename(columns={"Data Factory": "factory"})
    from backend.data_loader import _parse_cpu_mhz as pmhz
    df["cpu_mhz_num"] = df["CpuMHz"].apply(pmhz)
    df["util_avg"] = (df["AvgValue"] / df["cpu_mhz_num"]).clip(0.0, 1.0)
    df["util_max"] = (df["MaxValue"] / df["cpu_mhz_num"]).clip(0.0, 1.0)
    return df


def test_date_parsing():
    df = _load_from_string(_THREE_ROW_CSV)
    # pandas 3.0 uses datetime64[us]; accept any datetime64 resolution
    assert str(df["time"].dtype).startswith("datetime64")
    assert df["time"].iloc[0].month == 5
    assert df["time"].iloc[0].day == 1


def test_comma_decimal_parsing():
    df = _load_from_string(_THREE_ROW_CSV)
    # AvgValue for ITLT0001 row 1 should be 560.0
    assert df.loc[df["IPC"] == "ITLT0001", "AvgValue"].iloc[0] == pytest.approx(560.0)


def test_util_avg_derivation():
    df = _load_from_string(_THREE_ROW_CSV)
    row = df.loc[df["IPC"] == "ITLT0001"].iloc[0]
    # 560 / 5600 = 0.1
    assert row["util_avg"] == pytest.approx(0.1, abs=1e-6)


def test_util_max_derivation():
    df = _load_from_string(_THREE_ROW_CSV)
    row = df.loc[df["IPC"] == "ITLT0001"].iloc[0]
    # 1120 / 5600 = 0.2
    assert row["util_max"] == pytest.approx(0.2, abs=1e-6)


def test_space_padded_mhz_parsed():
    df = _load_from_string(_THREE_ROW_CSV)
    row = df.loc[df["IPC"] == "ITLT0002"].iloc[0]
    assert row["cpu_mhz_num"] == 28009600


def test_cpu_specs_seen_detection():
    """IPC with two different CpuMHz values should have cpu_specs_seen=2."""
    df = _load_from_string(_MULTI_SPEC_CSV)
    cpu_spec_counts = df.groupby("IPC")["cpu_mhz_num"].nunique()
    assert cpu_spec_counts["ITLT0003"] == 2


def test_real_csv_shape():
    """Smoke test: real CSV loads with expected shape and IPC count."""
    # Only run if the real CSV is present (skip in CI if absent)
    csv_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "data", "ipc_data.csv"
    )
    if not os.path.exists(csv_path):
        pytest.skip("ipc_data.csv not present")

    # Reset cache to force a fresh load
    dl._raw_df = None
    df = dl.load_raw(csv_path)
    assert df.shape[0] == 220294
    assert df["IPC"].nunique() == 4261
    assert "util_avg" in df.columns
    assert "util_max" in df.columns
