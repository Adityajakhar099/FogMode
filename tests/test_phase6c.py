"""Phase 6C tests: platform-change detection (R8), nearby hotels (Overpass), and multi-leg journeys."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from common.fogmode_risk import normalize_platform, should_alert
from common.messages import render_alert
from test_integration import _http_event, wired_app  # noqa: F401


# ---------------------------------------------------------------------------
# Feature 2: Platform-change detection & R8 alerts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("4", "4"),
        (4, "4"),
        ("04", "4"),
        ("pf 4", "4"),
        ("PF-04", "4"),
        ("Platform #4A", "4A"),
        ("PLAT: 12B", "12B"),
        ("1A", "1A"),
        ("3/4", "3/4"),
        (None, None),
        (True, None),
        ("", None),
        ("  ", None),
        ("-", None),
        ("--", None),
        ("N/A", None),
        ("TBD", None),
        ("0", None),
        ("NONE", None),
        ("<script>1</script>", None),
        ("PLATFORMTOOLONG12345", None),
    ],
)
def test_normalize_platform(raw, expected):
    assert normalize_platform(raw) == expected


def test_platform_change_baseline_ignores_scheduled_and_deduplicates_r8(wired_app, monkeypatch):
    _, ev, trips, snaps, _, sns_mock, _ = wired_app

    # Scheduled platform is "1", but NO live platform reading yet.
    trips.put_item(
        {
            "tripId": "pf-1",
            "userId": "user-a",
            "email": "alice@example.com",
            "status": "ACTIVE",
            "state": "SAFE",
            "alertedState": "SAFE",
            "fog": "clear",
            "provider": "railradar",
            "leg1": {"train": "12424", "date": "2026-12-18", "schedArr": "14:00", "platform": "1"},
            "leg2": {"train": "12418", "date": "2026-12-18", "schedDep": "14:45", "platform": "2"},
            "transferStn": "CNB",
            "destStn": "PRYJ",
            "arrMinOfDay": 840,
            "depMinOfDay": 885,
            "gapMin": 45,
            "mctMin": 20,
            "version": 1,
        }
    )

    state = {"t": 10.0, "pf1": "PF-04", "kind": "observed", "delay1": 0.0}

    class _Prov:
        def clock(self, trip, now_epoch):
            return state["t"], {}

        def fetch(self, train_no, d, stn, now_min, trip, leg="leg1"):
            if leg == "leg1":
                return {
                    "t_min": state["t"],
                    "delay_min": state["delay1"],
                    "run_left_min": 60.0,
                    "status": "RUNNING",
                    "source": "railradar-live",
                    "kind": state["kind"],
                    "platform": state["pf1"],
                }
            return {
                "t_min": state["t"],
                "delay_min": 0.0,
                "run_left_min": 105.0,
                "status": "RUNNING",
                "source": "railradar-live",
                "kind": "observed",
                "platform": "2",
            }

    monkeypatch.setattr(ev, "get_provider", lambda t: _Prov())

    # Tick 1: first valid live reading "PF-04" differs from scheduled "1" -> establishes baseline, NO alert!
    r1 = ev.handler({"tripId": "pf-1"}, None)
    assert r1["alert"] is False
    assert "platformChanges" not in r1
    assert trips.get_item(Key={"tripId": "pf-1"})["Item"]["lastKnownPlatforms"]["leg1"] == "4"
    sns_mock.publish.assert_not_called()

    # Tick 2: formatting-only change "Platform 4" -> NO alert!
    state.update({"t": 15.0, "pf1": "Platform 4"})
    r2 = ev.handler({"tripId": "pf-1"}, None)
    assert r2["alert"] is False
    sns_mock.publish.assert_not_called()

    # Tick 3: missing platform None -> NO alert, baseline preserved!
    state.update({"t": 20.0, "pf1": None})
    r3 = ev.handler({"tripId": "pf-1"}, None)
    assert r3["alert"] is False
    assert trips.get_item(Key={"tripId": "pf-1"})["Item"]["lastKnownPlatforms"]["leg1"] == "4"
    sns_mock.publish.assert_not_called()

    # Tick 4: genuine change 4 -> 7 (estimated) -> fires R8, preserves alertedState="SAFE"
    state.update({"t": 25.0, "pf1": "7", "kind": "estimated"})
    r4 = ev.handler({"tripId": "pf-1"}, None)
    assert r4["alert"] is True
    assert r4["why"].startswith("platform changed:")
    assert len(r4["platformChanges"]) == 1
    assert r4["platformChanges"][0]["from"] == "4"
    assert r4["platformChanges"][0]["to"] == "7"
    assert r4["platformChanges"][0]["kind"] == "estimated"
    assert trips.get_item(Key={"tripId": "pf-1"})["Item"]["alertedState"] == "SAFE"
    assert sns_mock.publish.call_count == 1
    msg_body = sns_mock.publish.call_args.kwargs["Message"]
    assert "estimated" in msg_body.lower()
    assert "PF 4 to PF 7" in msg_body

    # Tick 5: repeated "7" -> deduplicated, NO second alert!
    state.update({"t": 30.0, "pf1": "PF 7"})
    r5 = ev.handler({"tripId": "pf-1"}, None)
    assert r5["alert"] is False
    assert sns_mock.publish.call_count == 1

    # Tick 6: rapid flip-flop 7 -> 4 within 15-min cooldown -> suppressed!
    state.update({"t": 35.0, "pf1": "4"})
    r6 = ev.handler({"tripId": "pf-1"}, None)
    assert r6["alert"] is False
    assert sns_mock.publish.call_count == 1

    # Tick 7: genuine later change 7 -> 9 (baseline stayed 7 because tick 6 was suppressed) AND huge delay -> R1 + R8 bundled
    state.update({"t": 55.0, "pf1": "9", "delay1": 80.0, "kind": "observed"})
    r7 = ev.handler({"tripId": "pf-1"}, None)
    assert r7["alert"] is True
    assert "escalated" in r7["why"]
    assert sns_mock.publish.call_count == 2  # only 1 email for BOTH escalation + platform change!
    combined_body = sns_mock.publish.call_args.kwargs["Message"]
    assert "PF 7 to PF 9" in combined_body
    assert "live observation" in combined_body.lower()
    assert trips.get_item(Key={"tripId": "pf-1"})["Item"]["alertedState"] in ("AT_RISK", "CRITICAL")


def test_should_alert_r8_respects_4h_horizon_and_render_alert_simulated():
    pc = [{"train": "12424", "station": "CNB", "from": "1", "to": "3", "kind": "simulated"}]
    assert should_alert("SAFE", "SAFE", 0.05, None, 10.0, None, 2.0, eta_left_min=200.0, platform_changes=pc)[0] is True
    assert should_alert("SAFE", "SAFE", 0.05, None, 10.0, None, 2.0, eta_left_min=300.0, platform_changes=pc)[0] is False

    subj, body = render_alert(
        {"leg1": {"train": "12424"}, "leg2": {"train": "12418"}, "transferStn": "CNB", "gapMin": 45, "mctMin": 20},
        "SAFE",
        0.05,
        "platform changed: 12424 PF 1->3",
        0.0,
        2.0,
        [],
        platform_changes=pc,
    )
    assert "Platform change" in subj
    assert "simulated" in body.lower()


# ---------------------------------------------------------------------------
# Feature 3: Nearby hotel locations (OpenStreetMap Overpass)
# ---------------------------------------------------------------------------


def _mock_http_resp(raw: bytes | dict):
    body = raw if isinstance(raw, bytes) else json.dumps(raw).encode("utf-8")
    m = MagicMock()
    m.read.return_value = body
    m.__enter__.return_value = m
    m.__exit__.return_value = False
    return m


def test_hotels_adapter_parsing_dedup_sanitization_cache_and_failures():
    from common import hotels as hm

    hm._CACHE.clear()
    payload = {
        "elements": [
            {"type": "node", "id": 1, "lat": 26.454, "lon": 80.351, "tags": {"tourism": "hotel"}},  # unnamed -> skipped
            {"type": "node", "id": 2, "lat": 95.0, "lon": 80.35, "tags": {"name": "Bad Lat", "tourism": "hotel"}},  # invalid coord
            {"type": "node", "id": 3, "lat": 26.460, "lon": 80.351, "tags": {"name": "Far Inn", "tourism": "guest_house", "website": "javascript:alert(1)"}},
            {"type": "way", "id": 4, "center": {"lat": 26.4545, "lon": 80.3515}, "tags": {"name": "Near Palace", "tourism": "hotel", "website": "https://nearpalace.example", "addr:street": "Station Rd"}},
            {"type": "node", "id": 5, "lat": 26.4545, "lon": 80.3515, "tags": {"name": "near palace", "tourism": "hotel"}},  # dup
            {"type": "node", "id": 6, "lat": 26.455, "lon": 80.352, "tags": {"name": "Shop", "tourism": "museum"}},  # wrong category
        ]
    }
    with patch("urllib.request.urlopen", return_value=_mock_http_resp(payload)) as mocked:
        res1 = hm.find_nearby_hotels("CNB", 26.4539, 80.3510, station_name="Kanpur Central", radius_m=99999, limit=50)
        res2 = hm.find_nearby_hotels("CNB", 26.4539, 80.3510, station_name="Kanpur Central", radius_m=99999, limit=1)
    assert mocked.call_count == 1  # cached
    assert res1["radiusM"] == hm.MAX_RADIUS_M  # clamped
    assert res1["availabilityVerified"] is False
    assert res1["bookingStatusVerified"] is False
    assert res1["pricingVerified"] is False
    assert res1["disclaimer"] == "Locations only. Live room availability, prices and booking status are not verified."
    assert res1["attribution"] == "© OpenStreetMap contributors"
    assert res1["status"] == "OK"
    assert [h["name"] for h in res1["hotels"]] == ["Near Palace", "Far Inn"]
    assert res1["hotels"][0]["website"] == "https://nearpalace.example"
    assert res1["hotels"][0]["address"] == "Station Rd"
    assert res1["hotels"][1]["website"] is None  # javascript: stripped
    assert len(res2["hotels"]) == 1

    # Non-finite JSON -> UNAVAILABLE
    hm._CACHE.clear()
    with patch("urllib.request.urlopen", return_value=_mock_http_resp(b'{"elements": [{"lat": NaN}]}')):
        bad_res = hm.find_nearby_hotels("CNB", 26.4539, 80.3510)
    assert bad_res["status"] == "UNAVAILABLE"
    assert bad_res["hotels"] == []

    # Network failure -> UNAVAILABLE
    with patch("urllib.request.urlopen", side_effect=OSError("timeout")):
        err_res = hm.find_nearby_hotels("CNB", 26.4539, 80.3510)
    assert err_res["status"] == "UNAVAILABLE"


def test_hotels_api_auth_ownership_rate_limit_and_template(wired_app, monkeypatch):
    from common import hotels as hm

    api, _, trips, _, _, _, _ = wired_app
    hm._CACHE.clear()

    # Unauthenticated -> 401
    assert api.handler(_http_event("GET", "/hotels/CNB", path_params={"station": "CNB"}, auth=False), None)["statusCode"] == 401
    # Invalid station -> 400
    assert api.handler(_http_event("GET", "/hotels/../etc", path_params={"station": "../etc"}, user_id="u1"), None)["statusCode"] == 400
    # Invalid radius -> 400
    assert api.handler(_http_event("GET", "/hotels/CNB", path_params={"station": "CNB"}, query_params={"radius": "abc"}, user_id="u1"), None)["statusCode"] == 400

    # Unknown station without tripId -> COORDINATES_UNAVAILABLE (ignores arbitrary client lat/lon!)
    unk = api.handler(
        _http_event("GET", "/hotels/XYZ", path_params={"station": "XYZ"}, query_params={"lat": "26.4", "lon": "80.3"}, user_id="u1"),
        None,
    )
    assert unk["statusCode"] == 200
    assert json.loads(unk["body"])["status"] == "COORDINATES_UNAVAILABLE"

    # Trip-based coord lookup enforces ownership (403 for other user)
    from decimal import Decimal

    trips.put_item(
        {
            "tripId": "t-coords",
            "userId": "u1",
            "leg1": {"routeCoords": {"XYZ": {"name": "XYZ Jn", "lat": Decimal("25.0"), "lon": Decimal("82.0")}}},
        }
    )
    forb = api.handler(
        _http_event("GET", "/hotels/XYZ", path_params={"station": "XYZ"}, query_params={"tripId": "t-coords"}, user_id="u2"),
        None,
    )
    assert forb["statusCode"] == 403

    # Owner resolves coords from trip and succeeds
    with patch("urllib.request.urlopen", return_value=_mock_http_resp({"elements": []})):
        ok = api.handler(
            _http_event("GET", "/hotels/XYZ", path_params={"station": "XYZ"}, query_params={"tripId": "t-coords"}, user_id="u1"),
            None,
        )
    assert ok["statusCode"] == 200
    assert json.loads(ok["body"])["status"] == "NO_RESULTS"

    # Overpass atomic rate limit: 10/min -> 11th returns 429
    with patch("urllib.request.urlopen", return_value=_mock_http_resp({"elements": []})):
        for _ in range(api.MAX_OVERPASS_REQ_PER_MIN):
            r = api.handler(_http_event("GET", "/hotels/CNB", path_params={"station": "CNB"}, user_id="u-rl"), None)
            assert r["statusCode"] == 200
        r_block = api.handler(_http_event("GET", "/hotels/CNB", path_params={"station": "CNB"}, user_id="u-rl"), None)
        assert r_block["statusCode"] == 429

    # Verify template.yaml contains approved Hotels route
    tpl = (Path(__file__).resolve().parents[1] / "template.yaml").read_text(encoding="utf-8")
    assert "Hotels:" in tpl
    assert "Path: '/hotels/{station}'" in tpl


# ---------------------------------------------------------------------------
# Feature 4: Backward-compatible multi-leg journeys
# ---------------------------------------------------------------------------


def test_multileg_creation_validation_mirroring_and_cross_midnight(wired_app):
    api, _, trips, _, _, _, _ = wired_app

    # Invalid leg counts (< 2 or > 4) -> 400
    assert api.handler(_http_event("POST", "/trips", {"legs": [{"train": "12424"}]}, user_id="u-ml"), None)["statusCode"] == 400
    assert (
        api.handler(
            _http_event("POST", "/trips", {"legs": [{"train": f"1200{i}"} for i in range(5)]}, user_id="u-ml"),
            None,
        )["statusCode"]
        == 400
    )

    # Legacy 2-leg payload still synthesizes legs[] and transfers[] and keeps 5-key GET response
    r2 = api.handler(
        _http_event(
            "POST",
            "/trips",
            {
                "leg1": {"train": "12424", "date": "2026-12-18", "schedArr": "14:00"},
                "leg2": {"train": "12418", "schedDep": "14:45"},
                "transferStn": "CNB",
                "destStn": "PRYJ",
                "scenario": "normal_journey",
            },
            user_id="u-ml",
        ),
        None,
    )
    assert r2["statusCode"] == 201
    tid2 = json.loads(r2["body"])["tripId"]
    raw2 = trips.get_item(Key={"tripId": tid2})["Item"]
    assert len(raw2["legs"]) == 2
    assert len(raw2["transfers"]) == 1
    assert raw2["overallRiskKind"] == "worst_transfer_heuristic"
    g2 = json.loads(api.handler(_http_event("GET", f"/trips/{tid2}", path_params={"id": tid2}, user_id="u-ml"), None)["body"])
    assert set(g2.keys()) == {"trip", "snapshots", "alerts", "options", "recommendations"}

    # 3-leg payload with cross-midnight on transfer 2
    r3 = api.handler(
        _http_event(
            "POST",
            "/trips",
            {
                "legs": [
                    {"train": "12424", "date": "2026-12-18", "schedArr": "20:00"},
                    {"train": "12418", "schedDep": "20:45"},
                    {"train": "12302", "schedDep": "00:30", "destStn": "PNBE"},
                ],
                "transfers": [
                    {"station": "CNB", "destStn": "PRYJ"},
                    {"station": "PRYJ", "destStn": "PNBE", "schedArr": "23:45", "schedDep": "00:30"},
                ],
                "scenario": "normal_journey",
            },
            user_id="u-ml",
        ),
        None,
    )
    assert r3["statusCode"] == 201
    tid3 = json.loads(r3["body"])["tripId"]
    raw3 = trips.get_item(Key={"tripId": tid3})["Item"]
    # Legacy fields mirrored from first 2 legs / transfer 0
    assert raw3["leg1"]["train"] == "12424"
    assert raw3["leg2"]["train"] == "12418"
    assert raw3["transferStn"] == "CNB"
    assert raw3["destStn"] == "PRYJ"
    assert len(raw3["legs"]) == 3
    assert len(raw3["transfers"]) == 2
    assert raw3["transfers"][1]["crossesMidnight"] is True
    assert raw3["transfers"][1]["gapMin"] == 45
    assert raw3["legs"][2]["date"] == "2026-12-19"

    # GET multi-leg trip returns transferRecommendations[] and supports transferIndex
    g3 = json.loads(
        api.handler(
            _http_event("GET", f"/trips/{tid3}", path_params={"id": tid3}, query_params={"transferIndex": "1"}, user_id="u-ml"),
            None,
        )["body"]
    )
    assert len(g3["transferRecommendations"]) == 2
    assert g3["selectedTransferIndex"] == 1
    assert g3["recommendations"]["station"] == "PRYJ"


def test_multileg_evaluator_parallel_fetch_worst_transfer_and_failure_isolation(wired_app, monkeypatch):
    _, ev, trips, _, _, _, _ = wired_app

    # Seed 3-leg trip directly to control provider cleanly
    trips.put_item(
        {
            "tripId": "ml-eval-1",
            "userId": "u-eval",
            "status": "ACTIVE",
            "state": "UNKNOWN",
            "alertedState": "UNKNOWN",
            "fog": "clear",
            "provider": "railradar",
            "leg1": {"train": "12424", "date": "2026-12-18", "schedArr": "14:00"},
            "leg2": {"train": "12418", "date": "2026-12-18", "schedDep": "14:45"},
            "legs": [
                {"train": "12424", "date": "2026-12-18", "schedArr": "14:00"},
                {"train": "12418", "date": "2026-12-18", "schedDep": "14:45", "schedArr": "18:00"},
                {"train": "12302", "date": "2026-12-18", "schedDep": "18:45", "destStn": "PNBE"},
            ],
            "transfers": [
                {"index": 0, "fromLeg": 0, "toLeg": 1, "station": "CNB", "destStn": "PRYJ", "arrMinOfDay": 840, "depMinOfDay": 885, "gapMin": 45, "mctMin": 20},
                {"index": 1, "fromLeg": 1, "toLeg": 2, "station": "PRYJ", "destStn": "PNBE", "arrMinOfDay": 1080, "depMinOfDay": 1125, "gapMin": 45, "mctMin": 20},
            ],
            "transferStn": "CNB",
            "destStn": "PRYJ",
            "arrMinOfDay": 840,
            "depMinOfDay": 885,
            "gapMin": 45,
            "mctMin": 20,
            "version": 1,
        }
    )

    class _MixedProv:
        def clock(self, trip, now_epoch):
            return 30.0, {}

        def fetch(self, train_no, d, stn, now_min, trip, leg="leg1"):
            if train_no == "12302":
                raise RuntimeError("transient upstream failure")  # must not crash evaluator!
            return {"t_min": 30.0, "delay_min": 0.0, "run_left_min": 60.0, "status": "RUNNING", "source": "railradar-live", "kind": "observed"}

    monkeypatch.setattr(ev, "get_provider", lambda t: _MixedProv())
    out = ev.handler({"tripId": "ml-eval-1"}, None)
    assert out["overallRiskKind"] == "worst_transfer_heuristic"
    stored = trips.get_item(Key={"tripId": "ml-eval-1"})["Item"]
    assert stored["state"] == "SAFE"  # transfer 0 has fresh on-time both legs
    assert stored["transfers"][1]["state"] == "UNKNOWN"  # leg 3 failed -> conservative UNKNOWN
    assert stored["overallState"] == "UNKNOWN"  # worst transfer (SAFE + UNKNOWN -> UNKNOWN)
    assert stored["overallRiskKind"] == "worst_transfer_heuristic"

    # Now leg 3 returns CANCELLED -> overallState becomes DISRUPTED while transfer 0 stays SAFE
    class _DisruptedProv(_MixedProv):
        def clock(self, trip, now_epoch):
            return 35.0, {}

        def fetch(self, train_no, d, stn, now_min, trip, leg="leg1"):
            if train_no == "12302":
                return {"t_min": 35.0, "delay_min": None, "status": "CANCELLED", "source": "railradar-live", "kind": "observed"}
            return {"t_min": 35.0, "delay_min": 0.0, "run_left_min": 55.0, "status": "RUNNING", "source": "railradar-live", "kind": "observed"}

    monkeypatch.setattr(ev, "get_provider", lambda t: _DisruptedProv())
    out2 = ev.handler({"tripId": "ml-eval-1"}, None)
    assert out2["overallState"] == "DISRUPTED"
    assert out2["state"] == "SAFE"


# ---------------------------------------------------------------------------
# Phase 6C.1 Regression Tests (3 HIGH + 4 MEDIUM audit findings)
# ---------------------------------------------------------------------------


def _seed_3leg_trip(trips, trip_id: str, **overrides):
    item = {
        "tripId": trip_id,
        "userId": "u-6c1",
        "email": "alice@example.com",
        "status": "ACTIVE",
        "state": "UNKNOWN",
        "alertedState": "UNKNOWN",
        "fog": "clear",
        "provider": "railradar",
        "leg1": {"train": "12424", "date": "2026-12-18", "schedArr": "14:00"},
        "leg2": {"train": "12418", "date": "2026-12-18", "schedDep": "14:45", "schedArr": "18:00"},
        "legs": [
            {"train": "12424", "date": "2026-12-18", "schedArr": "14:00"},
            {"train": "12418", "date": "2026-12-18", "schedDep": "14:45", "schedArr": "18:00"},
            {"train": "12302", "date": "2026-12-18", "schedDep": "18:45", "destStn": "PNBE"},
        ],
        "transfers": [
            {"index": 0, "fromLeg": 0, "toLeg": 1, "station": "CNB", "destStn": "PRYJ", "arrMinOfDay": 840, "depMinOfDay": 885, "gapMin": 45, "mctMin": 20},
            {"index": 1, "fromLeg": 1, "toLeg": 2, "station": "PRYJ", "destStn": "PNBE", "arrMinOfDay": 1080, "depMinOfDay": 1125, "gapMin": 45, "mctMin": 20},
        ],
        "transferStn": "CNB",
        "destStn": "PRYJ",
        "arrMinOfDay": 840,
        "depMinOfDay": 885,
        "gapMin": 45,
        "mctMin": 20,
        "version": 1,
    }
    item.update(overrides)
    trips.put_item(item)


def test_6c1_multileg_disrupted_later_transfer_persists_state_renders_disrupted_and_no_spam(wired_app, monkeypatch):
    _, ev, trips, _, _, sns_mock, _ = wired_app
    _seed_3leg_trip(trips, "ml-h1", state="SAFE", alertedState="SAFE")
    clock_state = {"t": 30.0}

    class _P:
        def clock(self, trip, now_epoch):
            return clock_state["t"], {}

        def fetch(self, train_no, d, stn, now_min, trip, leg="leg1"):
            if train_no == "12302":
                return {"t_min": clock_state["t"], "delay_min": None, "status": "CANCELLED", "source": "railradar-live", "kind": "observed"}
            return {"t_min": clock_state["t"], "delay_min": 0.0, "run_left_min": 60.0, "status": "RUNNING", "source": "railradar-live", "kind": "observed"}

    monkeypatch.setattr(ev, "get_provider", lambda t: _P())
    r1 = ev.handler({"tripId": "ml-h1"}, None)
    assert r1["alert"] is True
    assert r1["overallState"] == "DISRUPTED"
    stored = trips.get_item(Key={"tripId": "ml-h1"})["Item"]
    assert stored["alertedState"] == "DISRUPTED"
    assert stored["transfers"][1]["alertedState"] == "DISRUPTED"
    assert stored["lastAlertDisruptionReason"] is not None
    assert sns_mock.publish.call_count == 1
    subj = sns_mock.publish.call_args.kwargs["Subject"]
    body = sns_mock.publish.call_args.kwargs["Message"]
    assert "DISRUPTED" in subj
    assert "All clear" not in subj
    assert "All clear" not in body

    # Repeated ticks must NOT resend duplicate alerts!
    for next_t in (35.0, 40.0, 45.0):
        clock_state["t"] = next_t
        rn = ev.handler({"tripId": "ml-h1"}, None)
        assert rn["alert"] is False
    assert sns_mock.publish.call_count == 1


def test_6c1_multileg_independent_r4_r7_and_r6_requires_all_transfers_fresh(wired_app, monkeypatch):
    _, ev, trips, _, _, sns_mock, _ = wired_app
    _seed_3leg_trip(trips, "ml-h2", state="SAFE", alertedState="SAFE")
    cfg = {"t": 30.0, "l3_status": "RUNNING", "l3_t": 30.0, "l2_arr_t": 30.0, "l2_arr_delay": 0.0}

    class _P:
        def clock(self, trip, now_epoch):
            return cfg["t"], {}

        def fetch(self, train_no, d, stn, now_min, trip, leg="leg1"):
            if stn == "PRYJ" and leg == "departure":
                return {
                    "t_min": cfg["l3_t"],
                    "delay_min": None if cfg["l3_status"] == "UNKNOWN" else 0.0,
                    "run_left_min": 60.0,
                    "status": cfg["l3_status"],
                    "source": "railradar-live",
                    "kind": "observed",
                }
            if stn == "PRYJ" and leg == "arrival":
                return {"t_min": cfg["l2_arr_t"], "delay_min": cfg["l2_arr_delay"], "run_left_min": 60.0, "status": "RUNNING", "source": "railradar-live", "kind": "observed"}
            return {"t_min": cfg["t"], "delay_min": 0.0, "run_left_min": 60.0, "status": "RUNNING", "source": "railradar-live", "kind": "observed"}

    monkeypatch.setattr(ev, "get_provider", lambda t: _P())

    # Transfer 0 is SAFE & fresh, transfer 1 leg 3 becomes UNKNOWN -> R7 MUST fire!
    cfg["l3_status"] = "UNKNOWN"
    trips.items["ml-h2"]["transfers"][1]["alertedState"] = "SAFE"
    r_unk = ev.handler({"tripId": "ml-h2"}, None)
    assert r_unk["alert"] is True
    assert "unknown" in r_unk["why"].lower()

    # Now transfer 1 escalates to WATCH/AT_RISK and goes stale (>= 45m) while transfer 0 stays fresh -> R4 fires, R6 does NOT!
    cfg.update({"t": 40.0, "l3_status": "RUNNING", "l3_t": 40.0, "l2_arr_t": 40.0, "l2_arr_delay": 35.0})
    r_watch = ev.handler({"tripId": "ml-h2"}, None)
    assert r_watch["alert"] is True
    assert trips.get_item(Key={"tripId": "ml-h2"})["Item"]["alertedState"] in ("WATCH", "AT_RISK", "CRITICAL")

    # Jump to t=110 (70m stale on transfer 1, transfer 0 fresh at t=110) -> R4 fires (NOT R6!)
    cfg["t"] = 110.0
    r_stale = ev.handler({"tripId": "ml-h2"}, None)
    assert r_stale["alert"] is True
    assert "feed silent" in r_stale["why"]

    # Now transfer 1 recovers gradually and holds steady fresh on-time -> R6 all-clear fires once all transfers are SAFE & fresh!
    fired_clear = None
    for rec_t, rec_delay in ((125.0, 20.0), (140.0, 10.0), (155.0, 0.0), (170.0, 0.0), (185.0, 0.0), (200.0, 0.0)):
        cfg.update({"t": rec_t, "l3_t": rec_t, "l2_arr_t": rec_t, "l2_arr_delay": rec_delay})
        res = ev.handler({"tripId": "ml-h2"}, None)
        if res["alert"] and res["why"] == "all clear":
            fired_clear = res
            break
    assert fired_clear is not None
    assert trips.get_item(Key={"tripId": "ml-h2"})["Item"]["alertedState"] == "SAFE"


def test_6c1_multileg_transfer0_nodata_still_evaluates_and_alerts_later_transfer(wired_app, monkeypatch):
    _, ev, trips, _, _, sns_mock, _ = wired_app
    _seed_3leg_trip(trips, "ml-h3")

    class _NoT0:
        def clock(self, trip, now_epoch):
            return 30.0, {}

        def fetch(self, train_no, d, stn, now_min, trip, leg="leg1"):
            if stn == "CNB":
                return None  # transfer 0 has ZERO data!
            if train_no == "12302":
                return {"t_min": 30.0, "delay_min": None, "status": "CANCELLED", "source": "railradar-live", "kind": "observed"}
            return {"t_min": 30.0, "delay_min": 0.0, "run_left_min": 60.0, "status": "RUNNING", "source": "railradar-live", "kind": "observed"}

    monkeypatch.setattr(ev, "get_provider", lambda t: _NoT0())
    out = ev.handler({"tripId": "ml-h3"}, None)
    assert out.get("noData") is not True
    assert out["overallState"] == "DISRUPTED"
    assert out["alert"] is True
    assert sns_mock.publish.call_count == 1
    assert "DISRUPTED" in sns_mock.publish.call_args.kwargs["Subject"]

    # When ALL transfers have no data -> still returns noData=True
    _seed_3leg_trip(trips, "ml-h3-empty")
    class _AllEmpty:
        def clock(self, trip, now_epoch):
            return 30.0, {}

        def fetch(self, *args, **kwargs):
            return None

    monkeypatch.setattr(ev, "get_provider", lambda t: _AllEmpty())
    out_empty = ev.handler({"tripId": "ml-h3-empty"}, None)
    assert out_empty["noData"] is True
    assert out_empty["state"] == "UNKNOWN"


def test_6c1_suppressed_platform_change_stays_eligible_after_cooldown_and_horizon(wired_app, monkeypatch):
    _, ev, trips, _, _, sns_mock, _ = wired_app
    trips.put_item(
        {
            "tripId": "pf-m4",
            "userId": "u-6c1",
            "email": "alice@example.com",
            "status": "ACTIVE",
            "state": "SAFE",
            "alertedState": "SAFE",
            "fog": "clear",
            "provider": "railradar",
            "leg1": {"train": "12424", "date": "2026-12-18", "schedArr": "14:00"},
            "leg2": {"train": "12418", "date": "2026-12-18", "schedDep": "14:45"},
            "transferStn": "CNB",
            "destStn": "PRYJ",
            "arrMinOfDay": 840,
            "depMinOfDay": 885,
            "gapMin": 45,
            "mctMin": 20,
            "version": 1,
        }
    )
    st = {"t": 10.0, "pf": "4", "run_left": 300.0}  # > 240m (outside R8 horizon)

    class _P:
        def clock(self, trip, now_epoch):
            return st["t"], {}

        def fetch(self, train_no, d, stn, now_min, trip, leg="leg1"):
            return {"t_min": st["t"], "delay_min": 0.0, "run_left_min": st["run_left"], "status": "RUNNING", "source": "railradar-live", "kind": "observed", "platform": st["pf"] if leg == "leg1" else "2"}

    monkeypatch.setattr(ev, "get_provider", lambda t: _P())

    # 1. Baseline 4 outside horizon
    assert ev.handler({"tripId": "pf-m4"}, None)["alert"] is False
    # 2. Change 4 -> 7 while run_left=280 (>240m) -> deferred, baseline MUST stay 4!
    st.update({"t": 20.0, "pf": "7", "run_left": 280.0})
    assert ev.handler({"tripId": "pf-m4"}, None)["alert"] is False
    assert trips.get_item(Key={"tripId": "pf-m4"})["Item"]["lastKnownPlatforms"]["leg1"] == "4"
    # 3. Enter horizon (run_left=200 <= 240m) -> deferred 4 -> 7 NOW alerts!
    st.update({"t": 30.0, "pf": "7", "run_left": 200.0})
    r_in = ev.handler({"tripId": "pf-m4"}, None)
    assert r_in["alert"] is True
    assert "4->7" in r_in["why"]
    # 4. Flip-flop 7 -> 4 within 15m cooldown -> suppressed, baseline stays 7!
    st.update({"t": 35.0, "pf": "4", "run_left": 195.0})
    assert ev.handler({"tripId": "pf-m4"}, None)["alert"] is False
    assert trips.get_item(Key={"tripId": "pf-m4"})["Item"]["lastKnownPlatforms"]["leg1"] == "7"
    # 5. Stays on 4 AFTER 15m cooldown (t=50 >= 30+15) -> NOW alerts 7 -> 4!
    st.update({"t": 50.0, "pf": "4", "run_left": 180.0})
    r_rev = ev.handler({"tripId": "pf-m4"}, None)
    assert r_rev["alert"] is True
    assert "7->4" in r_rev["why"]


def test_6c1_multileg_tracks_both_arrival_and_departure_platform_changes(wired_app, monkeypatch):
    _, ev, trips, _, _, sns_mock, _ = wired_app
    _seed_3leg_trip(trips, "pf-m5", state="SAFE", alertedState="SAFE")
    st = {"t": 10.0, "l2_dep_cnb": "2", "l2_arr_pryj": "5", "l3_dep_pryj": "8"}

    class _P:
        def clock(self, trip, now_epoch):
            return st["t"], {}

        def fetch(self, train_no, d, stn, now_min, trip, leg="leg1"):
            pf = "1"
            if train_no == "12418" and stn == "CNB":
                pf = st["l2_dep_cnb"]
            elif train_no == "12418" and stn == "PRYJ":
                pf = st["l2_arr_pryj"]
            elif train_no == "12302" and stn == "PRYJ":
                pf = st["l3_dep_pryj"]
            return {"t_min": st["t"], "delay_min": 0.0, "run_left_min": 60.0, "status": "RUNNING", "source": "railradar-live", "kind": "observed", "platform": pf}

    monkeypatch.setattr(ev, "get_provider", lambda t: _P())
    assert ev.handler({"tripId": "pf-m5"}, None)["alert"] is False

    # Change leg 2's ARRIVAL platform at PRYJ (5 -> 6) and leg 3's DEPARTURE platform at PRYJ (8 -> 9)
    st.update({"t": 15.0, "l2_arr_pryj": "6", "l3_dep_pryj": "9"})
    r = ev.handler({"tripId": "pf-m5"}, None)
    assert r["alert"] is True
    roles = {(pc["leg"], pc["role"], pc["from"], pc["to"]) for pc in r["platformChanges"]}
    assert ("leg2_arr_t1", "arrival", "5", "6") in roles
    assert ("leg3", "departure", "8", "9") in roles
    assert sns_mock.publish.call_count == 1  # bundled in one SNS email


def test_6c1_cached_railradar_recommendations_do_not_consume_rate_limit(wired_app, monkeypatch):
    from decimal import Decimal
    import common.railradar as rr

    api, _, trips, _, _, _, _ = wired_app
    rr._RESP_CACHE.clear()
    monkeypatch.setenv("RAILRADAR_API_KEY", "test-key")
    _seed_3leg_trip(trips, "ml-m6", state="SAFE", mu=Decimal("5.0"), sigma=Decimal("4.0"))
    trips.items["ml-m6"]["transfers"][1].update({"state": "SAFE", "mu": Decimal("5.0"), "sigma": Decimal("4.0")})

    payload = {
        "success": True,
        "data": {"trains": [{"train": {"number": "12310", "name": "Tejas"}, "from": {"departure": "16:00"}, "to": {"code": "PRYJ"}}]},
    }
    rl_calls = {"count": 0}
    orig_rl = api._check_railradar_rate_limit

    def _counting_rl(uid, now_s=None):
        rl_calls["count"] += 1
        return orig_rl(uid, now_s=now_s)

    monkeypatch.setattr(api, "_check_railradar_rate_limit", _counting_rl)
    with patch("urllib.request.urlopen", return_value=_mock_http_resp(payload)):
        # Poll 1: cache misses for transfer 0 & 1 -> consumes 2 rate-limit tokens
        assert api.handler(_http_event("GET", "/trips/ml-m6", path_params={"id": "ml-m6"}, user_id="u-6c1"), None)["statusCode"] == 200
        first_calls = rl_calls["count"]
        assert first_calls == 2
        # Poll 2 & 3: warm cache -> consumes 0 additional rate-limit tokens!
        assert api.handler(_http_event("GET", "/trips/ml-m6", path_params={"id": "ml-m6"}, user_id="u-6c1"), None)["statusCode"] == 200
        assert api.handler(_http_event("GET", "/trips/ml-m6", path_params={"id": "ml-m6"}, user_id="u-6c1"), None)["statusCode"] == 200
        assert rl_calls["count"] == first_calls


def test_6c1_invalid_extra_legs_rejected_before_any_railradar_call(wired_app, monkeypatch):
    import common.railradar as rr

    api, *_ = wired_app
    sched_mock = MagicMock(return_value={"number": "12424", "halts": []})
    monkeypatch.setattr(rr, "fetch_train_schedule", sched_mock)

    # Invalid 3rd leg train number
    bad_train = api.handler(
        _http_event(
            "POST",
            "/trips",
            {
                "provider": "railradar",
                "legs": [
                    {"train": "12424", "date": "2026-12-18", "schedArr": "14:00"},
                    {"train": "12418", "schedDep": "14:45"},
                    {"train": "../bad", "schedDep": "18:45", "destStn": "PNBE"},
                ],
                "transfers": [
                    {"station": "CNB", "destStn": "PRYJ"},
                    {"station": "PRYJ", "destStn": "PNBE", "schedArr": "18:00", "schedDep": "18:45"},
                ],
            },
            user_id="u-m7",
        ),
        None,
    )
    assert bad_train["statusCode"] == 400
    sched_mock.assert_not_called()

    # Invalid transfer gap (> 720m) on transfer 1
    bad_gap = api.handler(
        _http_event(
            "POST",
            "/trips",
            {
                "provider": "railradar",
                "legs": [
                    {"train": "12424", "date": "2026-12-18", "schedArr": "14:00"},
                    {"train": "12418", "schedDep": "14:45"},
                    {"train": "12302", "schedDep": "09:00", "destStn": "PNBE"},
                ],
                "transfers": [
                    {"station": "CNB", "destStn": "PRYJ"},
                    {"station": "PRYJ", "destStn": "PNBE", "schedArr": "18:00", "schedDep": "09:00"},
                ],
            },
            user_id="u-m7",
        ),
        None,
    )
    assert bad_gap["statusCode"] == 400
    sched_mock.assert_not_called()


def test_6c1_multileg_later_transfer_uses_own_eta_for_r8_horizon(wired_app, monkeypatch):
    _, ev, trips, _, _, sns_mock, _ = wired_app
    _seed_3leg_trip(trips, "ml-eta", state="SAFE", alertedState="SAFE")
    st = {"t": 10.0, "t0_run_left": 60.0, "t1_run_left": 300.0, "l3_pf": "8"}

    class _P:
        def clock(self, trip, now_epoch):
            return st["t"], {}

        def fetch(self, train_no, d, stn, now_min, trip, leg="leg1"):
            rl = st["t0_run_left"] if stn == "CNB" else st["t1_run_left"]
            pf = st["l3_pf"] if train_no == "12302" else "2"
            return {"t_min": st["t"], "delay_min": 0.0, "run_left_min": rl, "status": "RUNNING", "source": "railradar-live", "kind": "observed", "platform": pf}

    monkeypatch.setattr(ev, "get_provider", lambda t: _P())
    assert ev.handler({"tripId": "ml-eta"}, None)["alert"] is False

    # Transfer 0 is only 55m away, but transfer 1 is 295m away (>240m) -> leg 3 platform change deferred!
    st.update({"t": 15.0, "t0_run_left": 55.0, "t1_run_left": 295.0, "l3_pf": "9"})
    assert ev.handler({"tripId": "ml-eta"}, None)["alert"] is False
    assert trips.get_item(Key={"tripId": "ml-eta"})["Item"]["lastKnownPlatforms"]["leg3"] == "8"

    # Once transfer 1 enters 240m horizon (200m), deferred 8 -> 9 fires!
    st.update({"t": 20.0, "t0_run_left": 50.0, "t1_run_left": 200.0, "l3_pf": "9"})
    r = ev.handler({"tripId": "ml-eta"}, None)
    assert r["alert"] is True
    assert "8->9" in r["why"]


def test_6c2_multileg_alert_snapshot_stores_effective_state_and_disruption(wired_app, monkeypatch):
    api, ev, trips, snaps, _, sns_mock, _ = wired_app
    _seed_3leg_trip(trips, "ml-snap", state="SAFE", alertedState="SAFE")

    class _P:
        def clock(self, trip, now_epoch):
            return 30.0, {}

        def fetch(self, train_no, d, stn, now_min, trip, leg="leg1"):
            if train_no == "12302":
                return {"t_min": 30.0, "delay_min": None, "status": "CANCELLED", "source": "railradar-live", "kind": "observed"}
            return {"t_min": 30.0, "delay_min": 0.0, "run_left_min": 60.0, "status": "RUNNING", "source": "railradar-live", "kind": "observed"}

    monkeypatch.setattr(ev, "get_provider", lambda t: _P())
    out = ev.handler({"tripId": "ml-snap"}, None)
    assert out["alert"] is True
    assert out["state"] == "SAFE"
    assert out["overallState"] == "DISRUPTED"

    # Stored alert snapshot in SnapshotsTable reflects effective_state & effective_disruption (NOT transfer 0 SAFE)
    stored_snaps = [v for v in snaps.items.values() if v.get("tripId") == "ml-snap"]
    assert len(stored_snaps) == 1
    assert stored_snaps[0]["alert"] is True
    assert stored_snaps[0]["state"] == "DISRUPTED"
    assert stored_snaps[0]["disruptionReason"] == "leg2_cancelled"

    # GET /trips/{id} alerts[] matches SNS email state
    g = json.loads(api.handler(_http_event("GET", "/trips/ml-snap", path_params={"id": "ml-snap"}, user_id="u-6c1"), None)["body"])
    assert len(g["alerts"]) == 1
    assert g["alerts"][0]["state"] == "DISRUPTED"
    assert g["alerts"][0]["disruptionReason"] == "leg2_cancelled"
    assert "DISRUPTED" in sns_mock.publish.call_args.kwargs["Subject"]
