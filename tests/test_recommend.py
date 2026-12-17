"""Unit and handler-level tests for the Milestone 2 recommendation engine."""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from common.recommend import (
    DEFAULT_SAFETY_MARGIN_MIN,
    _evaluate_candidates,
    next_services,
    next_services_from_csv,
    recommend_services,
    recommend_services_from_csv,
)


def test_destination_filtering_excludes_wrong_destination_trains():
    # CNB demo CSV has 12560 (BSB) at 945, 12314 (PRYJ) at 995, 12428 (PRYJ) at 1030, 14164 (PRYJ) at 1085
    res = recommend_services_from_csv("CNB", eta_min_of_day=880, mct_min=20, destination="PRYJ", exclude_train="12802", k=3)
    assert len(res.options) == 3
    assert all(o["destination"] == "PRYJ" for o in res.options)
    assert all(o["destinationMatch"] == "EXACT" for o in res.options)
    assert all(o["train"] != "12560" for o in res.options)  # wrong destination BSB excluded
    assert res.excludedCounts.get("wrong_destination", 0) >= 1


def test_destination_filtering_matches_intermediate_stop_and_ranks_exact_first():
    rows = [
        {"station": "CNB", "depMin": 920, "train": "10001", "name": "Via PRYJ", "destination": "HWH", "stops": ["PRYJ", "DDU"]},
        {"station": "CNB", "depMin": 940, "train": "10002", "name": "To PRYJ", "destination": "PRYJ"},
    ]
    res = _evaluate_candidates(rows, "CNB", eta_min_of_day=880, mct_min=20, destination="PRYJ", is_demo_timetable=False)
    assert [o["train"] for o in res.options] == ["10002", "10001"]
    assert res.options[0]["destinationMatch"] == "EXACT"
    assert res.options[1]["destinationMatch"] == "INTERMEDIATE_STOP"


def test_missing_station_timetable_coverage_reported_explicitly():
    res = recommend_services_from_csv("NDLS", eta_min_of_day=600, mct_min=25, destination="PRYJ")
    assert res.options == []
    assert res.coverageStatus == "MISSING_STATION"
    assert res.emptyReason == "missing_station_coverage"
    assert "NDLS" in res.explanation
    assert any("not covered" in w.lower() for w in res.warnings)


def test_no_matching_destination_returns_clear_explanation():
    res = recommend_services_from_csv("CNB", eta_min_of_day=600, mct_min=20, destination="NDLS")
    assert res.options == []
    assert res.coverageStatus == "NO_DESTINATION_MATCH"
    assert res.emptyReason == "no_matching_destination"
    assert "NDLS" in res.explanation
    assert res.excludedCounts["wrong_destination"] == 9


def test_midnight_and_multi_day_rollover_offsets_and_dates():
    rows = [
        {"station": "CNB", "depMin": 30, "train": "11111", "name": "Midnight Exp", "destination": "PRYJ"},
        {"station": "CNB", "depMin": 1435, "train": "22222", "name": "Late Exp", "destination": "PRYJ"},
    ]
    # 1 day rollover: ETA 1430 (23:50), MCT 20 -> earliest 1450 (00:10 next day)
    res1 = _evaluate_candidates(rows, "CNB", eta_min_of_day=1430, mct_min=20, destination="PRYJ", base_date="2026-12-17", is_demo_timetable=False)
    opt = res1.options[0]
    assert opt["train"] == "11111"
    assert opt["dayOffset"] == 1
    assert opt["nextDay"] is True
    assert opt["depLabel"] == "00:30 (+1d)"
    assert opt["departureDate"] == "2026-12-18"
    assert opt["waitMin"] == 40  # 1470 - 1430

    # Multi-day rollover: ETA 2860 (day 1 23:40 -> day 2 00:00 earliest)
    res2 = _evaluate_candidates(rows, "CNB", eta_min_of_day=2860, mct_min=20, destination="PRYJ", base_date="2026-12-17", is_demo_timetable=False)
    opt2 = res2.options[0]
    assert opt2["dayOffset"] == 2
    assert opt2["depLabel"] == "00:30 (+2d)"
    assert opt2["departureDate"] == "2026-12-19"
    assert opt2["waitMin"] == 50  # 2910 - 2860


