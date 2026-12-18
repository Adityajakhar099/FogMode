"""Unit and integration tests for real-world readiness enhancements (Phases 1–4)."""
from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest

from tests.test_integration import _http_event, wired_app  # noqa: F401
from tools.historical_validation.baselines import (
    assign_run_level_chronological_splits,
    compute_historical_baselines,
    sample_confidence,
    time_of_day_bucket,
    verify_no_run_leakage,
)

IST = timezone(timedelta(hours=5, minutes=30))


def _mock_http_resp(payload: dict) -> MagicMock:
    m = MagicMock()
    m.read.return_value = json.dumps(payload).encode("utf-8")
    m.__enter__.return_value = m
    m.__exit__.return_value = False
    return m


def test_historical_baselines_leakage_prevention_and_exclusions():
    rows = [
        # Valid train-split rows
        {"train_number": "12424", "start_date": "2026-11-01", "station_code": "CNB", "status": "completed", "arrival_reported": True, "arrival_delay_min": 10.0, "scheduled_arrival": datetime(2026, 11, 1, 7, 30, tzinfo=IST)},
        {"train_number": "12424", "start_date": "2026-11-02", "station_code": "CNB", "status": "completed", "arrival_reported": True, "arrival_delay_min": 40.0, "scheduled_arrival": datetime(2026, 11, 2, 14, 0, tzinfo=IST)},
        {"train_number": "12424", "start_date": "2026-11-03", "station_code": "PRYJ", "status": "completed", "arrival_reported": True, "arrival_delay_min": 25.0, "scheduled_arrival": datetime(2026, 11, 3, 20, 0, tzinfo=IST)},
        # Excluded: at or after cutoff
        {"train_number": "12424", "start_date": "2026-11-10", "station_code": "CNB", "status": "completed", "arrival_reported": True, "arrival_delay_min": 999.0},
        # Excluded: not_started, cancelled, unreported, extreme early anomaly (-1440)
        {"train_number": "12424", "start_date": "2026-11-04", "station_code": "CNB", "status": "not_started", "arrival_reported": True, "arrival_delay_min": 0.0},
        {"train_number": "12424", "start_date": "2026-11-04", "station_code": "CNB", "status": "cancelled", "arrival_reported": True, "arrival_delay_min": 0.0},
        {"train_number": "12424", "start_date": "2026-11-04", "station_code": "CNB", "status": "completed", "arrival_reported": False, "arrival_delay_min": 5.0},
        {"train_number": "12424", "start_date": "2026-11-04", "station_code": "CNB", "status": "completed", "arrival_reported": True, "arrival_delay_min": -1430.0},
    ]
    res = compute_historical_baselines(
        rows,
        cutoff_date=date(2026, 11, 10),
        connection_outcomes=[
            {"evaluated": True, "station": "CNB", "planned_margin_min": 30, "missed": False},
            {"evaluated": True, "station": "CNB", "planned_margin_min": 35, "missed": True},
        ],
    )
    assert res["isCalibrated"] is False
    assert res["canCalibrateLiveRiskModel"] is False
    assert res["rowsSeen"] == 8
    assert res["rowsUsed"] == 3
    assert res["excludedCounts"]["at_or_after_cutoff"] == 1
    assert res["excludedCounts"]["not_started"] == 1
    assert res["excludedCounts"]["disrupted_status"] == 1
    assert res["excludedCounts"]["unreported_arrival"] == 1
    assert res["excludedCounts"]["extreme_early_anomaly"] == 1
    assert res["overall"]["count"] == 3
    assert res["overall"]["confidence"] == "LOW"
    assert res["overall"]["medianMin"] == 25.0
    assert res["byTrain"]["12424"]["count"] == 3
    assert res["byStation"]["CNB"]["count"] == 2
    assert res["byRouteStop"]["12424@CNB"]["count"] == 2
    assert res["byTimeOfDay"]["morning_06_11"]["count"] == 1
    assert res["byTimeOfDay"]["afternoon_12_17"]["count"] == 1
    assert res["byTimeOfDay"]["evening_18_23"]["count"] == 1
    assert res["connectionSuccessByStationMargin"]["CNB:20_44m"]["successRate"] == 0.5
    assert sample_confidence(30) == "HIGH"
    assert sample_confidence(10) == "MEDIUM"
    assert sample_confidence(2) == "INSUFFICIENT"
    assert time_of_day_bucket(datetime(2026, 11, 1, 2, 0, tzinfo=IST)) == "night_00_05"

    # Run-level chronological splits keep every stop of a multi-day run in the same split
    run_rows = [
        {"train_number": "12424", "start_date": f"2026-11-{d:02d}", "seq": s}
        for d in range(1, 21)
        for s in (1, 2, 3)
    ]
    split = assign_run_level_chronological_splits(run_rows, embargo_days=1, right_censor_days=2)
    ok, conflicts = verify_no_run_leakage(run_rows, split["assignments"])
    assert ok is True and conflicts == []


