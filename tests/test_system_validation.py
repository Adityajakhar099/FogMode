"""Milestone 5 end-to-end system validation, security, and release-readiness tests."""
from __future__ import annotations

import json
import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from common.fogmode_risk import Report, TrainStatus, Trip, assess_connection, p_miss
from common.providers import HttpProvider, load_scenario
from common.recommend import recommend_services
from common.weather import get_route_weather
from test_integration import _http_event, wired_app  # noqa: F401

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# A. End-to-end journey validation
# ---------------------------------------------------------------------------


def test_e2e_journey_lifecycle_cross_midnight_and_margins(wired_app):
    api, _, trips, _, _, _, _ = wired_app
    # Cross-midnight journey with negative buffer (gap=15 < mct=20)
    resp = api.handler(
        _http_event(
            "POST",
            "/trips",
            {
                "leg1": {"train": " 12424 ", "date": "2026-12-31", "schedArr": "23:50"},
                "leg2": {"train": " 12418 ", "schedDep": "00:05", "originatesAtTransfer": True},
                "transferStn": "CNB",
                "destStn": "PRYJ",
                "fog": "clear",
                "scenario": "normal_journey",
            },
        ),
        None,
    )
    assert resp["statusCode"] == 201
    tid = json.loads(resp["body"])["tripId"]
    get_res = json.loads(api.handler(_http_event("GET", f"/trips/{tid}", path_params={"id": tid}), None)["body"])
    trip = get_res["trip"]
    assert trip["crossesMidnight"] is True
    assert trip["leg2"]["date"] == "2027-01-01"
    assert trip["leg1"]["train"] == "12424"
    assert trip["leg2"]["train"] == "12418"
    assert trip["gapMin"] == 15
    assert trip["mctMin"] == 20

    # Patch valid field
    p_res = api.handler(
        _http_event("PATCH", f"/trips/{tid}", {"fog": "light", "dropFeedLeg2": True}, path_params={"id": tid}),
        None,
    )
    assert p_res["statusCode"] == 200

    # Tick and explain
    t_res = api.handler(_http_event("POST", f"/trips/{tid}/tick", path_params={"id": tid}), None)
    assert t_res["statusCode"] == 200
    e_res = api.handler(
        _http_event("POST", f"/trips/{tid}/explain", {"question": "Why is my connection risky?"}, path_params={"id": tid}),
        None,
    )
    assert e_res["statusCode"] == 200
    assert set(json.loads(e_res["body"]).keys()) == {"answer", "facts", "engine", "disclaimer"}

    # Delete
    d_res = api.handler(_http_event("DELETE", f"/trips/{tid}", path_params={"id": tid}), None)
    assert d_res["statusCode"] == 200
    assert trips.get_item(Key={"tripId": tid})["Item"]["status"] == "ENDED"


def test_e2e_cancelled_and_short_terminated_legs(wired_app, monkeypatch):
    api, ev, trips, _, _, _, _ = wired_app
    for case, l1_rep, l2_rep, expect_withheld in (
        (
            "leg1_cancelled",
            {"t_min": 60, "status": "CANCELLED", "source": "s", "kind": "observed"},
            {"t_min": 60, "delay_min": 0, "run_left_min": 120, "status": "RUNNING", "source": "s", "kind": "observed"},
            True,
        ),
        (
            "leg2_cancelled",
            {"t_min": 60, "delay_min": 5, "run_left_min": 120, "status": "RUNNING", "source": "s", "kind": "observed"},
            {"t_min": 60, "status": "CANCELLED", "source": "s", "kind": "observed"},
            False,
        ),
        (
            "leg1_short_before",
            {"t_min": 60, "delay_min": 5, "status": "SHORT_TERMINATED", "terminated_at": "AGC", "source": "s", "kind": "observed"},
            {"t_min": 60, "delay_min": 0, "run_left_min": 120, "status": "RUNNING", "source": "s", "kind": "observed"},
            True,
        ),
    ):
        tid = f"sys-{case}"
        trips.put_item(
            {
                "tripId": tid,
                "userId": "test-user-1",
                "status": "ACTIVE",
                "state": "UNKNOWN",
                "fog": "clear",
                "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
                "leg2": {"train": "12418", "date": "2026-12-17", "schedDep": "14:45"},
                "transferStn": "CNB",
                "destStn": "PRYJ",
                "arrMinOfDay": 840,
                "depMinOfDay": 885,
                "gapMin": 45,
                "mctMin": 20,
                "version": 1,
            }
        )

        class _P:
            def clock(self, trip, now_epoch):
                return 60.0, {}

            def fetch(self, train_no, d, stn, now_min, trip, leg="leg1"):
                return l1_rep if leg == "leg1" else l2_rep

        monkeypatch.setattr(ev, "get_provider", lambda t, _p=_P(): _p)
        ev.handler({"tripId": tid}, None)
        body = json.loads(api.handler(_http_event("GET", f"/trips/{tid}", path_params={"id": tid}), None)["body"])
        assert body["trip"]["state"] == "DISRUPTED"
        assert body["trip"]["disrupted"] is True
        if expect_withheld:
            assert body["recommendations"]["coverageStatus"] == "WITHHELD"
            assert body["options"] == []
        else:
            assert body["recommendations"]["coverageStatus"] != "WITHHELD"


