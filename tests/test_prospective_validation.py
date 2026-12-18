"""Regression tests for Phase 6D.5 — Prospective Prediction Data Collection & Validation.

NOTE: These tests use tiny SYNTHETIC fixtures strictly to verify snapshot immutability,
deduplication, TTL, PII hygiene, outcome matching, leakage guards, and validation math.
They are NOT live predictive validation evidence.
"""
from __future__ import annotations

import copy
import json
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT))

from common.fogmode_risk import MODEL_VERSION
from common.prospective import (
    DEFAULT_SNAPSHOT_RETENTION_DAYS,
    assert_snapshot_no_pii_or_leakage,
    build_prediction_snapshot,
    build_transfer_prediction,
    classify_observation_data_class,
    compute_scheduled_ist,
    compute_snapshot_ttl,
    get_snapshot_interval_min,
    get_snapshot_retention_days,
    hash_owner_id,
    should_capture_snapshot,
    verify_snapshot_integrity,
)
from tests.test_integration import _http_event, wired_app  # noqa: F401
from tools.historical_validation.prospective_eval import (
    assign_train_run_aware_splits,
    evaluate_prospective_predictions,
    index_actual_outcomes,
    match_snapshot_to_outcomes,
)

IST = timezone(timedelta(hours=5, minutes=30), name="IST")


def _ist(y: int, m: int, d: int, hh: int, mm: int) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=IST)


def _live_trip(trip_id: str = "trip-live-1", user_id: str = "cognito-sub-alice") -> dict:
    return {
        "tripId": trip_id,
        "userId": user_id,
        "email": "alice@example.com",
        "provider": "railradar",
        "transferStn": "CNB",
        "destStn": "PRYJ",
        "leg1": {"train": "04051", "date": "2026-12-20"},
        "leg2": {"train": "12418", "date": "2026-12-20"},
        "arrMinOfDay": 840,   # 14:00 IST
        "depMinOfDay": 885,   # 14:45 IST
        "gapMin": 45,
        "mctMin": 20,
        "fog": "moderate",
        "useLiveWeather": True,
        "status": "ACTIVE",
        "state": "UNKNOWN",
        "alertedState": "UNKNOWN",
        "version": 0,
        "originEpoch": int(_ist(2026, 12, 20, 10, 0).timestamp()),
    }


def _make_live_snapshot(
    *,
    trip_id: str = "t-1",
    in_train: str = "04051",
    in_date: str = "2026-12-20",
    out_train: str = "12418",
    out_date: str = "2026-12-20",
    arr_min: float = 840.0,
    dep_min: float = 885.0,
    pred_dt: datetime | None = None,
    risk_score: float = 0.72,
    state: str = "AT_RISK",
    fog: str = "dense",
    vis_m: float = 180.0,
    provider: str = "railradar",
    raw_kind: str = "observed",
    source: str = "railradar-live",
) -> dict:
    if pred_dt is None:
        pred_dt = _ist(2026, 12, 20, 12, 0)  # 2h45m before 14:45 IST
    now_ep = pred_dt.timestamp()
    origin_ep = _ist(2026, 12, 20, 10, 0).timestamp()
    gap = (dep_min - arr_min) % 1440
    tr = build_transfer_prediction(
        transfer_index=0,
        from_leg={"train": in_train, "date": in_date},
        to_leg={"train": out_train, "date": out_date},
        station="CNB",
        dest_stn="PRYJ",
        gap_min=gap,
        mct_min=20.0,
        arr_min_of_day=arr_min,
        dep_min_of_day=dep_min,
        assessment=None,
        state=state,
        risk_score=risk_score,
        risk_score_range=[max(0.0, risk_score - 0.1), min(1.0, risk_score + 0.1)],
        uncertainty_level="LOW",
        confidence="HIGH",
        now_epoch=now_ep,
        now_min=(now_ep - origin_ep) / 60.0,
        origin_epoch=origin_ep,
        weather_in={"source": "open-meteo", "fogCategory": fog, "minVisibilityM": vis_m, "isPartial": False, "stationsRequested": 3, "stationsMatched": 3},
        weather_out={"source": "open-meteo", "fogCategory": "clear", "minVisibilityM": 2000.0, "isPartial": False, "stationsRequested": 1, "stationsMatched": 1},
        rep_in={"t_min": 120.0, "delay_min": 35.0, "run_left_min": 120.0, "status": "RUNNING", "source": source, "kind": raw_kind, "platform": "4"},
        rep_out={"t_min": 120.0, "delay_min": 0.0, "run_left_min": 165.0, "status": "RUNNING", "source": source, "kind": raw_kind, "platform": "2"},
        use_live_weather=True,
        fallback_fog="dense",
    )
    return build_prediction_snapshot(
        trip={"tripId": trip_id, "userId": "u-1", "provider": provider},
        now_epoch=now_ep,
        now_min=(now_ep - origin_ep) / 60.0,
        trigger="scheduled",
        transfer_predictions=[tr],
        overall_state=state,
        overall_risk_score=risk_score,
        model_version=MODEL_VERSION,
    )