def test_http_retry_transient_vs_permanent_errors():
    from common.http_retry import urlopen_with_retry

    req = urllib.request.Request("https://example.test/api")
    sleeps = []
    err_503 = urllib.error.HTTPError("https://example.test/api", 503, "Unavailable", {}, io.BytesIO(b""))
    with patch("urllib.request.urlopen", side_effect=[err_503, _mock_http_resp({"ok": True})]):
        body, attempts = urlopen_with_retry(req, timeout_s=2.0, max_retries=2, base_backoff_s=0.1, sleeper=sleeps.append)
    assert json.loads(body) == {"ok": True}
    assert attempts == 2
    assert sleeps == [0.1]

    # Permanent 404 must NOT retry
    sleeps.clear()
    err_404 = urllib.error.HTTPError("https://example.test/api", 404, "Not Found", {}, io.BytesIO(b""))
    with patch("urllib.request.urlopen", side_effect=err_404) as mocked:
        with pytest.raises(urllib.error.HTTPError):
            urlopen_with_retry(req, timeout_s=2.0, max_retries=2, base_backoff_s=0.1, sleeper=sleeps.append)
    assert mocked.call_count == 1
    assert sleeps == []


def test_railradar_enriched_live_fields_and_hotels_retry(capsys, monkeypatch):
    from common import hotels, providers, railradar

    railradar._RESP_CACHE.clear()
    monkeypatch.setenv("RAILRADAR_API_KEY", "test-key")
    payload = {
        "success": True,
        "data": {
            "trainName": "Rajdhani",
            "status": "RUNNING",
            "isLive": True,
            "lastUpdatedAt": "2026-12-18T10:00:00Z",
            "route": [
                {
                    "stationCode": "CNB",
                    "platform": "3",
                    "provenance": "observed",
                    "delayArrival": 18,
                    "scheduledArrival": "2026-12-18T12:00:00Z",
                    "actualArrival": "2026-12-18T12:18:00Z",
                }
            ],
        },
    }
    with patch("urllib.request.urlopen", return_value=_mock_http_resp(payload)):
        rep = railradar.fetch_live_train("12424", "2026-12-18", "CNB", 0.0, 1797588000.0, 1797584400.0)
    assert rep is not None
    assert rep["provider"] == "railradar"
    assert rep["is_live"] is True
    assert rep["platform_source"] == "railradar-live"
    assert rep["scheduled_time"] == "2026-12-18T12:00:00Z"
    assert rep["actual_time"] == "2026-12-18T12:18:00Z"
    assert rep["fetched_at"] is not None

    # Hotels retry on 503 + fetchedAt + EMF metric
    hotels._CACHE.clear()
    err_503 = urllib.error.HTTPError("https://overpass-api.de/api/interpreter", 503, "Busy", {}, io.BytesIO(b""))
    h_payload = {"elements": [{"type": "node", "id": 1, "lat": 26.451, "lon": 80.351, "tags": {"name": "Inn", "tourism": "hotel", "phone": "+91 512 123456"}}]}
    with patch("common.http_retry.time.sleep"), patch("urllib.request.urlopen", side_effect=[err_503, _mock_http_resp(h_payload)]):
        res = hotels.find_nearby_hotels("CNB", 26.45, 80.35)
    assert res["status"] == "OK"
    assert res["fetchedAt"] is not None
    assert res["hotels"][0]["phone"] == "+91 512 123456"

    # HttpProvider emits EMF success metric
    hp = providers.HttpProvider("https://feed.example", api_key="k")
    with patch("urllib.request.urlopen", return_value=_mock_http_resp({"delay_min": 5, "run_left_min": 60, "status": "RUNNING"})):
        hrep = hp.fetch("12424", "2026-12-18", "CNB", 10.0, {})
    assert hrep["delay_min"] == 5.0
    out = capsys.readouterr().out
    assert '"Provider":"overpass"' in out
    assert '"Provider":"http"' in out