# ---------------------------------------------------------------------------
# B. Risk engine: negative sigma validation & continuity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad", [-1.0, -0.001, float("nan"), float("inf"), float("-inf"), True, None])
def test_p_miss_rejects_invalid_sigmas(bad):
    trip = Trip(gap_min=45, mct_min=20)
    with pytest.raises(ValueError):
        p_miss(trip, 10.0, bad, 0.0, 5.0)
    with pytest.raises(ValueError):
        p_miss(trip, 10.0, 5.0, 0.0, bad)


def test_missing_leg2_never_returns_safe():
    trip = Trip(gap_min=60, mct_min=15)
    res = assess_connection(trip, 60, [Report(60, 0.0, 120)], [], fog="clear", prev_state="SAFE")
    assert res.state == "UNKNOWN"
    assert res.conditional_on_leg2_schedule is True
    assert res.fresh_for_recovery is False


# ---------------------------------------------------------------------------
# C. Weather validation: stub separation & failure fallback
# ---------------------------------------------------------------------------


def test_route_weather_stub_segment_does_not_leak_other_station_visibility():
    pf = {
        "source": "open-meteo",
        "kind": "forecast",
        "minVisibilityM": 100.0,
        "isPartial": False,
        "segments": [
            {"station": "TDL", "minVisibilityM": 100.0},
            {"station": "CNB", "isPartial": False},  # intentionally missing minVisibilityM
        ],
    }
    w = get_route_weather("CNB", fallback_fog="light", leg="leg2", prefetched_weather=pf)
    # Must NOT borrow TDL's 100 m dense fog; falls back to configured preset "light"
    assert w["minVisibilityM"] is None
    assert w["fogCategory"] == "light"
    assert w["source"] == "manual-preset"


# ---------------------------------------------------------------------------
# D. Recommendation & seed_timetable demo tagging
# ---------------------------------------------------------------------------