def test_ttl_and_interval_configuration_and_template(monkeypatch):
    monkeypatch.delenv("SNAPSHOT_RETENTION_DAYS", raising=False)
    monkeypatch.delenv("SNAPSHOT_INTERVAL_MIN", raising=False)
    assert get_snapshot_retention_days() == 180 == DEFAULT_SNAPSHOT_RETENTION_DAYS
    assert get_snapshot_interval_min() == 30.0
    assert compute_snapshot_ttl(1_700_000_000) == 1_700_000_000 + 180 * 86400

    monkeypatch.setenv("SNAPSHOT_RETENTION_DAYS", "365")
    monkeypatch.setenv("SNAPSHOT_INTERVAL_MIN", "15")
    assert get_snapshot_retention_days() == 365
    assert get_snapshot_interval_min() == 15.0

    # Invalid values fall back safely to defaults
    for bad in ("0", "-10", "9999", "abc", ""):
        assert get_snapshot_retention_days(bad) == 180
    for bad in ("-1", "2000", "nan", "inf", "abc"):
        assert get_snapshot_interval_min(bad) == 30.0

    # template.yaml declares configurable retention and append-only IAM policy on SnapshotsTable
    tpl = (REPO_ROOT / "template.yaml").read_text(encoding="utf-8")
    assert "SnapshotRetentionDays:" in tpl
    assert "Default: 180" in tpl
    assert "SNAPSHOT_RETENTION_DAYS: !Ref SnapshotRetentionDays" in tpl
    assert "dynamodb:PutItem" in tpl
    # EvaluatorFunction no longer uses DynamoDBCrudPolicy on SnapshotsTable
    eval_block = tpl.split("EvaluatorFunction:", 1)[1].split("EvaluatorLogGroup:", 1)[0]
    assert "TableName: !Ref SnapshotsTable" not in eval_block


def test_snapshot_immutability_decimal_roundtrip_and_tamper_detection():
    snap = _make_live_snapshot(risk_score=0.5)
    assert verify_snapshot_integrity(snap) is True

    # Simulate DynamoDB stripping trailing .0 from integral numbers (120.0 -> Decimal("120"))
    ddb_copy = json.loads(json.dumps(snap), parse_float=lambda s: Decimal(s).normalize())
    assert verify_snapshot_integrity(ddb_copy) is True

    # Tampering any field invalidates contentSha256
    tampered = copy.deepcopy(snap)
    tampered["transfers"][0]["prediction"]["riskScore"] = 0.01
    assert verify_snapshot_integrity(tampered) is False