def test_live_railradar_trip_suppresses_static_demo_csv_fallback(wired_app, monkeypatch):  # noqa: F811
    api, _, trips, _, timetable, _, _ = wired_app
    from common import railradar as rr
    from common.recommend import RecommendationResult

    # Seed a live railradar trip where RailRadar returns unavailable and DynamoDB timetable is empty
    trips.items["t-live-1"] = {
        "tripId": "t-live-1",
        "userId": "test-user-1",
        "status": "ACTIVE",
        "provider": "railradar",
        "leg1": {"train": "12424", "date": "2026-12-18", "schedArr": "14:00"},
        "leg2": {"train": "12418", "schedDep": "14:45"},
        "transferStn": "CNB",
        "destStn": "PRYJ",
        "arrMinOfDay": Decimal("840"),
        "mctMin": Decimal("20"),
        "mu": Decimal("35"),
        "sigma": Decimal("8"),
        "state": "AT_RISK",
    }
    monkeypatch.setattr(
        rr,
        "recommend_trains_between",
        lambda *a, **kw: RecommendationResult(
            station="CNB",
            destination="PRYJ",
            coverageStatus="UNAVAILABLE",
            source="railradar-live",
            isDemoTimetable=False,
            options=[],
            emptyReason="railradar_unavailable",
            explanation="Live schedule lookup is currently unavailable.",
        ),
    )
    resp = api.handler(_http_event("GET", "/trips/t-live-1", path_params={"id": "t-live-1"}), None)
    assert resp["statusCode"] == 200
    body = json.loads(resp["body"])
    assert body["recommendations"]["coverageStatus"] == "UNAVAILABLE"
    assert body["recommendations"]["isDemoTimetable"] is False
    assert body["options"] == []


def test_multileg_downstream_prior_transfer_affected_propagation(wired_app, monkeypatch):  # noqa: F811
    api, ev, *_ = wired_app

    class _P:
        def clock(self, trip, now_epoch):
            return 10.0, {}

        def fetch(self, train_no, d, stn, now_min, trip, leg="leg1"):
            if train_no == "12418" and stn == "CNB":
                # Transfer 1 connecting train cancelled -> T1 is DISRUPTED
                return {"t_min": 10.0, "delay_min": None, "run_left_min": 90.0, "status": "CANCELLED"}
            return {"t_min": 10.0, "delay_min": 0.0, "run_left_min": 90.0, "status": "RUNNING"}

    monkeypatch.setattr(ev, "get_provider", lambda _t: _P())
    r = api.handler(
        _http_event(
            "POST",
            "/trips",
            {
                "leg1": {"train": "12424", "date": "2026-12-18", "schedArr": "14:00"},
                "leg2": {"train": "12418", "schedDep": "14:45", "schedArr": "17:00", "destStn": "PRYJ"},
                "transferStn": "CNB",
                "destStn": "PRYJ",
                "legs": [
                    {"train": "12424", "date": "2026-12-18", "schedArr": "14:00"},
                    {"train": "12418", "schedDep": "14:45", "schedArr": "17:00", "destStn": "PRYJ"},
                    {"train": "12302", "schedDep": "17:45", "destStn": "PNBE"},
                ],
                "transfers": [
                    {"station": "CNB", "destStn": "PRYJ"},
                    {"station": "PRYJ", "destStn": "PNBE", "schedArr": "17:00", "schedDep": "17:45"},
                ],
                "provider": "http",
                "useLiveWeather": False,
            },
        ),
        None,
    )
    assert r["statusCode"] == 201
    tid = json.loads(r["body"])["tripId"]
    detail = json.loads(api.handler(_http_event("GET", f"/trips/{tid}", path_params={"id": tid}), None)["body"])
    t1, t2 = detail["trip"]["transfers"]
    assert t1["state"] == "DISRUPTED"
    assert t1["priorTransferAffected"] is False
    assert t2["priorTransferAffected"] is True
    assert "T1" in t2["priorTransferReason"]