def test_seed_timetable_tags_demo_rows_and_recommend_respects_is_demo():
    import importlib.util

    spec = importlib.util.spec_from_file_location("seed_timetable", REPO_ROOT / "scripts" / "seed_timetable.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    captured = []

    class _Batch:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def put_item(self, Item):
            captured.append(Item)

    class _Tbl:
        def batch_writer(self):
            return _Batch()

    class _Ddb:
        def Table(self, name):
            return _Tbl()

    with patch("boto3.resource", return_value=_Ddb()), patch.object(sys, "argv", ["seed_timetable.py", "T"]):
        mod.main()

    assert len(captured) > 0
    assert all(item["isDemo"] is True and item["source"] == "demo-timetable-csv" for item in captured)

    # Even if "(Demo)" were stripped from the train name, isDemo=True still marks it demo & unconfirmed
    stripped = [{**captured[0], "name": "Howrah Rajdhani Express"}]

    class _QueryTbl:
        def query(self, **kwargs):
            return {"Items": stripped}

    rec = recommend_services(_QueryTbl(), "CNB", eta_min_of_day=800, mct_min=20, destination="PRYJ")
    assert len(rec.options) == 1
    assert rec.options[0]["isDemoData"] is True
    assert rec.options[0]["isConfirmedService"] is False


# ---------------------------------------------------------------------------
# E. Frontend/backend contract & snapshot pagination
# ---------------------------------------------------------------------------


def test_get_trip_snapshot_pagination_returns_latest_200_chronologically(wired_app, monkeypatch):
    api, _, trips, _, _, _, _ = wired_app
    tid = "snap-260"
    trips.put_item(
        {
            "tripId": tid,
            "userId": "test-user-1",
            "status": "ACTIVE",
            "state": "SAFE",
            "fog": "clear",
            "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
            "leg2": {"train": "12418", "date": "2026-12-17", "schedDep": "14:45"},
            "transferStn": "CNB",
            "destStn": "PRYJ",
            "arrMinOfDay": 840,
            "gapMin": 45,
            "mctMin": 20,
            "mu": Decimal("5.0"),
            "sigma": Decimal("4.0"),
            "version": 1,
        }
    )

    # 260 snapshots served in pages of 70 (descending by ts)
    all_desc = [{"tripId": tid, "ts": i, "nowMin": float(i), "state": "SAFE", "alert": False} for i in range(260, 0, -1)]

    class _PagedSnaps:
        def query(self, KeyConditionExpression, ScanIndexForward=True, Limit=50, ExclusiveStartKey=None):
            assert ScanIndexForward is False
            start = 0 if ExclusiveStartKey is None else ExclusiveStartKey["idx"]
            chunk_size = min(70, Limit)
            chunk = all_desc[start : start + chunk_size]
            out = {"Items": chunk}
            if start + chunk_size < len(all_desc):
                out["LastEvaluatedKey"] = {"idx": start + chunk_size}
            return out

    monkeypatch.setattr(api, "SNAPS", _PagedSnaps())
    body = json.loads(api.handler(_http_event("GET", f"/trips/{tid}", path_params={"id": tid}), None)["body"])
    snaps = body["snapshots"]
    assert len(snaps) == 200
    assert snaps[0]["ts"] == 61
    assert snaps[-1]["ts"] == 260


def test_get_trip_response_matches_frontend_contract_and_legacy_trip(wired_app):
    api, _, trips, _, _, _, _ = wired_app
    # Minimal legacy trip missing all Milestone 3/4 fields
    trips.put_item(
        {
            "tripId": "legacy-ui",
            "userId": "test-user-1",
            "status": "ACTIVE",
            "state": "UNKNOWN",
            "fog": "dense",
            "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
            "leg2": {"train": "12418", "date": "2026-12-17", "schedDep": "14:45"},
            "transferStn": "CNB",
            "arrMinOfDay": 840,
            "gapMin": 45,
            "mctMin": 20,
            "version": 1,
        }
    )
    resp = api.handler(_http_event("GET", "/trips/legacy-ui", path_params={"id": "legacy-ui"}), None)
    assert resp["statusCode"] == 200
    body = json.loads(resp["body"])
    assert set(body.keys()) == {"trip", "snapshots", "alerts", "options", "recommendations"}


# ---------------------------------------------------------------------------
# F. Operational & security validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_name", ["../data/stations", "..\\data\\stations", "a/b", "a\\b", "", "fog.patch", None, 123])
def test_load_scenario_blocks_path_traversal(bad_name):
    with pytest.raises(ValueError):
        load_scenario(bad_name)


def test_http_provider_url_encodes_query_parameters():
    captured_urls = []
    mock_resp = MagicMock()
    mock_resp.read.return_value = b'{"status": "running", "delay_min": 5, "run_left_min": 60, "t_min": 30}'
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.__exit__.return_value = False

    def _fake_open(req, timeout=3.0):
        captured_urls.append(req.full_url)
        return mock_resp

    prov = HttpProvider(base_url="https://example.test")
    with patch("urllib.request.urlopen", side_effect=_fake_open):
        prov.fetch("12424&station=EVIL", "2026-12-17", "C N B", 30.0, {})
    assert len(captured_urls) == 1
    assert "train=12424%26station%3DEVIL" in captured_urls[0]
    assert "station=C+N+B" in captured_urls[0]
    assert captured_urls[0].count("station=") == 1


@pytest.mark.parametrize(
    "raw_body",
    [
        "{not-json",
        "[1, 2, 3]",
        '"just a string"',
        '{"leg1": {"schedArr": "25:00"}, "leg2": {"schedDep": "14:45"}}',
        '{"leg1": {"schedArr": "14:00"}, "leg2": {"schedDep": "12:99"}}',
        '{"leg1": {"schedArr": "bad"}, "leg2": {"schedDep": "14:45"}}',
        '{"leg1": {"train": "   "}}',
        '{"leg2": {"train": ""}}',
        '{"leg1": "not-a-dict"}',
        '{"transferStn": "CNB", "destStn": "CNB"}',
        '{"mctMin": -5}',
        '{"mctMin": true}',
        '{"mctMin": NaN}',
        '{"mctMin": Infinity}',
        '{"mctMin": "abc"}',
        '{"fog": "blizzard"}',
        '{"provider": "ftp"}',
        '{"scenario": "../data/stations"}',
        '{"profile": "sprint"}',
        '{"email": "not-an-email"}',
        '{"useLiveWeather": "yes"}',
    ],
)
def test_tripapi_rejects_malformed_create_inputs_with_400(wired_app, raw_body):
    api, _, trips, _, _, _, _ = wired_app
    event = {
        "requestContext": {
            "http": {"method": "POST"},
            "authorizer": {"jwt": {"claims": {"sub": "test-user-1"}}},
        },
        "rawPath": "/trips",
        "pathParameters": {},
        "body": raw_body,
    }
    resp = api.handler(event, None)
    assert resp["statusCode"] == 400
    assert "error" in json.loads(resp["body"])
    assert len(trips.items) == 0


def test_tripapi_patch_and_delete_nonexistent_return_404_without_creating_rows(wired_app):
    api, _, trips, _, _, _, _ = wired_app
    p_res = api.handler(_http_event("PATCH", "/trips/nope", {"fog": "light"}, path_params={"id": "nope"}), None)
    assert p_res["statusCode"] == 404
    assert "nope" not in trips.items

    d_res = api.handler(_http_event("DELETE", "/trips/nope", path_params={"id": "nope"}), None)
    assert d_res["statusCode"] == 404
    assert "nope" not in trips.items


@pytest.mark.parametrize(
    "bad_patch",
    [
        {"fog": "blizzard"},
        {"fog": 123},
        {"dropFeed": "yes"},
        {"dropFeedLeg2": 1},
        {"useLiveWeather": "true"},
        {"scenario": "../data/stations"},
        {"unknownKey": 1},
    ],
)
def test_tripapi_patch_rejects_invalid_fields_with_400(wired_app, bad_patch):
    api, _, trips, _, _, _, _ = wired_app
    trips.put_item({"tripId": "t1", "userId": "test-user-1", "status": "ACTIVE"})
    res = api.handler(_http_event("PATCH", "/trips/t1", bad_patch, path_params={"id": "t1"}), None)
    assert res["statusCode"] == 400


def test_tripapi_unhandled_error_returns_500_without_leaking_details(wired_app, monkeypatch):
    api, _, _, _, _, _, _ = wired_app
    monkeypatch.setattr(api, "_list_scenarios", MagicMock(side_effect=RuntimeError("secret-db-token")))
    resp = api.handler(_http_event("GET", "/scenarios"), None)
    assert resp["statusCode"] == 500
    body = json.loads(resp["body"])
    assert body == {"error": "Internal server error"}
    assert "secret-db-token" not in resp["body"]


def test_no_hardcoded_personal_email_in_deploy_or_sample_event():
    deploy_txt = (REPO_ROOT / "scripts" / "deploy.ps1").read_text(encoding="utf-8")
    sample_txt = (REPO_ROOT / "events" / "sample_trip.json").read_text(encoding="utf-8")
    assert "adityajakhar182@gmail.com" not in deploy_txt
    assert "adityajakhar182@gmail.com" not in sample_txt