def test_pii_and_outcome_leakage_guards():
    with pytest.raises(ValueError, match="PII field forbidden"):
        assert_snapshot_no_pii_or_leakage({"tripId": "t1", "nested": {"email": "a@b.com"}})
    with pytest.raises(ValueError, match="PII field forbidden"):
        assert_snapshot_no_pii_or_leakage({"pnr": "1234567890"})
    with pytest.raises(ValueError, match="Post-run outcome field forbidden"):
        assert_snapshot_no_pii_or_leakage({"transfers": [{"actualOutcome": "MISSED"}]})
    with pytest.raises(ValueError, match="Post-run outcome field forbidden"):
        assert_snapshot_no_pii_or_leakage({"missed": True})

    h = hash_owner_id("cognito-sub-123", salt="s")
    assert h is not None and len(h) == 64 and "cognito-sub-123" not in h
    assert hash_owner_id(None) is None


def test_observation_data_classes_and_timestamp_cross_midnight():
    assert classify_observation_data_class("observed", True, is_stale=False, source="railradar-live") == "live"
    assert classify_observation_data_class("observed", True, is_stale=True, source="railradar-live") == "stale"
    assert classify_observation_data_class("estimated", True, source="railradar-live") == "estimated"
    assert classify_observation_data_class("simulated", True, source="simulator:fog_patch") == "simulated"
    assert classify_observation_data_class(None, False, source="none") == "unavailable"
    assert classify_observation_data_class(None, True, source="manual-preset") == "manual_preset"

    iso, ep = compute_scheduled_ist("2026-12-20", 1410)  # 23:30 IST
    assert iso == "2026-12-20T23:30:00+05:30"
    assert ep is not None

    # Cross-midnight transfer: arrives 23:40 Dec 20, departs 00:30 Dec 21
    snap = _make_live_snapshot(
        in_date="2026-12-20", out_date="2026-12-20", arr_min=1420, dep_min=30,
        pred_dt=_ist(2026, 12, 20, 21, 30),
    )
    tr = snap["transfers"][0]
    assert tr["scheduledArrivalIst"] == "2026-12-20T23:40:00+05:30"
    assert tr["scheduledDepartureIst"] == "2026-12-21T00:30:00+05:30"
    assert tr["leadTimeToDepartureMin"] == 180.0
    assert tr["observations"]["inboundTrain"]["platformVerifiedLive"] is True

    # Simulated snapshot is NOT eligible for live validation and platform is NOT verified live
    sim_snap = _make_live_snapshot(provider="sim", raw_kind="simulated", source="simulator:fog_patch")
    assert sim_snap["isSimulated"] is True
    assert sim_snap["isEligibleForValidation"] is False
    assert sim_snap["transfers"][0]["observations"]["inboundTrain"]["platformVerifiedLive"] is False