def test_waiting_margin_distinguishes_mct_recommended_and_insufficient():
    rows = [
        {"station": "CNB", "depMin": 915, "train": "101", "name": "TooTight", "destination": "PRYJ"},    # wait 15 < mct 20
        {"station": "CNB", "depMin": 925, "train": "102", "name": "Tight", "destination": "PRYJ"},       # wait 25 (20 <= 25 < 35)
        {"station": "CNB", "depMin": 945, "train": "103", "name": "Comfortable", "destination": "PRYJ"}, # wait 45 >= 35
    ]
    res = _evaluate_candidates(
        rows, "CNB", eta_min_of_day=900, mct_min=20, destination="PRYJ",
        safety_margin_min=DEFAULT_SAFETY_MARGIN_MIN, is_demo_timetable=False, max_rollover_days=1,
    )
    assert [o["train"] for o in res.options] == ["103", "102"]  # comfortable ranked ahead of tight
    assert res.excludedCounts["insufficient_margin"] == 1
    assert res.options[0]["marginStatus"] == "COMFORTABLE"
    assert res.options[0]["mctMin"] == 20.0
    assert res.options[0]["recommendedSafetyMarginMin"] == 15.0
    assert res.options[0]["marginOverMctMin"] == 25.0
    assert res.options[0]["marginOverRecommendedMin"] == 10.0
    assert res.options[1]["marginStatus"] == "TIGHT"
    assert res.options[1]["marginOverMctMin"] == 5.0
    assert res.options[1]["marginOverRecommendedMin"] == -10.0
    assert "tight_connection_margin" in res.options[1]["uncertaintyLabels"]


def test_backup_train_status_unknown_delayed_cancelled_and_stale():
    rows = [
        {"station": "CNB", "depMin": 940, "train": "201", "name": "Cancelled", "destination": "PRYJ"},
        {"station": "CNB", "depMin": 950, "train": "202", "name": "Unknown", "destination": "PRYJ"},
        {"station": "CNB", "depMin": 960, "train": "203", "name": "DelayedVerified", "destination": "PRYJ"},
        {"station": "CNB", "depMin": 970, "train": "204", "name": "StaleStatus", "destination": "PRYJ"},
        {"station": "CNB", "depMin": 980, "train": "205", "name": "ShortTerm", "destination": "PRYJ"},
    ]
    statuses = {
        "201": {"status": "CANCELLED", "t_min": 100},
        # 202 absent -> UNKNOWN
        "203": {"status": "RUNNING", "delay_min": 30, "t_min": 100},
        "204": {"status": "RUNNING", "delay_min": 0, "t_min": 20},  # stale (80 min old)
        "205": {"status": "SHORT_TERMINATED", "terminated_at": "FTP", "t_min": 100},
    }
    res = _evaluate_candidates(
        rows, "CNB", eta_min_of_day=900, mct_min=20, destination="PRYJ",
        status_lookup=statuses, now_min=100, is_demo_timetable=False, k=5,
    )
    by_train = {o["train"]: o for o in res.options}
    assert "201" not in by_train
    assert "205" not in by_train
    assert res.excludedCounts["cancelled"] == 1
    assert res.excludedCounts["short_terminated"] == 1

    # Verified delayed train ranked first (HIGH confidence > LOW confidence)
    assert res.options[0]["train"] == "203"
    assert by_train["203"]["statusVerified"] is True
    assert by_train["203"]["isConfirmedService"] is True
    assert by_train["203"]["estimatedDelayMin"] == 30.0
    assert by_train["203"]["estimatedDepMin"] == 990
    assert by_train["203"]["waitMin"] == 90

    # Unknown train never assumed on time
    assert by_train["202"]["operationalStatus"] == "UNKNOWN"
    assert by_train["202"]["estimatedDelayMin"] is None
    assert by_train["202"]["statusVerified"] is False
    assert by_train["202"]["isConfirmedService"] is False
    assert by_train["202"]["dataConfidence"] == "LOW"

    # Stale status not treated as verified
    assert by_train["204"]["statusStale"] is True
    assert by_train["204"]["statusVerified"] is False
    assert "backup_status_stale" in by_train["204"]["uncertaintyLabels"]


