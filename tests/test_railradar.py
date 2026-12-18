"""Unit tests for RailRadar adapter, RailRadarProvider, and schedule end-time calculation."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from common import railradar as rr
from common.providers import RailRadarProvider, get_provider


@pytest.fixture(autouse=True)
def _clear_railradar_cache(monkeypatch):
    rr._RESP_CACHE.clear()
    rr._API_KEY_CACHE = None
    monkeypatch.setenv("RAILRADAR_API_KEY", "test-key")
    yield
    rr._RESP_CACHE.clear()
    rr._API_KEY_CACHE = None


def _mock_resp(raw: bytes | dict):
    body = raw if isinstance(raw, bytes) else json.dumps(raw).encode("utf-8")
    m = MagicMock()
    m.read.return_value = body
    m.__enter__.return_value = m
    m.__exit__.return_value = False
    return m


def test_fetch_live_train_normal_and_caches_response():
    origin = 1_700_000_000.0
    updated_iso = datetime.fromtimestamp(origin + 1800, tz=timezone.utc).isoformat()
    sched_iso = datetime.fromtimestamp(origin + 5400, tz=timezone.utc).isoformat()
    payload = {
        "success": True,
        "data": {
            "trainName": "Rajdhani Express",
            "status": "RUNNING",
            "isLive": True,
            "lastUpdatedAt": updated_iso,
            "currentLocation": {"stationCode": "ETW", "stationName": "Etawah", "lat": 26.78, "lng": 79.02, "speedKmh": 110},
            "route": [
                {
                    "stationCode": "CNB",
                    "platform": "4",
                    "delayArrival": 18,
                    "scheduledArrival": sched_iso,
                    "provenance": "observed",
                }
            ],
        },
    }
    with patch("urllib.request.urlopen", return_value=_mock_resp(payload)) as mocked:
        rep1 = rr.fetch_live_train("12424", "2026-12-18", "CNB", 30.0, origin + 1800, origin, leg="leg1")
        rep2 = rr.fetch_live_train("12424", "2026-12-18", "CNB", 30.0, origin + 1800, origin, leg="leg1")
    assert mocked.call_count == 1  # cached
    assert rep1 == rep2
    assert rep1["delay_min"] == 18.0
    assert rep1["run_left_min"] == 60.0
    assert rep1["t_min"] == 30.0
    assert rep1["status"] == "RUNNING"
    assert rep1["platform"] == "4"
    assert rep1["source"] == "railradar-live"
    assert rep1["kind"] == "observed"


def test_fetch_live_train_does_not_fabricate_run_left_when_schedule_missing():
    origin = 1_700_000_000.0
    payload = {
        "success": True,
        "data": {
            "status": "RUNNING",
            "delayMinutes": 12,
            "route": [],
        },
    }
    with patch("urllib.request.urlopen", return_value=_mock_resp(payload)):
        rep = rr.fetch_live_train("12424", "2026-12-18", "CNB", 30.0, origin + 1800, origin)
    assert rep is not None
    assert rep["delay_min"] == 12.0
    assert rep["run_left_min"] is None  # must NOT fabricate 60.0


@pytest.mark.parametrize("raw_status,expected", [("Cancelled today", "CANCELLED"), ("Short Terminated", "SHORT_TERMINATED")])
def test_fetch_live_train_cancelled_and_short_terminated(raw_status, expected):
    origin = 1_700_000_000.0
    payload = {"success": True, "data": {"status": raw_status, "route": []}}
    with patch("urllib.request.urlopen", return_value=_mock_resp(payload)):
        rep = rr.fetch_live_train("12424", "2026-12-18", "CNB", 0.0, origin, origin)
    assert rep["status"] == expected


@pytest.mark.parametrize(
    "raw_bytes",
    [
        b'{"success": true, "data": {"delayMinutes": NaN}}',
        b'{"success": true, "data": {"delayMinutes": Infinity}}',
        b'{"success": true, "data": {"delayMinutes": -Infinity}}',
        b'not-json',
    ],
)
def test_fetch_live_train_rejects_non_finite_and_malformed_json(raw_bytes):
    with patch("urllib.request.urlopen", return_value=_mock_resp(raw_bytes)):
        assert rr.fetch_live_train("12424", "2026-12-18", "CNB", 0.0, 100.0, 0.0) is None


def test_fetch_live_train_returns_none_without_key_or_on_http_error(monkeypatch):
    monkeypatch.delenv("RAILRADAR_API_KEY", raising=False)
    with patch("boto3.client", side_effect=RuntimeError("no creds")):
        assert rr.fetch_live_train("12424", "2026-12-18", "CNB", 0.0, 100.0, 0.0) is None

    monkeypatch.setenv("RAILRADAR_API_KEY", "test-key")
    with patch("urllib.request.urlopen", side_effect=OSError("timeout")):
        assert rr.fetch_live_train("12424", "2026-12-18", "CNB", 0.0, 100.0, 0.0) is None


def test_fetch_train_schedule_and_gps_fallback_from_cache():
    sched_payload = {
        "success": True,
        "data": {
            "train": {"number": "12424", "name": "DBRT Rajdhani", "source": {"code": "NDLS"}, "destination": {"code": "DBRG"}},
            "route": [
                {"isHalt": True, "station": {"code": "CNB", "name": "Kanpur", "lat": 26.45, "lng": 80.35}, "arrival": "14:00", "departure": "14:05", "platform": "1"},
                {"isHalt": False, "station": {"code": "PASS1", "lat": 26.1, "lng": 80.8}},
            ],
        },
    }
    with patch("urllib.request.urlopen", return_value=_mock_resp(sched_payload)):
        sched = rr.fetch_train_schedule("12424")
    assert len(sched["halts"]) == 1
    assert len(sched["routePoints"]) == 2

    # Live payload omits lat/lng -> should resolve from cached schedule
    live_payload = {
        "success": True,
        "data": {"status": "RUNNING", "delayMinutes": 5, "currentLocation": {"stationCode": "CNB"}, "route": []},
    }
    with patch("urllib.request.urlopen", return_value=_mock_resp(live_payload)):
        rep = rr.fetch_live_train("12424", "2026-12-18", "CNB", 0.0, 100.0, 0.0)
    assert rep["current_lat"] == 26.45
    assert rep["current_lon"] == 80.35


def test_fetch_trains_between_multiday_rollover_and_canonical_keys():
    payload = {
        "success": True,
        "data": {
            "trains": [
                {"train": {"number": "12418", "name": "Excluded"}, "from": {"departure": "02:00"}, "to": {"code": "PRYJ", "arrival": "04:00"}},
                {"train": {"number": "12310", "name": "Tejas"}, "from": {"departure": "01:30"}, "to": {"code": "PRYJ", "arrival": "03:30"}},
                {"train": {"number": "12802", "name": "Purushottam"}, "from": {"departure": "03:00"}, "to": {"code": "PRYJ", "arrival": "05:00"}},
            ]
        },
    }
    # eta = 1500 (day 1, 01:00) + mct 20 -> earliest 1520 (day 1, 01:20)
    with patch("urllib.request.urlopen", return_value=_mock_resp(payload)):
        opts = rr.fetch_trains_between("CNB", "PRYJ", eta_min_of_day=1500.0, mct_min=20.0, exclude_train="12418", k=3)
    assert [o["train"] for o in opts] == ["12310", "12802"]
    assert opts[0]["dayOffset"] == 1
    assert opts[0]["nextDay"] is True
    assert opts[0]["waitMin"] == 30
    assert opts[0]["marginOverMctMin"] == 10
    assert opts[0]["marginStatus"] == "TIGHT"
    assert opts[0]["isDemoData"] is False
    assert opts[0]["statusVerified"] is False
    assert opts[0]["isConfirmedService"] is False
    assert opts[0]["depLabel"] == "01:30 (+1d)"
    assert opts[1]["marginStatus"] == "COMFORTABLE"

    # Multi-day (day 2): eta = 3000 (2*1440 + 120 = 02:00)
    opts2 = rr.fetch_trains_between("CNB", "PRYJ", eta_min_of_day=3000.0, mct_min=20.0, exclude_train="12418", k=3)
    assert opts2[0]["train"] == "12802"
    assert opts2[0]["dayOffset"] == 2
    assert opts2[0]["depLabel"] == "03:00 (+2d)"

    # Invalid mct_min / eta returns []
    assert rr.fetch_trains_between("CNB", "PRYJ", eta_min_of_day=float("nan"), mct_min=20.0) == []
    assert rr.fetch_trains_between("CNB", "PRYJ", eta_min_of_day=500.0, mct_min=-5.0) == []


def test_recommend_trains_between_schema_parity_dedup_malformed_and_status_lookup():
    from common.recommend import recommend_services_from_csv

    payload = {
        "success": True,
        "data": {
            "trains": [
                "not-a-dict",
                {"train": {"number": "", "name": "Missing No"}, "from": {"departure": "15:00"}, "to": {"code": "PRYJ"}},
                {"train": {"number": "12999", "name": "Bad Time"}, "from": {"departure": "25:99"}, "to": {"code": "PRYJ"}},
                {"train": {"number": "12310", "name": "Tejas"}, "from": {"departure": "15:30"}, "to": {"code": "PRYJ", "arrival": "17:30"}, "duration": 120},
                {"train": {"number": "12310", "name": "Tejas Dup"}, "from": {"departure": "15:30"}, "to": {"code": "PRYJ", "arrival": "17:30"}, "duration": 120},
                {"train": {"number": "12802", "name": "Purushottam"}, "from": {"departure": "16:00"}, "to": {"code": "PRYJ", "arrival": "18:05"}, "duration": 125},
                {"train": {"number": "12418", "name": "Prayagraj"}, "from": {"departure": "15:10"}, "to": {"code": "PRYJ", "arrival": "17:00"}, "duration": 110},
            ]
        },
    }
    with patch("urllib.request.urlopen", return_value=_mock_resp(payload)) as mocked:
        res = rr.recommend_trains_between(
            "CNB",
            "PRYJ",
            eta_min_of_day=840.0,
            mct_min=20.0,
            exclude_train="12418",
            k=5,
            base_date="2026-12-18",
        )
    # Only ONE call to trains-between (never fetches live status per candidate)
    assert mocked.call_count == 1
    assert res.coverageStatus == "LIVE_RAILRADAR"
    assert res.isDemoTimetable is False
    assert res.excludedCounts.get("malformed_row") == 3
    assert res.excludedCounts.get("duplicate") == 1
    assert res.excludedCounts.get("excluded_train") == 1
    assert [o["train"] for o in res.options] == ["12310", "12802"]

    # Compare against canonical CSV schema keys
    csv_opt = recommend_services_from_csv("CNB", 840.0, 20.0, destination="PRYJ", k=1, base_date="2026-12-18").options[0]
    for opt in res.options:
        for key in csv_opt:
            assert key in opt, f"Missing canonical key {key!r} on RailRadar option"
        # Legacy aliases preserved
        assert opt["isDemo"] is False
        assert opt["verified"] is False
        assert opt["isDemoData"] is False
        assert opt["statusVerified"] is False
        assert opt["operationalStatus"] == "UNKNOWN"
        assert opt["departureDate"] == "2026-12-18"
        assert opt["estimatedDepartureDate"] is None
        assert opt["arrLabel"] != ""
        assert opt["durationMin"] > 0

    # Optional status_lookup excludes cancelled backup
    res_status = rr.recommend_trains_between(
        "CNB",
        "PRYJ",
        eta_min_of_day=840.0,
        mct_min=20.0,
        k=5,
        status_lookup={"12310": {"status": "CANCELLED"}},
    )
    assert "12310" not in [o["train"] for o in res_status.options]
    assert res_status.excludedCounts.get("cancelled") == 1


def test_railradar_provider_factory_and_clock():
    prov = get_provider({"provider": "railradar"})
    assert isinstance(prov, RailRadarProvider)
    now_min, extra = prov.clock({"originEpoch": 1000.0}, 2800.0)
    assert now_min == 30.0
    assert extra == {}


def test_compute_schedule_end_utc_bounds(monkeypatch):
    import importlib

    for k, v in (
        ("TRIPS_TABLE", "t"),
        ("SNAPSHOTS_TABLE", "s"),
        ("TIMETABLE_TABLE", "tt"),
        ("EVALUATOR_ARN", "arn:aws:lambda:ap-south-1:000:function:ev"),
        ("SCHEDULER_ROLE_ARN", "arn:aws:iam::000:role/r"),
        ("ALERT_TOPIC_ARN", "arn:aws:sns:ap-south-1:000:x"),
        ("AWS_DEFAULT_REGION", "ap-south-1"),
    ):
        monkeypatch.setenv(k, v)
    api = importlib.import_module("tripapi.app")
    now = datetime(2026, 12, 18, 6, 0, tzinfo=timezone.utc)  # 11:30 IST

    # Sim stays at +6h
    assert api._compute_schedule_end_utc(now, "sim", "2026-12-19", 600) == now + timedelta(hours=6)
    # Live near departure (12:00 IST = 06:30 UTC -> +6h = 12:30 UTC)
    assert api._compute_schedule_end_utc(now, "railradar", "2026-12-18", 12 * 60) == datetime(2026, 12, 18, 12, 30, tzinfo=timezone.utc)
    # Live past departure clamps to min +6h
    assert api._compute_schedule_end_utc(now, "railradar", "2026-12-17", 12 * 60) == now + timedelta(hours=6)
    # Live 14h ahead (01:30 IST next day = 20:00 UTC) -> +6h = 02:00 UTC next day (+20h)
    assert api._compute_schedule_end_utc(now, "railradar", "2026-12-19", 90) == now + timedelta(hours=20)
    # Live far future clamps to max +36h
    assert api._compute_schedule_end_utc(now, "railradar", "2026-12-25", 12 * 60) == now + timedelta(hours=36)
