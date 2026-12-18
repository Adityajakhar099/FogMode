"""Category A — Real historical railway data tests against the downloaded 14-day Parquet slice.

Skips cleanly when `data/historical/2026-10-10_14d/` is not present (e.g. CI without large data files).
Uses real post-run NTES/CRIS data (`pjay-in/indian-railways-delays`, config `2026-10-10_`, CC BY 4.0).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from tools.historical_validation.baselines import (
    assign_run_level_chronological_splits,
    compute_historical_baselines,
    verify_no_run_leakage,
)
from tools.historical_validation.schema import validate_arrow_schema

SLICE_DIR = Path(__file__).resolve().parents[1] / "data" / "historical" / "2026-10-10_14d"
MANIFEST_PATH = SLICE_DIR / "manifest.json"


@pytest.mark.skipif(not MANIFEST_PATH.exists(), reason="Real historical 14-day slice not downloaded locally")
def test_real_historical_14d_manifest_schema_and_leakage_free_baselines():
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    files = manifest.get("files") or []
    assert len(files) >= 14

    # 1. Verify SHA-256 checksum & strict IST Arrow schema for every file
    parquet_paths = []
    for entry in files:
        rel = entry.get("relativePath") or entry.get("filename") or Path(entry["path"]).name
        p = SLICE_DIR / rel
        assert p.exists(), f"Missing file: {rel}"
        expected_sha = entry.get("sha256")
        if expected_sha:
            actual_sha = hashlib.sha256(p.read_bytes()).hexdigest()
            assert actual_sha == expected_sha, f"SHA-256 mismatch for {rel}"
        schema = pq.read_schema(p)
        ok, errs = validate_arrow_schema(schema)
        assert ok, f"Schema validation failed for {rel}: {errs}"
        parquet_paths.append(p)

    # 2. Load a bounded subset of columns from the first 8 files (fast & deterministic)
    cols = [
        "train_number",
        "start_date",
        "station_code",
        "status",
        "arrival_reported",
        "arrival_delay_min",
        "scheduled_arrival",
    ]
    rows = []
    for p in sorted(parquet_paths)[:8]:
        tbl = pq.read_table(p, columns=cols)
        rows.extend(tbl.to_pylist())
    assert len(rows) > 100_000

    # 3. Verify run-level chronological split produces zero train-run leakage
    split = assign_run_level_chronological_splits(rows, train_frac=0.50, val_frac=0.20, embargo_days=1, right_censor_days=2)
    clean, conflicts = verify_no_run_leakage(rows, split["assignments"])
    assert clean, f"Train-run leakage detected: {conflicts[:5]}"

    # 4. Compute baselines strictly on train split (no val/test rows)
    train_rows = [r for r, lbl in zip(rows, split["assignments"]) if lbl == "train"]
    assert len(train_rows) > 0
    baselines = compute_historical_baselines(train_rows)
    assert baselines["isCalibrated"] is False
    assert baselines["rowsUsed"] > 0
    assert baselines["overall"]["medianMin"] is not None
    assert len(baselines["byTrain"]) > 100