def test_duplicate_prevention_and_conditional_put_and_ownership(wired_app, monkeypatch):  # noqa: F811
    api, ev, trips, snaps, _, _, sched_mock = wired_app
    monkeypatch.setenv("AUTH_REQUIRED", "true")
    monkeypatch.setenv("SNAPSHOT_INTERVAL_MIN", "30")
    monkeypatch.setenv("SNAPSHOT_RETENTION_DAYS", "180")

    base_ep = _ist(2026, 12, 20, 11, 0).timestamp()
    clock_state = {"ep": base_ep, "delay": 10.0}
    monkeypatch.setattr(ev.time, "time", lambda: clock_state["ep"])

    fake_prov = MagicMock()
    fake_prov.clock.side_effect = lambda t, ep: (60.0, {})
    fake_prov.fetch.side_effect = lambda tno, d, stn, nm, t, leg="leg1": (
        {"t_min": 60.0, "delay_min": clock_state["delay"], "run_left_min": 180.0, "status": "RUNNING", "source": "railradar-live", "kind": "observed", "platform": "3"}
        if leg == "leg1"
        else {"t_min": 60.0, "delay_min": 0.0, "run_left_min": 225.0, "status": "RUNNING", "source": "railradar-live", "kind": "observed", "platform": "5"}
    )
    monkeypatch.setattr(ev, "get_provider", lambda t: fake_prov)
    monkeypatch.setattr(ev, "get_corridor_fog", lambda *a, **kw: {"source": "manual-preset", "fogCategory": "moderate", "isPartial": True})
    monkeypatch.setattr(ev, "get_route_weather", lambda *a, **kw: {"source": "manual-preset", "fogCategory": "moderate", "isPartial": True})

    trip = _live_trip("dup-1", user_id="alice")
    trips.put_item(Item=ev._dec(trip))

    # 1. Creation capture always writes, 180-day TTL, zero PII
    r1 = ev.handler({"tripId": "dup-1", "trigger": "creation"}, None)
    assert r1["snapshotWritten"] is True
    assert r1["snapshotRetentionDays"] == 180
    assert r1["modelVersion"] == MODEL_VERSION
    assert len(snaps.items) == 1
    s1 = next(iter(snaps.items.values()))
    assert int(s1["ttl"]) == int(base_ep) + 180 * 86400
    assert "email" not in json.dumps(ev._dec(s1), default=str)
    assert "alice@example.com" not in json.dumps(s1, default=str)
    assert s1["ownerIdHash"] == hash_owner_id("alice")
    assert s1["isEligibleForValidation"] is True

    # 2. Identical evaluation 5 minutes later -> skipped as duplicate_within_interval
    clock_state["ep"] = base_ep + 5 * 60
    r2 = ev.handler({"tripId": "dup-1", "trigger": "scheduled"}, None)
    assert r2["snapshotWritten"] is False
    assert r2["snapshotSkippedReason"] == "duplicate_within_interval"
    assert len(snaps.items) == 1

    # 3. Material delay change 10 minutes later -> written immediately
    clock_state["ep"] = base_ep + 10 * 60
    clock_state["delay"] = 35.0
    r3 = ev.handler({"tripId": "dup-1", "trigger": "scheduled"}, None)
    assert r3["snapshotWritten"] is True
    assert len(snaps.items) == 2

    # 4. Identical evaluation 35 minutes after r3 -> interval elapsed -> written
    clock_state["ep"] = base_ep + 45 * 60
    r4 = ev.handler({"tripId": "dup-1", "trigger": "scheduled"}, None)
    assert r4["snapshotWritten"] is True
    assert len(snaps.items) == 3

    # 5. Direct overwrite attempt at existing (tripId, ts) fails ConditionExpression
    with pytest.raises(Exception):
        snaps.put_item(Item=s1, ConditionExpression="attribute_not_exists(tripId)")

    # 6. Ownership enforced on GET /trips/dup-1 and ownerIdHash stripped from HTTP response
    def _auth_ev(uid: str):
        e = _http_event("GET", "/trips/dup-1", path_params={"id": "dup-1"})
        e["requestContext"]["authorizer"] = {"jwt": {"claims": {"sub": uid, "email": f"{uid}@example.com"}}}
        return e

    resp_bob = api.handler(_auth_ev("bob"), None)
    assert resp_bob["statusCode"] == 403
    resp_alice = api.handler(_auth_ev("alice"), None)
    assert resp_alice["statusCode"] == 200
    body_alice = json.loads(resp_alice["body"])
    assert len(body_alice["snapshots"]) == 3
    assert "ownerIdHash" not in json.dumps(body_alice["snapshots"])


def test_creation_nodata_captures_unavailable_snapshot(wired_app, monkeypatch):  # noqa: F811
    _, ev, trips, snaps, _, _, _ = wired_app
    fake_prov = MagicMock()
    fake_prov.clock.return_value = (0.0, {})
    fake_prov.fetch.return_value = None
    monkeypatch.setattr(ev, "get_provider", lambda t: fake_prov)

    trips.put_item(Item=ev._dec(_live_trip("nd-1")))
    res = ev.handler({"tripId": "nd-1", "trigger": "creation"}, None)
    assert res["noData"] is True
    assert len(snaps.items) == 1
    snap = next(iter(snaps.items.values()))
    assert snap["why"] == "creation_no_data"
    assert snap["isEligibleForValidation"] is False
    assert snap["prospective"]["transfers"][0]["observations"]["inboundTrain"]["dataClass"] == "unavailable"