def test_blend_historical_prior_invariants_and_assess_connection_consistency():
    from common.fogmode_risk import (
        MAX_HISTORICAL_PRIOR_WEIGHT,
        Report,
        Trip,
        assess_connection,
        blend_historical_prior,
        phi,
    )

    prior_hi = {
        "available": True,
        "matchLevel": "train",
        "confidence": "HIGH",
        "shrunkExpectedDelayMin": 60.0,
        "medianMin": 40.0,
        "p90Min": 80.0,
    }
    # Fresh & imminent (stale <= 15, run_left <= 45) -> weight == 0
    mu_b, sd_b, w, _ = blend_historical_prior(10.0, 12.0, prior_hi, stale_min=5.0, run_left_min=20.0)
    assert w == 0.0 and mu_b == 10.0 and sd_b == 12.0

    # LOW confidence / overall / time_of_day / unavailable -> weight == 0
    for bad in (
        {**prior_hi, "confidence": "LOW"},
        {**prior_hi, "confidence": "INSUFFICIENT"},
        {**prior_hi, "matchLevel": "overall"},
        {**prior_hi, "matchLevel": "time_of_day"},
        {**prior_hi, "available": False},
        {**prior_hi, "shrunkExpectedDelayMin": float("nan")},
    ):
        _, _, wb, _ = blend_historical_prior(10.0, 12.0, bad, stale_min=60.0, run_left_min=240.0)
        assert wb == 0.0

    # Valid zero prior mean is respected (not falsy-skipped to meanMin)
    prior_zero = {
        "available": True,
        "matchLevel": "train",
        "confidence": "HIGH",
        "shrunkExpectedDelayMin": 0.0,
        "meanMin": 50.0,
        "medianMin": 0.0,
        "p90Min": 25.0,
    }
    mu_z, sd_z, wz, mu_hz = blend_historical_prior(40.0, 15.0, prior_zero, stale_min=60.0, run_left_min=240.0)
    assert mu_hz == 0.0 and wz > 0.0 and mu_z < 40.0 and sd_z > 15.0

    # Stale/far-out -> 0 < w <= MAX_HISTORICAL_PRIOR_WEIGHT, sigma never shrinks, widens on disagreement
    mu_far, sd_far, w_far, _ = blend_historical_prior(10.0, 12.0, prior_hi, stale_min=10.0, run_left_min=240.0)
    assert 0.0 < w_far <= MAX_HISTORICAL_PRIOR_WEIGHT
    assert 10.0 < mu_far < 60.0
    assert sd_far > 12.0

    # Even when live == prior, sigma does not shrink below sigma_live
    mu_eq, sd_eq, w_eq, _ = blend_historical_prior(60.0, 12.0, prior_hi, stale_min=60.0, run_left_min=240.0)
    assert w_eq > 0.0 and mu_eq == pytest.approx(60.0) and sd_eq == pytest.approx(12.0)

    # assess_connection with leg1_prior updates mu/risk_score while preserving exact phi(shortfall/base_sd)
    trip = Trip(gap_min=45.0, mct_min=20.0, transfer_stn="CNB", dest_stn="PRYJ")
    rep1 = [Report(t_min=10.0, delay_min=10.0, run_left_min=240.0, status="RUNNING")]
    rep2 = [Report(t_min=10.0, delay_min=0.0, run_left_min=240.0, status="RUNNING")]
    a_base = assess_connection(trip, now_min=10.0, leg1_reports=rep1, leg2_reports=rep2, fog="clear")
    a_blend = assess_connection(trip, now_min=10.0, leg1_reports=rep1, leg2_reports=rep2, fog="clear", leg1_prior=prior_hi)
    assert a_blend.leg1_prior_weight > 0.0
    assert a_blend.leg1_live_mu == pytest.approx(a_base.leg1.mu, abs=0.05)
    assert a_blend.leg1_prior_mu == 60.0
    assert a_blend.leg1.mu > a_base.leg1.mu
    assert a_blend.risk_score > a_base.risk_score
    assert a_blend.risk_score == pytest.approx(phi(a_blend.shortfall_min / a_blend.base_sd), abs=1e-9)
    assert a_blend.is_calibrated_probability is False


def test_evaluator_blends_live_trip_only_not_sim(wired_app, monkeypatch):  # noqa: F401
    api, ev, trips, *_ = wired_app
    fake_prior = {
        "available": True,
        "dataKind": "HISTORICAL",
        "isCalibratedForLivePMiss": False,
        "matchLevel": "train",
        "confidence": "HIGH",
        "shrunkExpectedDelayMin": 55.0,
        "medianMin": 40.0,
        "p90Min": 80.0,
        "count": 100,
        "onTimeRate": 0.3,
    }
    monkeypatch.setattr(
        ev,
        "build_trip_historical_context",
        lambda *a, **kw: {"available": True, "leg1": fake_prior, "leg2": {"available": False}},
    )

    class _FarLive:
        def clock(self, trip, now_epoch):
            return 10.0, {}

        def fetch(self, train_no, d, stn, now_min, trip, leg="leg1"):
            return {"t_min": 10.0, "delay_min": 5.0, "run_left_min": 240.0, "status": "RUNNING"}

    monkeypatch.setattr(ev, "get_provider", lambda _t: _FarLive())
    r_live = api.handler(
        _http_event(
            "POST",
            "/trips",
            {
                "leg1": {"train": "12424", "date": "2026-12-18", "schedArr": "14:00"},
                "leg2": {"train": "12418", "schedDep": "14:45"},
                "transferStn": "CNB",
                "destStn": "PRYJ",
                "provider": "http",
                "useLiveWeather": False,
            },
        ),
        None,
    )
    assert r_live["statusCode"] == 201
    tid_live = json.loads(r_live["body"])["tripId"]
    pb = trips.items[tid_live].get("priorBlend")
    assert pb is not None and float(pb["leg1Weight"]) > 0.0

    # Simulator trip must NOT blend historical priors
    r_sim = api.handler(
        _http_event(
            "POST",
            "/trips",
            {
                "leg1": {"train": "12424", "date": "2026-12-18", "schedArr": "14:00"},
                "leg2": {"train": "12418", "schedDep": "14:45"},
                "transferStn": "CNB",
                "destStn": "PRYJ",
                "provider": "sim",
                "scenario": "A",
                "useLiveWeather": False,
            },
        ),
        None,
    )
    assert r_sim["statusCode"] == 201
    tid_sim = json.loads(r_sim["body"])["tripId"]
    assert trips.items[tid_sim].get("priorBlend") is None