def test_all_candidates_cancelled_returns_clear_empty_reason():
    rows = [{"station": "CNB", "depMin": 960, "train": "301", "name": "OnlyTrain", "destination": "PRYJ"}]
    res = _evaluate_candidates(
        rows, "CNB", eta_min_of_day=900, mct_min=20, destination="PRYJ",
        status_lookup={"301": {"status": "CANCELLED"}}, is_demo_timetable=False,
    )
    assert res.options == []
    assert res.emptyReason == "all_candidates_cancelled_or_disrupted"
    assert "cancelled" in res.explanation.lower()


def test_duplicate_recommendations_are_deduplicated():
    rows = [
        {"station": "CNB", "depMin": 960, "train": "401", "name": "Dup A", "destination": "PRYJ"},
        {"station": "CNB", "depMin": 960, "train": "401", "name": "Dup A", "destination": "PRYJ"},
        {"station": "CNB", "depMin": 990, "train": "402", "name": "Other", "destination": "PRYJ"},
    ]
    res = _evaluate_candidates(rows, "CNB", eta_min_of_day=900, mct_min=20, destination="PRYJ", is_demo_timetable=False)
    assert [o["train"] for o in res.options] == ["401", "402"]
    assert res.excludedCounts["duplicate"] == 1


def test_ddb_failure_falls_back_to_demo_csv_and_labels_staleness(tmp_path):
    broken_table = MagicMock()
    broken_table.query.side_effect = RuntimeError("ddb down")
    res = recommend_services(
        broken_table, "CNB", eta_min_of_day=880, mct_min=20, destination="PRYJ",
        timetable_stale=True, feeder_eta_uncertain=True,
    )
    assert res.timetableFallbackUsed is True
    assert res.timetableError is not None
    assert res.isDemoTimetable is True
    assert res.timetableStale is True
    assert all(o["isConfirmedService"] is False for o in res.options)
    assert "timetable_data_stale" in res.options[0]["uncertaintyLabels"]
    assert "feeder_eta_uncertain" in res.options[0]["uncertaintyLabels"]
    assert "dynamodb_fallback_to_demo_csv" in res.options[0]["uncertaintyLabels"]


def test_invalid_eta_or_mct_returns_empty_result_safely():
    res = recommend_services_from_csv("CNB", eta_min_of_day=float("nan"), mct_min=20, destination="PRYJ")
    assert res.options == []
    assert res.emptyReason == "invalid_eta_or_mct"


# ---------------------------------------------------------------------------
# Milestone 2.1 adversarial review regression tests
# ---------------------------------------------------------------------------


def test_composite_ranking_beats_all_three_adversarial_examples():
    # 1. Verified intermediate-stop train 40m away beats unverified exact-match train 12h away
    rows1 = [
        {"station": "CNB", "depMin": 940, "train": "INT_FAST", "name": "Fast Via PRYJ", "destination": "HWH", "stops": ["PRYJ"]},
        {"station": "CNB", "depMin": 200, "train": "EXACT_NEXTDAY", "name": "Slow To PRYJ", "destination": "PRYJ"},
    ]
    r1 = _evaluate_candidates(
        rows1, "CNB", 900, 20, destination="PRYJ",
        status_lookup={"INT_FAST": {"status": "RUNNING", "delay_min": 0, "t_min": 100}},
        now_min=100, is_demo_timetable=False,
    )
    assert [o["train"] for o in r1.options] == ["INT_FAST", "EXACT_NEXTDAY"]
    assert r1.options[0]["rankScore"] < r1.options[1]["rankScore"]

    # 2. Verified tight train 30m away beats unverified comfortable train 12h away
    rows2 = [
        {"station": "CNB", "depMin": 930, "train": "TIGHT_VERIFIED", "name": "Tight", "destination": "PRYJ"},
        {"station": "CNB", "depMin": 200, "train": "COMF_UNVERIFIED", "name": "Comf", "destination": "PRYJ"},
    ]
    r2 = _evaluate_candidates(
        rows2, "CNB", 900, 20, destination="PRYJ",
        status_lookup={"TIGHT_VERIFIED": {"status": "RUNNING", "delay_min": 0, "t_min": 100}},
        now_min=100, is_demo_timetable=False,
    )
    assert [o["train"] for o in r2.options] == ["TIGHT_VERIFIED", "COMF_UNVERIFIED"]

    # 3. Practical on-time train 30m away beats train delayed by +1000m
    rows3 = [
        {"station": "CNB", "depMin": 930, "train": "ON_TIME_30M", "name": "T", "destination": "PRYJ"},
        {"station": "CNB", "depMin": 940, "train": "DELAYED_1000M", "name": "D", "destination": "PRYJ"},
    ]
    r3 = _evaluate_candidates(
        rows3, "CNB", 900, 20, destination="PRYJ",
        status_lookup={
            "ON_TIME_30M": {"status": "RUNNING", "delay_min": 0, "t_min": 100},
            "DELAYED_1000M": {"status": "RUNNING", "delay_min": 1000, "t_min": 100},
        },
        now_min=100, is_demo_timetable=False,
    )
    assert [o["train"] for o in r3.options] == ["ON_TIME_30M", "DELAYED_1000M"]