def test_outcome_matching_leakage_multileg_and_validation_framework():
    # Cross-midnight overnight train: started Dec 19, arrives CNB Dec 20 23:40 IST (actual Dec 21 00:10)
    # Outbound departs CNB Dec 21 00:30 IST (actual 00:30) -> margin = 20 - 20 = 0 -> SUCCESSFUL
    actuals = [
        {
            "train_number": "04051", "start_date": "2026-12-19", "station_code": "CNB",
            "status": "completed", "scheduled_arrival": _ist(2026, 12, 20, 23, 40),
            "actual_arrival": _ist(2026, 12, 21, 0, 10), "arrival_reported": True,
        },
        {
            "train_number": "12418", "start_date": "2026-12-21", "station_code": "CNB",
            "status": "completed", "scheduled_departure": _ist(2026, 12, 21, 0, 30),
            "actual_departure": _ist(2026, 12, 21, 0, 30), "departure_reported": True,
        },
        # Missed pair
        {
            "train_number": "04052", "start_date": "2026-12-20", "station_code": "CNB",
            "status": "completed", "scheduled_arrival": _ist(2026, 12, 20, 14, 0),
            "actual_arrival": _ist(2026, 12, 20, 14, 30), "arrival_reported": True,
        },
        {
            "train_number": "12419", "start_date": "2026-12-20", "station_code": "CNB",
            "status": "completed", "scheduled_departure": _ist(2026, 12, 20, 14, 45),
            "actual_departure": _ist(2026, 12, 20, 14, 45), "departure_reported": True,
        },
        # Cancelled inbound
        {
            "train_number": "04053", "start_date": "2026-12-20", "station_code": "CNB",
            "status": "cancelled", "scheduled_arrival": _ist(2026, 12, 20, 14, 0),
            "actual_arrival": None, "arrival_reported": False,
        },
        # Missing actual outbound
        {
            "train_number": "12420", "start_date": "2026-12-20", "station_code": "CNB",
            "status": "completed", "scheduled_departure": _ist(2026, 12, 20, 14, 45),
            "actual_departure": None, "departure_reported": False,
        },
        # Estimated outbound (not reported)
        {
            "train_number": "12421", "start_date": "2026-12-20", "station_code": "CNB",
            "status": "completed", "scheduled_departure": _ist(2026, 12, 20, 14, 45),
            "actual_departure": _ist(2026, 12, 20, 14, 45), "departure_reported": False,
        },
        # Not-started outbound
        {
            "train_number": "12422", "start_date": "2026-12-20", "station_code": "CNB",
            "status": "not_started", "scheduled_departure": _ist(2026, 12, 20, 14, 45),
            "actual_departure": None, "departure_reported": False,
        },
    ]
    arr_idx, dep_idx = index_actual_outcomes(actuals)

    # 1. Cross-midnight SUCCESSFUL (original snapshot never mutated)
    s_ok = _make_live_snapshot(in_train="04051", out_train="12418", in_date="2026-12-20", out_date="2026-12-20", arr_min=1420, dep_min=30, pred_dt=_ist(2026, 12, 20, 21, 0), risk_score=0.2)
    s_ok_before = copy.deepcopy(s_ok)
    m_ok = match_snapshot_to_outcomes(s_ok, arr_idx, dep_idx)[0]
    assert s_ok == s_ok_before
    assert m_ok["outcome"] == "SUCCESSFUL"
    assert m_ok["actualMarginMin"] == 0.0
    assert m_ok["inboundTrain"] == "04051"

    # 2. MISSED
    s_miss = _make_live_snapshot(in_train="04052", out_train="12419", risk_score=0.8)
    m_miss = match_snapshot_to_outcomes(s_miss, arr_idx, dep_idx)[0]
    assert m_miss["outcome"] == "MISSED"
    assert m_miss["actualMarginMin"] == -5.0

    # 3. DISRUPTED (cancelled)
    s_disr = _make_live_snapshot(in_train="04053", out_train="12419")
    m_disr = match_snapshot_to_outcomes(s_disr, arr_idx, dep_idx)[0]
    assert m_disr["outcome"] == "DISRUPTED"
    assert m_disr["exclusionReason"] == "inbound_cancelled"

    # 4. UNKNOWN cases (missing actual, estimated actual, not_started, unmatched)
    assert match_snapshot_to_outcomes(_make_live_snapshot(in_train="04052", out_train="12420"), arr_idx, dep_idx)[0]["exclusionReason"] == "missing_outbound_actual"
    assert match_snapshot_to_outcomes(_make_live_snapshot(in_train="04052", out_train="12421"), arr_idx, dep_idx)[0]["exclusionReason"] == "estimated_outbound_actual"
    assert match_snapshot_to_outcomes(_make_live_snapshot(in_train="04052", out_train="12422"), arr_idx, dep_idx)[0]["exclusionReason"] == "outbound_not_started"
    assert match_snapshot_to_outcomes(_make_live_snapshot(in_train="99999", out_train="12419"), arr_idx, dep_idx)[0]["exclusionReason"] == "unmatched_inbound"

    # 5. Post-event prediction leakage rejected
    s_late = _make_live_snapshot(in_train="04052", out_train="12419", pred_dt=_ist(2026, 12, 20, 15, 0))
    m_late = match_snapshot_to_outcomes(s_late, arr_idx, dep_idx)[0]
    assert m_late["outcome"] == "EXCLUDED"
    assert m_late["exclusionReason"] == "post_event_prediction_leakage"

    # 6. Tampered snapshot rejected
    s_tamp = copy.deepcopy(s_miss)
    s_tamp["transfers"][0]["prediction"]["riskScore"] = 0.05
    assert match_snapshot_to_outcomes(s_tamp, arr_idx, dep_idx)[0]["exclusionReason"] == "snapshot_integrity_mismatch"

    # 7. Simulated snapshot rejected from live validation
    s_sim = _make_live_snapshot(in_train="04052", out_train="12419", provider="sim", raw_kind="simulated", source="simulator:fog_patch")
    assert match_snapshot_to_outcomes(s_sim, arr_idx, dep_idx)[0]["exclusionReason"] == "simulated_snapshot_excluded"

    # 8. Multi-leg snapshot (2 transfers) produces 2 independent matched records
    s_ml = build_prediction_snapshot(
        trip={"tripId": "ml-1", "userId": "u-1", "provider": "railradar"},
        now_epoch=_ist(2026, 12, 20, 12, 0).timestamp(),
        now_min=120.0,
        trigger="scheduled",
        transfer_predictions=[
            {**s_miss["transfers"][0], "transferIndex": 0},
            {**s_ok["transfers"][0], "transferIndex": 1},
        ],
        overall_state="AT_RISK",
        overall_risk_score=0.8,
    )
    m_ml = match_snapshot_to_outcomes(s_ml, arr_idx, dep_idx)
    assert len(m_ml) == 2
    assert m_ml[0]["outcome"] == "MISSED" and m_ml[1]["outcome"] == "SUCCESSFUL"

    # 9. Minimum-sample gate blocks accuracy claims on tiny cohort
    ev_small = evaluate_prospective_predictions([m_ok, m_miss, m_disr], min_runs_required=100, min_positives_required=20)
    assert ev_small["status"] == "INSUFFICIENT_DATA"
    assert ev_small["readyForAccuracyClaims"] is False
    assert ev_small["publishable"] is False

    # 10. Validation metrics & train-run-aware splits (multiple snapshots of same run stay together)
    ev_ready = evaluate_prospective_predictions([m_ok, m_miss], min_runs_required=2, min_positives_required=1)
    assert ev_ready["readyForAccuracyClaims"] is True
    assert ev_ready["fogmodeOverall"]["precision"] == 1.0
    assert ev_ready["fogmodeOverall"]["recall"] == 1.0
    assert ev_ready["fogmodeOverall"]["brierScore"] == pytest.approx(0.04, abs=1e-5)
    assert ev_ready["scheduleOnlyBaseline"]["recall"] == 0.0  # gap 45 >= mct 20
    assert "byLeadTime" in ev_ready and "byPlannedMargin" in ev_ready and "byWeather" in ev_ready

    # Train-run grouping across 10 calendar days
    synth_recs = []
    for day_i in range(10):
        d = (datetime(2026, 12, 1) + timedelta(days=day_i)).strftime("%Y-%m-%d")
        rid = f"1200{day_i}#{d}"
        # Two snapshots at different lead times for the same train run
        synth_recs.append({"inboundTrainRunId": rid, "transferDate": d, "leadTimeToDepartureMin": 180})
        synth_recs.append({"inboundTrainRunId": rid, "transferDate": d, "leadTimeToDepartureMin": 60})
    sp = assign_train_run_aware_splits(synth_recs, embargo_days=1)
    assert len(sp["runAssignment"]) == 10
    assert sum(sp["counts"].values()) == 20
    assert "train" in sp["counts"] and "val" in sp["counts"] and "test" in sp["counts"]