def test_tripapi_marks_failed_to_schedule_on_scheduler_error(wired_app, monkeypatch):  # noqa: F401
    from botocore.exceptions import ClientError

    api, _, trips, _, _, _, scheduler = wired_app

    def _boom(**_kw):
        raise ClientError({"Error": {"Code": "ServiceQuotaExceededException", "Message": "quota"}}, "CreateSchedule")

    monkeypatch.setattr(scheduler, "create_schedule", _boom)
    r = api.handler(
        _http_event(
            "POST",
            "/trips",
            {
                "leg1": {"train": "12424", "date": "2026-12-18", "schedArr": "14:00"},
                "leg2": {"train": "12418", "schedDep": "14:45"},
                "transferStn": "CNB",
                "destStn": "PRYJ",
                "provider": "sim",
                "scenario": "A",
                "useLiveWeather": False,
            },
        ),
        None,
    )
    assert r["statusCode"] == 500
    assert len(trips.items) == 1
    stored = next(iter(trips.items.values()))
    assert stored["status"] == "FAILED_TO_SCHEDULE"
    assert stored["scheduleError"] == "ServiceQuotaExceededException"

    # Non-ClientError (e.g. BotoCoreError / network timeout) must also mark FAILED_TO_SCHEDULE
    monkeypatch.setattr(scheduler, "create_schedule", lambda **_kw: (_ for _ in ()).throw(RuntimeError("conn reset")))
    r2 = api.handler(
        _http_event(
            "POST",
            "/trips",
            {
                "leg1": {"train": "12424", "date": "2026-12-18", "schedArr": "14:00"},
                "leg2": {"train": "12418", "schedDep": "14:45"},
                "transferStn": "CNB",
                "destStn": "PRYJ",
                "provider": "sim",
                "scenario": "A",
                "useLiveWeather": False,
            },
        ),
        None,
    )
    assert r2["statusCode"] == 500
    assert all(row["status"] == "FAILED_TO_SCHEDULE" for row in trips.items.values())


def test_recommend_duration_ranking_and_estimated_arrival_fallback():
    from common.recommend import normalize_and_recommend_rows

    rows = [
        {
            "station": "CNB",
            "train": "10001",
            "name": "Very Slow Passenger",
            "depMin": 930,  # 15:30 (30 min after ETA 15:00)
            "destination": "PRYJ",
            "durationMin": 600,  # 10 hours
            "isDemo": False,
        },
        {
            "station": "CNB",
            "train": "10002",
            "name": "Fast Express",
            "depMin": 945,  # 15:45 (45 min after ETA 15:00)
            "destination": "PRYJ",
            "durationMin": 120,  # 2 hours
            "isDemo": False,
        },
    ]
    res = normalize_and_recommend_rows(
        raw_rows=rows,
        station="CNB",
        eta_min_of_day=900.0,  # 15:00
        mct_min=20.0,
        destination="PRYJ",
        base_date="2026-12-18",
    )
    assert len(res.options) == 2
    assert res.options[0]["train"] == "10002"
    assert res.options[0]["durationMin"] == 120
    assert res.options[0]["estimatedArrLabel"] == "17:45"
    assert "~2.0h journey" in res.options[0]["whyRecommended"]

    # Verified overnight and next-day arrivals preserve (+1d) day offset
    night = normalize_and_recommend_rows(
        raw_rows=[
            {"station": "CNB", "train": "20001", "name": "Night Exp", "depMin": 1410, "destination": "PRYJ", "arrLabel": "01:15", "isDemo": False},
            {"station": "CNB", "train": "20003", "name": "NextDay Exp", "depMin": 60, "destination": "PRYJ", "arrLabel": "03:00", "durationMin": 120, "isDemo": False},
        ],
        station="CNB",
        eta_min_of_day=1350.0,
        mct_min=20.0,
        destination="PRYJ",
        base_date="2026-12-18",
        status_lookup={
            "20001": {"status": "RUNNING", "delay_min": 15, "stale_min": 5},
            "20003": {"status": "RUNNING", "delay_min": 30, "stale_min": 5},
        },
    )
    by_t = {o["train"]: o for o in night.options}
    assert by_t["20001"]["estimatedArrLabel"] == "01:30 (+1d)"
    assert by_t["20003"]["estimatedArrLabel"] == "03:30 (+1d)"


