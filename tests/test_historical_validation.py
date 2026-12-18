"""Unit tests for the offline Phase 6D.2 historical validation pipeline.

NOTE: These tests construct tiny SYNTHETIC Parquet fixtures solely to verify pipeline
logic, schema enforcement, timezone handling, and leakage guards. They are NOT
historical validation evidence.
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.historical_validation import IST, IST_OFFSET_SECONDS
from tools.historical_validation.cli import run_pipeline
from tools.historical_validation.ingest import (
    compute_date_coverage,
    download_sample_files,
    inspect_and_load,
    storage_estimate,
)
from tools.historical_validation.metrics import (
    compute_predictive_metrics,
    summarize_connection_outcomes,
    summarize_delays,
    summarize_durations,
    summarize_margins,
)
from tools.historical_validation.outcomes import (
    assert_no_post_run_leakage,
    assign_chronological_splits,
    discover_connection_pairs,
    evaluate_connection_pair,
    extract_delay_outcomes,
    match_journeys,
)
from tools.historical_validation.schema import is_ist_tz_string, validate_arrow_schema

CANONICAL_SCHEMA = pa.schema([
    pa.field("train_number", pa.string()),
    pa.field("train_name", pa.string()),
    pa.field("category", pa.string()),
    pa.field("start_date", pa.date32()),
    pa.field("status", pa.string()),
    pa.field("seq", pa.int16()),
    pa.field("station_code", pa.string()),
    pa.field("scheduled_arrival", pa.timestamp("ms", tz="+05:30")),
    pa.field("scheduled_departure", pa.timestamp("ms", tz="+05:30")),
    pa.field("actual_arrival", pa.timestamp("ms", tz="+05:30")),
    pa.field("actual_departure", pa.timestamp("ms", tz="+05:30")),
    pa.field("arrival_reported", pa.bool_()),
    pa.field("departure_reported", pa.bool_()),
    pa.field("arrival_delay_min", pa.int32()),
    pa.field("departure_delay_min", pa.int32()),
    pa.field("run_quality", pa.float32()),
])


def _ist(y: int, m: int, d: int, hh: int, mm: int) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=IST)


def _row(**overrides: Any) -> Dict[str, Any]:
    base: Dict[str, Any] = {
        "train_number": "00131",
        "train_name": "TEST SPL",
        "category": "SPL",
        "start_date": date(2026, 10, 10),
        "status": "completed",
        "seq": 2,
        "station_code": "CNB",
        "scheduled_arrival": _ist(2026, 10, 10, 14, 0),
        "scheduled_departure": _ist(2026, 10, 10, 14, 10),
        "actual_arrival": _ist(2026, 10, 10, 14, 15),
        "actual_departure": _ist(2026, 10, 10, 14, 25),
        "arrival_reported": True,
        "departure_reported": True,
        "arrival_delay_min": 15,
        "departure_delay_min": 15,
        "run_quality": 1.0,
    }
    base.update(overrides)
    return base


def _write_parquet(path: Path, rows: List[Dict[str, Any]], schema: pa.Schema = CANONICAL_SCHEMA) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cols = {f.name: [r.get(f.name) for r in rows] for f in schema}
    table = pa.table(cols, schema=schema)
    pq.write_table(table, path)
    return path


def test_ist_timezone_preservation_and_schema_rejection(tmp_path: Path):
    assert is_ist_tz_string("+05:30") is True
    assert is_ist_tz_string("Asia/Kolkata") is True
    assert is_ist_tz_string(None) is False
    assert is_ist_tz_string("UTC") is False

    # Valid IST file preserves +05:30 offset and zero-padded train_number
    p_ok = _write_parquet(tmp_path / "2026-10-10.parquet", [_row(train_number="00131")])
    rows, _, q = inspect_and_load([p_ok])
    assert q["fileErrors"] == []
    assert len(rows) == 1
    assert rows[0]["train_number"] == "00131"
    assert isinstance(rows[0]["train_number"], str)
    assert rows[0]["scheduled_arrival"].tzinfo is not None
    assert int(rows[0]["scheduled_arrival"].utcoffset().total_seconds()) == IST_OFFSET_SECONDS

    # Naive timestamp schema is REJECTED (never silently converted)
    naive_schema = CANONICAL_SCHEMA.set(7, pa.field("scheduled_arrival", pa.timestamp("ms")))
    ok, errs = validate_arrow_schema(naive_schema)
    assert not ok
    assert any("naive" in e.lower() for e in errs)

    # UTC timestamp schema is REJECTED
    utc_schema = CANONICAL_SCHEMA.set(7, pa.field("scheduled_arrival", pa.timestamp("ms", tz="UTC")))
    ok_u, errs_u = validate_arrow_schema(utc_schema)
    assert not ok_u
    assert any("UTC" in e for e in errs_u)

    # Integer train_number schema is REJECTED (would drop leading zeros)
    int_schema = CANONICAL_SCHEMA.set(0, pa.field("train_number", pa.int64()))
    ok_i, errs_i = validate_arrow_schema(int_schema)
    assert not ok_i
    assert any("leading zeros" in e for e in errs_i)

    # Dictionary-encoded string train_number (used in real HF Parquet files) is ACCEPTED
    dict_schema = CANONICAL_SCHEMA.set(0, pa.field("train_number", pa.dictionary(pa.int32(), pa.string())))
    ok_d, errs_d = validate_arrow_schema(dict_schema)
    assert ok_d and errs_d == []


def test_empty_malformed_duplicates_and_date_coverage(tmp_path: Path):
    p_empty = _write_parquet(tmp_path / "2026-10-10.parquet", [])
    p_bad = tmp_path / "2026-10-11.parquet"
    p_bad.write_bytes(b"not a parquet file")
    p_dup = _write_parquet(
        tmp_path / "2026-10-13.parquet",
        [
            _row(train_number="12424", seq=2),
            _row(train_number="12424", seq=2),  # duplicate (train_number, start_date, seq)
            _row(train_number="12424", seq=3, actual_arrival=_ist(2026, 10, 10, 15, 0), actual_departure=_ist(2026, 10, 10, 14, 50), arrival_delay_min=None, departure_delay_min=None),
            _row(train_number="12424", seq=4, arrival_delay_min=999),  # delay mismatch
        ],
    )
    rows, _, q = inspect_and_load([p_empty, p_bad, p_dup], station_catalog={"CNB", "PRYJ"})
    assert len(rows) == 1
    assert q["exclusionCounts"]["malformed_parquet"] == 1
    assert q["exclusionCounts"]["duplicate_row"] == 1
    assert q["exclusionCounts"]["non_monotonic_stop_times"] == 1
    assert q["exclusionCounts"]["arrival_delay_mismatch"] == 1
    assert q["dateCoverage"]["missingFileDates"] == ["2026-10-12"]
    assert q["stationMatching"]["matchedStations"] == ["CNB"]
    assert q["stationMatching"]["missingCatalogStations"] == ["PRYJ"]


def test_reported_vs_estimated_missing_and_non_completed_statuses(tmp_path: Path):
    p = _write_parquet(
        tmp_path / "2026-10-10.parquet",
        [
            _row(train_number="00101", seq=1, scheduled_arrival=None, actual_arrival=None, arrival_reported=False, arrival_delay_min=None),  # origin null
            _row(train_number="00101", seq=2, arrival_reported=False),  # estimated
            _row(train_number="00101", seq=3, actual_arrival=None, arrival_reported=False, arrival_delay_min=None),  # missing actual
            _row(train_number="00102", seq=2, status="cancelled"),
            _row(train_number="00103", seq=2, status="partially cancelled"),
            _row(train_number="00104", seq=2, status="diverted"),
            _row(train_number="00105", seq=2, status="incomplete"),
        ],
    )
    rows, _, q = inspect_and_load([p])
    assert q["statusDistribution"]["completed"] == 3
    assert q["statusDistribution"]["cancelled"] == 1
    assert q["statusDistribution"]["partially_cancelled"] == 1
    assert q["statusDistribution"]["diverted"] == 1
    assert q["statusDistribution"]["incomplete"] == 1
    assert q["observationCounts"]["arrival_null_actual"] == 2
    assert q["observationCounts"]["arrival_estimated"] == 1

    delays = extract_delay_outcomes(rows)
    assert len(delays["arrival_reported_completed"]) == 0
    assert len(delays["arrival_estimated_completed"]) == 1
    assert len(delays["arrival_missing_or_null"]) == 1
    assert len(delays["non_completed"]) == 4


def test_connection_outcomes_mct_boundaries_cross_midnight_and_service_date():
    # Overnight inbound train started 2026-10-09, arrives CNB 2026-10-10 23:40 IST (service date = Oct 10!)
    inbound = _row(
        train_number="12424",
        start_date=date(2026, 10, 9),
        station_code="CNB",
        scheduled_arrival=_ist(2026, 10, 10, 23, 40),
        actual_arrival=_ist(2026, 10, 11, 0, 10),
        arrival_delay_min=30,
        scheduled_departure=None,
        actual_departure=None,
        departure_delay_min=None,
        arrival_reported=True,
    )
    # Outbound departs CNB 2026-10-11 00:30 IST (crosses midnight; service date = Oct 11)
    outbound_exact = _row(
        train_number="00418",
        start_date=date(2026, 10, 11),
        station_code="CNB",
        scheduled_arrival=None,
        actual_arrival=None,
        arrival_delay_min=None,
        scheduled_departure=_ist(2026, 10, 11, 0, 30),
        actual_departure=_ist(2026, 10, 11, 0, 30),
        departure_delay_min=0,
        departure_reported=True,
    )
    # Exact MCT boundary: actual_gap = 20m, mct = 20m -> margin = 0 -> SUCCESSFUL
    res_ok = evaluate_connection_pair(inbound, outbound_exact, mct_min=20.0)
    assert res_ok["crosses_midnight"] is True
    assert res_ok["gap_min"] == 50.0
    assert res_ok["actual_margin_min"] == 0.0
    assert res_ok["outcome"] == "SUCCESSFUL"
    assert res_ok["is_primary"] is True

    # 1 minute under MCT: actual_gap = 20m, mct = 21m -> margin = -1 -> MISSED
    res_miss = evaluate_connection_pair(inbound, outbound_exact, mct_min=21.0)
    assert res_miss["actual_margin_min"] == -1.0
    assert res_miss["outcome"] == "MISSED"

    # Missing actual time is EXCLUDED — NEVER proof of MISSED
    in_missing = {**inbound, "actual_arrival": None, "arrival_delay_min": None}
    res_m = evaluate_connection_pair(in_missing, outbound_exact, mct_min=20.0)
    assert res_m["outcome"] == "EXCLUDED"
    assert res_m["exclusion_reason"] == "missing_inbound_actual"

    # Estimated actual time excluded from primary cohort
    out_est = {**outbound_exact, "departure_reported": False}
    res_e = evaluate_connection_pair(inbound, out_est, mct_min=20.0)
    assert res_e["outcome"] == "EXCLUDED"
    assert res_e["exclusion_reason"] == "estimated_outbound_actual"

    # Cancelled inbound -> DISRUPTED_EXCLUDED
    in_canc = {**inbound, "status": "cancelled"}
    res_c = evaluate_connection_pair(in_canc, outbound_exact, mct_min=20.0)
    assert res_c["outcome"] == "DISRUPTED_EXCLUDED"
    assert res_c["exclusion_reason"] == "inbound_cancelled"

    # Service-date matching finds inbound by transfer_date=Oct 10 (NOT start_date=Oct 9!)
    matched = match_journeys(
        [inbound, outbound_exact],
        [{"inbound_train": "12424", "outbound_train": "00418", "station": "CNB", "transfer_date": "2026-10-10", "crosses_midnight": True, "mct_min": 20.0}],
    )
    assert matched[0]["outcome"] == "SUCCESSFUL"
    assert matched[0]["outbound_train"] == "00418"


def test_leakage_guard_chronological_split_embargo_and_right_censoring():
    # Clean pre-run feature dict passes
    assert_no_post_run_leakage({"train_number": "12424", "gap_min": 45, "mct_min": 20})
    # Post-run leakage columns raise ValueError
    for bad_col in ("actual_arrival", "arrival_delay_min", "status", "run_quality", "missed"):
        with pytest.raises(ValueError, match="leakage"):
            assert_no_post_run_leakage({"gap_min": 45, bad_col: 1})

    # Predictive metrics are BLOCKED unless source == independent_archived_predictions
    blocked = compute_predictive_metrics([1, 0], [1, 0], prediction_source="post_run_retrospective")
    assert blocked["status"] == "BLOCKED"
    allowed = compute_predictive_metrics([1, 0, 1, 0], [1, 1, 0, 0], probabilities=[0.9, 0.2, 0.3, 0.1], prediction_source="independent_archived_predictions")
    assert allowed["status"] == "OK"
    assert allowed["precision"] == 0.5
    assert allowed["recall"] == 0.5
    assert allowed["falsePositiveRate"] == 0.5
    assert allowed["falseNegativeRate"] == 0.5
    assert allowed["brierScore"] is not None

    # 30 calendar days: Oct 1 .. Oct 30, right_censor_days=3 -> Oct 28,29,30 excluded; embargo=2 between splits
    recs = [{"transfer_date": date(2026, 10, 1) + timedelta(days=i)} for i in range(30)]
    sp = assign_chronological_splits(recs, embargo_days=2, right_censor_days=3)
    assert sp["counts"]["excluded_right_censored"] == 3
    assert sp["boundaries"]["rightCensorCutoffInclusive"] == "2026-10-27"
    assert sp["counts"]["embargo"] == 4  # 2 between train/val + 2 between val/test
    train_d = sp["boundaries"]["trainDates"]
    val_d = sp["boundaries"]["valDates"]
    test_d = sp["boundaries"]["testDates"]
    assert (date.fromisoformat(val_d[0]) - date.fromisoformat(train_d[-1])).days == 3  # 2 embargo days between
    assert (date.fromisoformat(test_d[0]) - date.fromisoformat(val_d[-1])).days == 3


def test_download_sample_cap_and_end_to_end_cli(tmp_path: Path):
    est = storage_estimate()
    assert est["config"] == "2026-10-10_"
    assert est["estimatedTotalFiles"] == 67

    with pytest.raises(ValueError, match="small-sample cap"):
        download_sample_files([f"2026-10-{d:02d}" for d in range(10, 20)], tmp_path / "dl", max_files=3)

    data_dir = tmp_path / "data"
    out_dir = tmp_path / "reports"
    _write_parquet(
        data_dir / "2026-10-10.parquet",
        [
            _row(train_number="12424", seq=2, scheduled_arrival=_ist(2026, 10, 10, 14, 0), actual_arrival=_ist(2026, 10, 10, 14, 5), arrival_delay_min=5, scheduled_departure=None, actual_departure=None, departure_delay_min=None),
            _row(train_number="12418", seq=2, scheduled_arrival=None, actual_arrival=None, arrival_delay_min=None, scheduled_departure=_ist(2026, 10, 10, 14, 45), actual_departure=_ist(2026, 10, 10, 14, 45), departure_delay_min=0),
        ],
    )
    report = run_pipeline(data_dir, out_dir)
    assert report["predictiveValidationPossible"] is False
    assert report["predictiveMetrics"]["status"] == "BLOCKED"
    assert report["descriptiveConnectionOutcomes"]["successfulCount"] == 1
    assert (out_dir / "report.json").exists()
    assert (out_dir / "report.md").exists()


def test_station_code_validation_single_letter_and_malformed(tmp_path: Path):
    valid_codes = ["R", "G", "J", "D", "S", "Y", "CNB", "A1", "AB12345678"]
    invalid_codes = ["", "   ", " R", "R ", "r", "cnb", "1", "R-1", "ND.LS", "A B", "ABCDEFGHIJK", None]
    sample_rows = [
        _row(train_number="12001", seq=idx + 1, station_code=code)
        for idx, code in enumerate(valid_codes + invalid_codes)
    ]
    p = _write_parquet(tmp_path / "2026-10-10.parquet", sample_rows)
    rows, _, q = inspect_and_load([p])
    assert [r["station_code"] for r in rows] == valid_codes
    assert q["exclusionCounts"]["invalid_station_code"] == len(invalid_codes)


def test_not_started_status_isolated_from_completed_and_disrupted(tmp_path: Path):
    p = _write_parquet(
        tmp_path / "2026-10-10.parquet",
        [
            _row(train_number="10001", seq=2, status="not_started"),
            _row(train_number="10002", seq=2, status="not started"),
            _row(train_number="10003", seq=2, status="cancelled"),
            _row(train_number="10004", seq=2, status="completed",
                 scheduled_arrival=_ist(2026, 10, 10, 13, 0), actual_arrival=_ist(2026, 10, 10, 13, 0), arrival_delay_min=0,
                 scheduled_departure=_ist(2026, 10, 10, 13, 10), actual_departure=_ist(2026, 10, 10, 13, 10), departure_delay_min=0),
        ],
    )
    rows, _, q = inspect_and_load([p])
    assert q["statusDistribution"]["not_started"] == 2
    assert "unknown:not_started" not in q["statusDistribution"]
    assert all(r["is_known_status"] for r in rows if r["status"] == "not_started")

    delays = extract_delay_outcomes(rows)
    assert len(delays["not_started"]) == 2
    assert len(delays["non_completed"]) == 1  # only cancelled
    assert len(delays["arrival_reported_completed"]) == 1  # only completed

    ns_row = next(r for r in rows if r["train_number"] == "10001")
    ok_row = next(r for r in rows if r["train_number"] == "10004")
    res = evaluate_connection_pair(ok_row, ns_row, mct_min=20.0)
    assert res["outcome"] == "NOT_STARTED_EXCLUDED"
    assert res["exclusion_reason"] == "outbound_not_started"
    assert res["is_primary"] is False

    summary = summarize_connection_outcomes([res])
    assert summary["notStartedExcludedCount"] == 1
    assert summary["disruptedExcludedCount"] == 0
    assert summary["missedCount"] == 0
    assert summary["successfulCount"] == 0


def test_arrival_and_departure_anomalies_flagged_separately_and_raw_preserved(tmp_path: Path):
    # Midnight-crossing halt with scheduled_arrival stamped +1 day late (real dataset pattern)
    sa_bug = _ist(2026, 10, 28, 23, 55)
    sd_ok = _ist(2026, 10, 28, 0, 5)
    aa_ok = _ist(2026, 10, 28, 0, 3)
    ad_ok = _ist(2026, 10, 28, 0, 18)

    p = _write_parquet(
        tmp_path / "2026-10-28.parquet",
        [
            # 1. Midnight-crossing halt bug with reported actuals
            _row(train_number="11126", start_date=date(2026, 10, 27), seq=7, station_code="CNB",
                 scheduled_arrival=sa_bug, actual_arrival=aa_ok, arrival_delay_min=-1432, arrival_reported=True,
                 scheduled_departure=sd_ok, actual_departure=ad_ok, departure_delay_min=13, departure_reported=True),
            # 2. Midnight-crossing halt bug with NULL actual_arrival
            _row(train_number="11127", start_date=date(2026, 10, 27), seq=7, station_code="CNB",
                 scheduled_arrival=sa_bug, actual_arrival=None, arrival_delay_min=None, arrival_reported=False,
                 scheduled_departure=sd_ok, actual_departure=ad_ok, departure_delay_min=13, departure_reported=True),
            # 3. Departure-only extreme early anomaly (arrival valid)
            _row(train_number="11128", start_date=date(2026, 10, 28), seq=2, station_code="CNB",
                 scheduled_arrival=_ist(2026, 10, 28, 2, 0), actual_arrival=_ist(2026, 10, 28, 2, 5), arrival_delay_min=5, arrival_reported=True,
                 scheduled_departure=_ist(2026, 10, 28, 10, 0), actual_departure=_ist(2026, 10, 28, 3, 0), departure_delay_min=-420, departure_reported=True),
            # 4. Normal early arrival (-162 min, Konkan monsoon slack) -> NOT anomalous
            _row(train_number="22229", start_date=date(2026, 10, 28), seq=2, station_code="MAO",
                 scheduled_arrival=_ist(2026, 10, 28, 10, 0), actual_arrival=_ist(2026, 10, 28, 7, 18), arrival_delay_min=-162, arrival_reported=True,
                 scheduled_departure=None, actual_departure=None, departure_delay_min=None, departure_reported=False),
            # 5. Clean outbound train departing 00:50 on 2026-10-29 (for pairing against raw sa_bug 10-28 23:55)
            _row(train_number="12418", start_date=date(2026, 10, 29), seq=1, station_code="CNB",
                 scheduled_arrival=None, actual_arrival=None, arrival_delay_min=None, arrival_reported=False,
                 scheduled_departure=_ist(2026, 10, 29, 0, 50), actual_departure=_ist(2026, 10, 29, 0, 50), departure_delay_min=0, departure_reported=True),
        ],
    )
    rows, _, q = inspect_and_load([p])
    by_t = {r["train_number"]: r for r in rows}

    # Raw values preserved verbatim (NO +1440 shift)
    assert by_t["11126"]["scheduled_arrival"] == sa_bug
    assert by_t["11126"]["arrival_delay_min"] == -1432
    assert by_t["11126"]["has_arrival_anomaly"] is True
    assert "scheduled_arrival_after_departure" in by_t["11126"]["arrival_anomalies"]
    assert "extreme_early_arrival" in by_t["11126"]["arrival_anomalies"]
    assert by_t["11126"]["has_departure_anomaly"] is False

    assert by_t["11127"]["has_arrival_anomaly"] is True
    assert by_t["11127"]["arrival_anomalies"] == ["scheduled_arrival_after_departure"]

    assert by_t["11128"]["has_arrival_anomaly"] is False
    assert by_t["11128"]["has_departure_anomaly"] is True
    assert by_t["11128"]["departure_anomalies"] == ["extreme_early_departure"]

    assert by_t["22229"]["has_arrival_anomaly"] is False

    assert q["anomalyCounts"]["arrival_scheduled_after_departure"] == 2
    assert q["anomalyCounts"]["arrival_scheduled_after_departure_null_actual"] == 1
    assert q["anomalyCounts"]["departure_extreme_early"] == 1

    # Delay extraction isolates arrival anomalies while keeping 11126/11127 valid departures
    delays = extract_delay_outcomes(rows)
    assert {r["train_number"] for r in delays["arrival_anomalous_completed"]} == {"11126", "11127"}
    assert "11126" not in {r["train_number"] for r in delays["arrival_reported_completed"]}
    assert "22229" in {r["train_number"] for r in delays["arrival_reported_completed"]}
    assert "11126" in {r["train_number"] for r in delays["departure_reported_completed"]}
    assert {r["train_number"] for r in delays["departure_anomalous_completed"]} == {"11128"}

    # Connection screening excludes inbound arrival anomaly when enabled, allows when disabled
    res_screened = evaluate_connection_pair(by_t["11126"], by_t["12418"], mct_min=20.0, screen_anomalies=True)
    assert res_screened["outcome"] == "ANOMALY_EXCLUDED"
    assert res_screened["exclusion_reason"] == "inbound_arrival_anomaly"
    res_unscreened = evaluate_connection_pair(by_t["11126"], by_t["12418"], mct_min=20.0, screen_anomalies=False)
    assert res_unscreened["outcome"] == "SUCCESSFUL"

    # Using 11126 as OUTBOUND (its departure is valid!) is NOT blocked by its arrival anomaly
    clean_in = _row(train_number="19001", seq=2, station_code="CNB",
                    scheduled_arrival=_ist(2026, 10, 27, 23, 20), actual_arrival=_ist(2026, 10, 27, 23, 20), arrival_delay_min=0, arrival_reported=True)
    res_out_ok = evaluate_connection_pair(clean_in, by_t["11126"], mct_min=20.0, screen_anomalies=True)
    assert res_out_ok["outcome"] == "SUCCESSFUL"

    # Departure anomaly on outbound IS blocked
    clean_in_2 = _row(train_number="19002", seq=2, station_code="CNB",
                      scheduled_arrival=_ist(2026, 10, 28, 9, 0), actual_arrival=_ist(2026, 10, 28, 9, 0), arrival_delay_min=0, arrival_reported=True)
    res_out_bad = evaluate_connection_pair(clean_in_2, by_t["11128"], mct_min=20.0, screen_anomalies=True)
    assert res_out_bad["outcome"] == "ANOMALY_EXCLUDED"
    assert res_out_bad["exclusion_reason"] == "outbound_departure_anomaly"


def test_margin_and_duration_summary_keys_unambiguous():
    m = summarize_margins([-10.0, 0.0, 10.0, 30.0, 100.0])
    assert m["negativeMarginRate"] == 0.2
    assert m["zeroOrNegativeMarginRate"] == 0.4
    assert m["tightMargin0To15Rate"] == 0.4
    assert m["moderateMargin15To45Rate"] == 0.2
    assert m["comfortableMarginGt45Rate"] == 0.2
    for forbidden in ("onTimeOrEarlyRate", "delayedGt15Rate", "delayedGt60Rate"):
        assert forbidden not in m

    d = summarize_durations([10.0, 30.0, 90.0, 120.0], "scheduled_gap_min")
    assert d["le15MinRate"] == 0.25
    assert d["le60MinRate"] == 0.5
    assert d["gt60MinRate"] == 0.5
    for forbidden in ("onTimeOrEarlyRate", "delayedGt15Rate", "delayedGt60Rate"):
        assert forbidden not in d