def test_malformed_timetable_rows_skipped_without_losing_valid_rows(tmp_path):
    # Direct _evaluate_candidates with mix of bad and valid rows
    rows = [
        {"station": "CNB", "train": "1", "name": "NoDep", "destination": "PRYJ"},
        {"station": "CNB", "depMin": "abc", "train": "2", "name": "BadDep", "destination": "PRYJ"},
        {"station": "CNB", "depMin": 960, "name": "NoTrain", "destination": "PRYJ"},
        {"station": "CNB", "depMin": 960, "train": "4", "destination": "PRYJ"},
        {"station": "CNB", "depMin": float("nan"), "train": "5", "name": "NanDep", "destination": "PRYJ"},
        {"station": "CNB", "depMin": float("inf"), "train": "6", "name": "InfDep", "destination": "PRYJ"},
        {"station": "CNB", "depMin": -10, "train": "7", "name": "NegDep", "destination": "PRYJ"},
        {"station": "CNB", "depMin": True, "train": "8", "name": "BoolDep", "destination": "PRYJ"},
        {"station": "CNB", "depMin": 960, "train": "9", "name": "Valid", "destination": "PRYJ"},
    ]
    res = _evaluate_candidates(rows, "CNB", 900, 20, destination="PRYJ", is_demo_timetable=False)
    assert [o["train"] for o in res.options] == ["9"]
    assert res.excludedCounts["malformed_row"] == 8
    assert any("malformed" in w.lower() for w in res.warnings)

    # CSV with malformed row preserves valid row
    csv_file = tmp_path / "bad.csv"
    csv_file.write_text(
        "station,depMin,train,name,destination\n"
        "CNB,notanint,1,Bad,PRYJ\n"
        "CNB,960,2,Good,PRYJ\n",
        encoding="utf-8",
    )
    rc = recommend_services_from_csv("CNB", 900, 20, destination="PRYJ", csv_path=csv_file)
    assert [o["train"] for o in rc.options] == ["2"]
    assert rc.excludedCounts["malformed_row"] == 1

    # DynamoDB with 1 bad row + 1 valid row does NOT fall back to demo CSV
    ddb = MagicMock()
    ddb.query.return_value = {
        "Items": [
            {"station": "CNB", "depKey": "0000#1", "depMin": "bad", "train": "1", "name": "Bad", "destination": "PRYJ"},
            {"station": "CNB", "depKey": "0960#2", "depMin": 960, "train": "2", "name": "GoodDDB", "destination": "PRYJ"},
        ]
    }
    rd = recommend_services(ddb, "CNB", 900, 20, destination="PRYJ")
    assert rd.source == "dynamodb-timetable"
    assert rd.timetableFallbackUsed is False
    assert [o["train"] for o in rd.options] == ["2"]
    assert rd.excludedCounts["malformed_row"] == 1

    # All rows malformed -> explicit emptyReason
    ddb_all_bad = MagicMock()
    ddb_all_bad.query.return_value = {"Items": [{"station": "CNB", "depKey": "0000#1", "depMin": "bad"}]}
    rab = recommend_services(ddb_all_bad, "CNB", 900, 20, destination="PRYJ")
    assert rab.source == "dynamodb-timetable"
    assert rab.timetableFallbackUsed is False
    assert rab.options == []
    assert rab.emptyReason == "all_records_malformed"