def test_railradar_get_cached_live_train_zero_quota_and_stale_min():
    import time
    from common import railradar as rr

    rr._RESP_CACHE.clear()
    with patch("urllib.request.urlopen") as mocked:
        assert rr.get_cached_live_train("12424", "2026-12-18", "CNB") is None
        assert mocked.call_count == 0

    now_ep = time.time()
    updated_iso = datetime.fromtimestamp(now_ep - 600.0, tz=timezone.utc).isoformat().replace("+00:00", "Z")
    rr._RESP_CACHE["/trains/12424/live?date=2026-12-18"] = (
        now_ep,
        {
            "trainName": "Rajdhani",
            "status": "RUNNING",
            "isLive": True,
            "lastUpdatedAt": updated_iso,
            "route": [{"stationCode": "CNB", "delayDeparture": 12, "provenance": "observed"}],
        },
    )
    with patch("urllib.request.urlopen") as mocked:
        rep = rr.get_cached_live_train("12424", "2026-12-18", "CNB", now_epoch=now_ep, leg="leg2")
        assert mocked.call_count == 0
    assert rep is not None
    assert rep["status"] == "RUNNING"
    assert rep["delay_min"] == 12.0
    assert rep["stale_min"] == pytest.approx(10.0, abs=0.2)


def test_direct_access_manage_token_and_per_ip_and_sns_rate_limits(wired_app, monkeypatch):  # noqa: F401
    api, _, trips, _, _, _, _ = wired_app
    monkeypatch.setenv("AUTH_REQUIRED", "false")
    monkeypatch.setenv("MAX_SNS_SUB_PER_MIN", "2")
    monkeypatch.setenv("MAX_SNS_EMAIL_PER_MIN", "1")
    monkeypatch.setenv("MAX_TRIP_CREATE_PER_MIN", "5")
    monkeypatch.setattr(api, "_ensure_email_subscription", lambda email, tid: "pending")

    def _anon_event(method, path, body=None, ip="203.0.113.10", headers=None, path_params=None):
        ev = {
            "rawPath": path,
            "requestContext": {"http": {"method": method, "sourceIp": ip}},
            "headers": headers or {},
            "pathParameters": path_params or {},
        }
        if body is not None:
            ev["body"] = json.dumps(body)
        return ev

    base_payload = {
        "leg1": {"train": "12424", "date": "2026-12-18", "schedArr": "14:00"},
        "leg2": {"train": "12418", "schedDep": "14:45"},
        "transferStn": "CNB",
        "destStn": "PRYJ",
        "provider": "sim",
        "scenario": "A",
        "useLiveWeather": False,
    }
    r_create = api.handler(_anon_event("POST", "/trips", base_payload), None)
    assert r_create["statusCode"] == 201
    created = json.loads(r_create["body"])
    tid = created["tripId"]
    tok = created.get("manageToken")
    assert tok and len(tok) >= 20
    assert "manageTokenHash" in trips.items[tid]

    # GET strips manageTokenHash
    r_get = api.handler(_anon_event("GET", f"/trips/{tid}", path_params={"id": tid}), None)
    assert r_get["statusCode"] == 200
    assert "manageTokenHash" not in json.loads(r_get["body"])["trip"]

    # PATCH / DELETE without token or wrong token -> 403
    assert api.handler(_anon_event("PATCH", f"/trips/{tid}", {"fog": "clear"}, path_params={"id": tid}), None)["statusCode"] == 403
    assert api.handler(_anon_event("PATCH", f"/trips/{tid}", {"fog": "clear"}, headers={"X-Trip-Token": "wrong"}, path_params={"id": tid}), None)["statusCode"] == 403
    assert api.handler(_anon_event("DELETE", f"/trips/{tid}", path_params={"id": tid}), None)["statusCode"] == 403

    # Valid token succeeds
    assert api.handler(_anon_event("PATCH", f"/trips/{tid}", {"fog": "clear"}, headers={"X-Trip-Token": tok}, path_params={"id": tid}), None)["statusCode"] == 200
    assert api.handler(_anon_event("DELETE", f"/trips/{tid}", headers={"X-Trip-Token": tok}, path_params={"id": tid}), None)["statusCode"] == 200

    # SNS per-target-email rate limit blocks repeat subscription from a DIFFERENT IP
    assert api.handler(_anon_event("POST", "/trips", {**base_payload, "email": "victim@example.com"}, ip="198.51.100.1"), None)["statusCode"] == 201
    r_email_lim = api.handler(_anon_event("POST", "/trips", {**base_payload, "email": "victim@example.com"}, ip="198.51.100.2"), None)
    assert r_email_lim["statusCode"] == 429

    # SNS per-IP rate limit blocks spamming multiple addresses from same IP
    assert api.handler(_anon_event("POST", "/trips", {**base_payload, "email": "a@example.com"}, ip="198.51.100.1"), None)["statusCode"] == 201
    r_ip_lim = api.handler(_anon_event("POST", "/trips", {**base_payload, "email": "b@example.com"}, ip="198.51.100.1"), None)
    assert r_ip_lim["statusCode"] == 429