def test_audit_fixes_splits_nan_anomaly_and_alert_resilience(wired_app, monkeypatch):  # noqa: F811
    from botocore.exceptions import ClientError

    # M1: NaN / Inf / bool riskScore excluded (never silently turned into 1.0 by min(1.0, nan))
    ev_bad = evaluate_prospective_predictions([
        {"isPrimaryEvaluable": True, "outcome": "MISSED", "predictedRiskScore": float("nan"), "isSimulated": False, "inboundTrainRunId": "T1#2026-12-01", "transferDate": "2026-12-01", "plannedBufferMin": 10},
        {"isPrimaryEvaluable": True, "outcome": "MISSED", "predictedRiskScore": float("inf"), "isSimulated": False, "inboundTrainRunId": "T2#2026-12-02", "transferDate": "2026-12-02", "plannedBufferMin": 10},
        {"isPrimaryEvaluable": True, "outcome": "MISSED", "predictedRiskScore": True, "isSimulated": False, "inboundTrainRunId": "T3#2026-12-03", "transferDate": "2026-12-03", "plannedBufferMin": 10},
    ], min_runs_required=1, min_positives_required=1)
    assert ev_bad["counts"]["evaluableCount"] == 0
    assert ev_bad["status"] == "INSUFFICIENT_DATA"

    # M2: n_d == 3 + 2 * embargo_days (7 days, embargo=2) yields non-empty train, val, AND test
    recs7 = [{"inboundTrainRunId": f"T{i}#2026-12-0{i+1}", "transferDate": f"2026-12-0{i+1}"} for i in range(7)]
    sp7 = assign_train_run_aware_splits(recs7, embargo_days=2)
    assert sp7["counts"] == {"embargo": 4, "test": 1, "train": 1, "val": 1}
    assert sp7["boundaries"]["testStartInclusive"] == "2026-12-07"

    # M3: Exact-second prediction (>= actual) rejected; anomalous raw actual (sched_dep < sched_arr) -> UNKNOWN
    actuals = [
        {"train_number": "04052", "station_code": "CNB", "status": "completed",
         "scheduled_arrival": _ist(2026, 12, 20, 14, 0), "actual_arrival": _ist(2026, 12, 20, 14, 0), "arrival_reported": True},
        {"train_number": "12419", "station_code": "CNB", "status": "completed",
         "scheduled_departure": _ist(2026, 12, 20, 14, 45), "actual_departure": _ist(2026, 12, 20, 14, 45), "departure_reported": True},
        {"train_number": "04610", "station_code": "CNB", "status": "completed",
         "scheduled_arrival": _ist(2026, 12, 20, 23, 55), "scheduled_departure": _ist(2026, 12, 20, 0, 5),
         "actual_arrival": _ist(2026, 12, 20, 0, 3), "arrival_reported": True},
    ]
    ai, di = index_actual_outcomes(actuals)
    s_exact = _make_live_snapshot(in_train="04052", out_train="12419", pred_dt=_ist(2026, 12, 20, 14, 0))
    assert match_snapshot_to_outcomes(s_exact, ai, di)[0]["exclusionReason"] == "post_event_prediction_leakage"

    s_anom = _make_live_snapshot(in_train="04610", out_train="12419", arr_min=1435, dep_min=885, pred_dt=_ist(2026, 12, 19, 20, 0))
    # Force outbound service date matching Dec 20
    s_anom["transfers"][0]["scheduledDepartureIst"] = "2026-12-20T14:45:00+05:30"
    m_anom = match_snapshot_to_outcomes(s_anom, ai, di, require_integrity=False)[0]
    assert m_anom["outcome"] == "UNKNOWN"
    assert m_anom["exclusionReason"] == "anomalous_inbound_actual"

    # L3: Non-finite now_epoch rejected cleanly
    with pytest.raises(ValueError, match="now_epoch must be finite"):
        compute_snapshot_ttl(float("nan"))

    # M5: Transient SNAPS.put_item error never drops a committed passenger alert
    _, ev, trips, snaps, _, sns_mock, _ = wired_app
    fake_prov = MagicMock()
    fake_prov.clock.return_value = (120.0, {})
    fake_prov.fetch.side_effect = [
        {"t_min": 120.0, "delay_min": None, "run_left_min": None, "status": "CANCELLED", "source": "railradar-live", "kind": "observed"},
        {"t_min": 120.0, "delay_min": 0.0, "run_left_min": 165.0, "status": "RUNNING", "source": "railradar-live", "kind": "observed"},
    ]
    monkeypatch.setattr(ev, "get_provider", lambda t: fake_prov)
    monkeypatch.setattr(ev, "get_corridor_fog", lambda *a, **kw: {"source": "manual-preset", "fogCategory": "clear"})
    monkeypatch.setattr(ev, "get_route_weather", lambda *a, **kw: {"source": "manual-preset", "fogCategory": "clear"})
    monkeypatch.setattr(ev.SNAPS, "put_item", MagicMock(side_effect=ClientError({"Error": {"Code": "InternalServerError", "Message": "boom"}}, "PutItem")))

    trips.put_item(Item=ev._dec(_live_trip("resil-1")))
    res = ev.handler({"tripId": "resil-1", "trigger": "scheduled"}, None)
    assert res["alert"] is True
    assert res["alertDelivered"] is True
    assert res["snapshotWritten"] is False
    assert res["snapshotSkippedReason"] == "write_failed"
    assert sns_mock.publish.called

    # L1: Explicit composite-key ConditionExpression enforced in FakeDynamoTable
    from tests.test_integration import FakeDynamoTable
    fresh_snaps = FakeDynamoTable("tripId", "ts")
    fresh_snaps.put_item(Item={"tripId": "k1", "ts": 100}, ConditionExpression="attribute_not_exists(tripId) AND attribute_not_exists(ts)")
    with pytest.raises(ClientError):
        fresh_snaps.put_item(Item={"tripId": "k1", "ts": 100}, ConditionExpression="attribute_not_exists(tripId) AND attribute_not_exists(ts)")