def test_backup_status_clock_skew_normal_and_stale():
    rows = [{"station": "CNB", "depMin": 960, "train": "601", "name": "Daily", "destination": "PRYJ"}]

    # Future timestamp (clock skew: t_min=200 > now_min=100)
    r_skew = _evaluate_candidates(
        rows, "CNB", 900, 20, destination="PRYJ",
        status_lookup={"601": {"status": "RUNNING", "delay_min": 0, "t_min": 200}},
        now_min=100, is_demo_timetable=False,
    )
    o_skew = r_skew.options[0]
    assert o_skew["statusClockSkew"] is True
    assert o_skew["statusVerified"] is False
    assert o_skew["isConfirmedService"] is False
    assert o_skew["dataConfidence"] == "LOW"
    assert "backup_status_clock_skew" in o_skew["uncertaintyLabels"]

    # Normal timestamp (t_min=100 == now_min=100)
    r_ok = _evaluate_candidates(
        rows, "CNB", 900, 20, destination="PRYJ",
        status_lookup={"601": {"status": "RUNNING", "delay_min": 0, "t_min": 100}},
        now_min=100, is_demo_timetable=False,
    )
    o_ok = r_ok.options[0]
    assert o_ok["statusClockSkew"] is False
    assert o_ok["statusStale"] is False
    assert o_ok["statusVerified"] is True
    assert o_ok["dataConfidence"] == "HIGH"

    # Stale timestamp (t_min=20, now_min=100 -> 80 min old)
    r_stale = _evaluate_candidates(
        rows, "CNB", 900, 20, destination="PRYJ",
        status_lookup={"601": {"status": "RUNNING", "delay_min": 0, "t_min": 20}},
        now_min=100, is_demo_timetable=False,
    )
    o_stale = r_stale.options[0]
    assert o_stale["statusClockSkew"] is False
    assert o_stale["statusStale"] is True
    assert o_stale["statusVerified"] is False
    assert o_stale["dataConfidence"] == "LOW"


@pytest.mark.parametrize("bad_margin", [float("nan"), float("inf"), float("-inf"), True, False, None, -0.1, -15])
def test_safety_margin_rejects_invalid_values(bad_margin):
    rows = [{"station": "CNB", "depMin": 960, "train": "601", "name": "Daily", "destination": "PRYJ"}]
    with pytest.raises(ValueError, match="safety_margin_min"):
        _evaluate_candidates(rows, "CNB", 900, 20, safety_margin_min=bad_margin)


def test_safety_margin_accepts_zero_and_positive():
    rows = [{"station": "CNB", "depMin": 920, "train": "601", "name": "Daily", "destination": "PRYJ"}]
    r0 = _evaluate_candidates(rows, "CNB", 900, 20, safety_margin_min=0.0, is_demo_timetable=False)
    assert r0.options[0]["marginStatus"] == "COMFORTABLE"
    r10 = _evaluate_candidates(rows, "CNB", 900, 20, safety_margin_min=10.0, is_demo_timetable=False)
    assert r10.options[0]["marginStatus"] == "TIGHT"


def test_ddb_pagination_retrieves_more_than_100_records_and_guards_loops():
    # 125 items across 2 pages (100 + 25); best match is on page 2!
    page1 = [
        {"station": "CNB", "depKey": f"{1000 + i:04d}#P1{i:03d}", "depMin": 1000 + i, "train": f"P1{i:03d}", "name": f"T{i}", "destination": "BSB"}
        for i in range(100)
    ]
    page2 = [
        {"station": "CNB", "depKey": f"{1100 + i:04d}#P2{i:03d}", "depMin": 1100 + i, "train": f"P2{i:03d}", "name": f"T2_{i}", "destination": "PRYJ"}
        for i in range(25)
    ]
    ddb = MagicMock()
    ddb.query.side_effect = [
        {"Items": page1, "LastEvaluatedKey": {"station": "CNB", "depKey": "1099#P1099"}},
        {"Items": page2},
    ]
    res = recommend_services(ddb, "CNB", 900, 20, destination="PRYJ", k=3)
    assert ddb.query.call_count == 2
    assert len(res.options) == 3
    assert res.options[0]["train"] == "P2000"
    assert res.timetableError is None

    # Repeated LastEvaluatedKey breaks loop safely without hanging
    ddb_loop = MagicMock()
    ddb_loop.query.return_value = {
        "Items": [{"station": "CNB", "depKey": "0960#L1", "depMin": 960, "train": "L1", "name": "Loop", "destination": "PRYJ"}],
        "LastEvaluatedKey": {"station": "CNB", "depKey": "0960#L1"},
    }
    rl = recommend_services(ddb_loop, "CNB", 900, 20, destination="PRYJ")
    assert ddb_loop.query.call_count == 2
    assert rl.timetableError == "dynamodb_pagination_loop_detected"
    assert [o["train"] for o in rl.options] == ["L1"]