def test_hotels_merged_preserves_failover_metadata_and_curated_waiting_rooms():
    from common import hotels

    hotels._CACHE.clear()
    err_503 = urllib.error.HTTPError("https://overpass-api.de/api/interpreter", 503, "Busy", {}, io.BytesIO(b""))
    with patch("urllib.request.urlopen", side_effect=err_503):
        res = hotels.find_nearby_hotels("CNB", 26.45, 80.35, station_name="Kanpur Central")
    assert res["status"] == "UNAVAILABLE"
    assert res["hotels"] == []
    assert res["endpointsTried"] == 3
    assert res["failureReason"] == "upstream_error"
    assert len(res["waitingRooms"]) >= 1
    assert res["waitingRooms"][0]["isCurated"] is True
    assert res["waitingRooms"][0]["availabilityVerified"] is False
    assert len(res["bookingLinks"]) == 4


def test_sns_subject_sanitization_and_pending_confirmation_reconciliation():
    from common.messages import sanitize_sns_subject
    from common.sns_filters import ensure_email_subscription

    raw = "Fog Mode: Platform change — Train 12424 (PF 1 → PF 4)\nExtra " + ("X" * 120)
    clean = sanitize_sns_subject(raw)
    assert len(clean) <= 99
    assert all(32 <= ord(c) <= 126 for c in clean)
    assert "PF 1 -> PF 4" in clean
    assert "\n" not in clean

    # allow_subscribe=False attaches trip to confirmed sub without calling subscribe()
    sns_mock = MagicMock()
    pag = MagicMock()
    arn = "arn:aws:sns:ap-south-1:123456789012:AlertTopic:sub-1"
    pag.paginate.return_value = [{"Subscriptions": [{"Protocol": "email", "Endpoint": "alice@example.com", "SubscriptionArn": arn}]}]
    sns_mock.get_paginator.return_value = pag
    sns_mock.get_subscription_attributes.return_value = {"Attributes": {"FilterPolicy": json.dumps({"tripId": ["tripA"]})}}

    st = ensure_email_subscription(sns_mock, "arn:topic", "alice@example.com", "tripB", max_trips=5, allow_subscribe=False)
    assert st == "active"
    sns_mock.subscribe.assert_not_called()
    sns_mock.set_subscription_attributes.assert_called_once()
    sent_policy = json.loads(sns_mock.set_subscription_attributes.call_args.kwargs["AttributeValue"])
    assert set(sent_policy["tripId"]) == {"tripA", "tripB"}

    # Missing subscription with allow_subscribe=False returns not_found without subscribing
    pag.paginate.return_value = [{"Subscriptions": []}]
    assert ensure_email_subscription(sns_mock, "arn:topic", "bob@example.com", "tripC", max_trips=5, allow_subscribe=False) == "not_found"
    sns_mock.subscribe.assert_not_called()


def test_recommend_operating_days_and_same_day_suppression():
    from common.recommend import normalize_and_recommend_rows

    # 2026-12-18 is a Friday (weekday=4); 2026-12-19 is Saturday (weekday=5)
    rows = [
        {"station": "CNB", "train": "30001", "name": "MonOnly Exp", "depMin": 960, "destination": "PRYJ", "runningDays": "1000000"},
        {"station": "CNB", "train": "30002", "name": "Fri Exp", "depMin": 1000, "destination": "PRYJ", "runningDays": ["FRI"]},
        {"station": "CNB", "train": "30003", "name": "SatMorning Exp", "depMin": 120, "destination": "PRYJ", "runningDays": "0000010"},
    ]
    res = normalize_and_recommend_rows(
        raw_rows=rows,
        station="CNB",
        eta_min_of_day=900.0,
        mct_min=20.0,
        destination="PRYJ",
        base_date="2026-12-18",
        suppress_next_day_if_same_day=True,
    )
    assert [o["train"] for o in res.options] == ["30002"]
    assert res.options[0]["station"] == "CNB"
    assert res.options[0]["sameDay"] is True
    assert "same-day" in res.options[0]["whyRecommended"]
    assert res.excludedCounts.get("not_operating_on_date") == 1
    assert res.excludedCounts.get("next_day_suppressed") == 1

    # When no same-day train remains (ETA 1100), next-day Saturday train IS suggested
    res_next = normalize_and_recommend_rows(
        raw_rows=rows,
        station="CNB",
        eta_min_of_day=1100.0,
        mct_min=20.0,
        destination="PRYJ",
        base_date="2026-12-18",
        suppress_next_day_if_same_day=True,
    )
    assert [o["train"] for o in res_next.options] == ["30003"]
    assert res_next.options[0]["sameDay"] is False
    assert res_next.options[0]["departureDate"] == "2026-12-19"


def test_legacy_trip_mutation_rollout_flag_and_boarding_feasibility(wired_app, monkeypatch, capsys):  # noqa: F401
    from common.recommend import clamp_eta_to_now_ist, normalize_and_recommend_rows

    api, _, trips, _, _, _, _ = wired_app
    monkeypatch.setenv("AUTH_REQUIRED", "false")

    # Seed a legacy trip without manageTokenHash
    trips.items["legacy-1"] = {
        "tripId": "legacy-1",
        "status": "ACTIVE",
        "provider": "sim",
        "leg1": {"train": "12424", "date": "2026-12-18"},
        "leg2": {"train": "12418"},
        "transferStn": "CNB",
        "destStn": "PRYJ",
        "fog": "dense",
    }
    ev_patch = {
        "rawPath": "/trips/legacy-1",
        "requestContext": {"http": {"method": "PATCH", "sourceIp": "203.0.113.55"}},
        "headers": {},
        "pathParameters": {"id": "legacy-1"},
        "body": json.dumps({"fog": "clear"}),
    }
    # Allowed by default (backward-compatible during TTL window) and emits WARN log
    r_ok = api.handler(ev_patch, None)
    assert r_ok["statusCode"] == 200
    assert "legacy_trip_mutation_without_token" in capsys.readouterr().out

    # When REQUIRE_TRIP_TOKEN=true (post-48h TTL rollout), legacy trip without token is rejected with 403
    monkeypatch.setenv("REQUIRE_TRIP_TOKEN", "true")
    assert api.handler(ev_patch, None)["statusCode"] == 403
    monkeypatch.delenv("REQUIRE_TRIP_TOKEN", raising=False)

    # clamp_eta_to_now_ist advances past ETA on active IST date & cross-midnight, leaves future/old untouched
    now_ist_1500 = datetime(2026, 12, 18, 15, 0, tzinfo=IST).timestamp()
    assert clamp_eta_to_now_ist(850.0, "2026-12-18", now_epoch=now_ist_1500) == 900.0  # 14:10 -> 15:00
    assert clamp_eta_to_now_ist(960.0, "2026-12-18", now_epoch=now_ist_1500) == 960.0  # 16:00 unchanged
    now_ist_next_0030 = datetime(2026, 12, 19, 0, 30, tzinfo=IST).timestamp()
    assert clamp_eta_to_now_ist(1400.0, "2026-12-18", now_epoch=now_ist_next_0030) == 1470.0  # 23:20 -> 00:30 (+1d)
    assert clamp_eta_to_now_ist(850.0, "2026-01-15", now_epoch=now_ist_1500) == 850.0  # old test date untouched

    # Cross-midnight boarding feasibility: ETA 23:40 + 25m MCT = 00:05 (+1d)
    # 23:55 (already infeasible) and 00:04 (+1d) (margin < MCT) must be excluded; 00:05 (+1d) accepted
    rows = [
        {"station": "CNB", "train": "40001", "name": "TooEarly", "depMin": 1435, "destination": "PRYJ"},  # 23:55
        {"station": "CNB", "train": "40002", "name": "JustMissed", "depMin": 4, "destination": "PRYJ"},  # 00:04
        {"station": "CNB", "train": "40003", "name": "Catchable", "depMin": 5, "destination": "PRYJ"},   # 00:05
        {"station": "CNB", "train": "40004", "name": "DelayedCatch", "depMin": 1430, "destination": "PRYJ"},  # 23:50 + 30m = 00:20
    ]
    res = normalize_and_recommend_rows(
        raw_rows=rows,
        station="CNB",
        eta_min_of_day=1420.0,  # 23:40
        mct_min=25.0,
        destination="PRYJ",
        base_date="2026-12-18",
        suppress_next_day_if_same_day=True,
        status_lookup={"40004": {"status": "RUNNING", "delay_min": 30, "stale_min": 5}},
    )
    assert len(res.options) >= 1
    assert res.options[0]["train"] == "40003"
    assert res.options[0]["departureDate"] == "2026-12-19"
    assert all(o["effectiveDepMin"] >= 1445 and o["marginOverMctMin"] >= 0 for o in res.options)
    assert "40002" not in [o["train"] for o in res.options if o["departureDate"] == "2026-12-19"]