# ---------------------------------------------------------------------------
# Phase 3A carry-over regression tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_weights",
    [
        {"wait_min": -1.0},
        {"wait_min": float("nan")},
        {"wait_min": float("inf")},
        {"wait_min": float("-inf")},
        {"wait_min": True},
        {"wait_min": False},
        {"wait_min": None},
        {"wait_min": "abc"},
        {"nonexistent_key": 10.0},
        "not-a-dict",
    ],
)
def test_rank_weights_rejects_invalid_values_on_all_entry_points(bad_weights):
    rows = [{"station": "CNB", "depMin": 960, "train": "1", "name": "T", "destination": "PRYJ"}]
    with pytest.raises(ValueError, match="rank_weights"):
        _evaluate_candidates(rows, "CNB", 900, 20, rank_weights=bad_weights)
    with pytest.raises(ValueError, match="rank_weights"):
        recommend_services_from_csv("CNB", 900, 20, rank_weights=bad_weights)
    with pytest.raises(ValueError, match="rank_weights"):
        recommend_services(None, "CNB", 900, 20, rank_weights=bad_weights)


def test_rank_weights_valid_overrides_exposed_on_public_entry_points():
    # Zero wait_min accepted; high intermediate_stop penalty works through recommend_services_from_csv / recommend_services
    res_csv = recommend_services_from_csv("CNB", 880, 20, destination="PRYJ", rank_weights={"wait_min": 0.0})
    assert len(res_csv.options) > 0

    ddb = MagicMock()
    ddb.query.return_value = {
        "Items": [
            {"station": "CNB", "depKey": "0930#A", "depMin": 930, "train": "A", "name": "Via", "destination": "HWH", "stops": ["PRYJ"]},
            {"station": "CNB", "depKey": "0990#B", "depMin": 990, "train": "B", "name": "Exact", "destination": "PRYJ"},
        ]
    }
    res_ddb = recommend_services(ddb, "CNB", 900, 20, destination="PRYJ", rank_weights={"intermediate_stop": 500.0})
    assert [o["train"] for o in res_ddb.options] == ["B", "A"]


@pytest.mark.parametrize("neg_stale", [-0.1, -30, -120.0])
def test_negative_stale_min_treated_as_clock_skew(neg_stale):
    rows = [{"station": "CNB", "depMin": 960, "train": "1", "name": "T", "destination": "PRYJ"}]
    res = _evaluate_candidates(
        rows, "CNB", 900, 20, destination="PRYJ",
        status_lookup={"1": {"status": "RUNNING", "delay_min": 0, "stale_min": neg_stale}},
        is_demo_timetable=False,
    )
    opt = res.options[0]
    assert opt["statusClockSkew"] is True
    assert opt["statusVerified"] is False
    assert opt["isConfirmedService"] is False
    assert opt["dataConfidence"] == "LOW"
    assert "backup_status_clock_skew" in opt["uncertaintyLabels"]


def test_stale_min_zero_valid_and_bool_treated_as_stale():
    rows = [{"station": "CNB", "depMin": 960, "train": "1", "name": "T", "destination": "PRYJ"}]
    ok = _evaluate_candidates(
        rows, "CNB", 900, 20, destination="PRYJ",
        status_lookup={"1": {"status": "RUNNING", "delay_min": 0, "stale_min": 0}},
        is_demo_timetable=False,
    ).options[0]
    assert ok["statusVerified"] is True and ok["statusClockSkew"] is False

    bad_bool = _evaluate_candidates(
        rows, "CNB", 900, 20, destination="PRYJ",
        status_lookup={"1": {"status": "RUNNING", "delay_min": 0, "stale_min": True}},
        is_demo_timetable=False,
    ).options[0]
    assert bad_bool["statusStale"] is True and bad_bool["statusVerified"] is False

