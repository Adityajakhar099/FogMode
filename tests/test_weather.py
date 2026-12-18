"""Unit tests for Open-Meteo weather forecast time-windowing and safety (Phase 3A)."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from common.weather import IST, OPEN_METEO_URL, _resolve_route_codes, fetch_station_visibility, get_corridor_fog, get_route_weather


def _make_48h_hourly(start_iso: str, vis_fn):
    start = datetime.fromisoformat(start_iso)
    times, vis, hum, temp = [], [], [], []
    for h in range(48):
        dt = start + timedelta(hours=h)
        times.append(dt.strftime("%Y-%m-%dT%H:%M"))
        vis.append(vis_fn(dt))
        hum.append(70.0)
        temp.append(12.0)
    return {"hourly": {"time": times, "visibility": vis, "relative_humidity_2m": hum, "temperature_2m": temp}}


def _mock_urlopen(payload_bytes: bytes):
    resp = MagicMock()
    resp.read.return_value = payload_bytes
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    return resp


def test_open_meteo_url_requests_two_forecast_days():
    assert "forecast_days=2" in OPEN_METEO_URL
    assert "timezone=Asia%2FKolkata" in OPEN_METEO_URL


def test_weather_window_morning_afternoon_evening_and_midnight():
    # Dense morning fog (100m) 00:00-05:59 on Dec 17; clear (5000m) 06:00-23:59;
    # moderate fog (300m) 00:00-02:59 on Dec 18; light fog (700m) rest of Dec 18.
    def vis_fn(dt: datetime) -> float:
        if dt.day == 17 and dt.hour < 6:
            return 100.0
        if dt.day == 17:
            return 5000.0
        if dt.day == 18 and dt.hour < 3:
            return 300.0
        return 700.0

    raw = json.dumps(_make_48h_hourly("2026-12-17T00:00", vis_fn)).encode("utf-8")

    # Morning (02:15 IST, sub-hour): window 02:00..08:00 (7 hourly buckets) -> sees 100m (dense)
    with patch("urllib.request.urlopen", return_value=_mock_urlopen(raw)):
        m = fetch_station_visibility(26.45, 80.35, now_ist=datetime(2026, 12, 17, 2, 15, tzinfo=IST))
    assert m is not None
    assert m["fogCategory"] == "dense"
    assert m["minVisibilityM"] == 100.0
    assert m["windowHoursMatched"] == 7
    assert m["windowHoursRequested"] == 7
    assert m["isPartial"] is False

    # Afternoon (14:25 IST): window 14:00..20:00 -> MUST ignore 00:00-05:00 dense fog!
    with patch("urllib.request.urlopen", return_value=_mock_urlopen(raw)):
        a = fetch_station_visibility(26.45, 80.35, now_ist=datetime(2026, 12, 17, 14, 25, tzinfo=IST))
    assert a is not None
    assert a["fogCategory"] == "clear"
    assert a["minVisibilityM"] == 5000.0
    assert a["windowStartIst"].startswith("2026-12-17T14:00:00+05:30")
    assert a["isPartial"] is False

    # Evening (20:15 IST, sub-hour): window 20:00..02:00 Dec 18 -> crosses midnight, catches 300m (moderate)
    with patch("urllib.request.urlopen", return_value=_mock_urlopen(raw)):
        e = fetch_station_visibility(26.45, 80.35, now_ist=datetime(2026, 12, 17, 20, 15, tzinfo=IST))
    assert e is not None
    assert e["fogCategory"] == "moderate"
    assert e["minVisibilityM"] == 300.0
    assert e["windowHoursMatched"] == 7

    # Midnight (23:50 IST Dec 17, sub-hour -> 23:00..05:00 Dec 18)
    with patch("urllib.request.urlopen", return_value=_mock_urlopen(raw)):
        mn = fetch_station_visibility(26.45, 80.35, now_ist=datetime(2026, 12, 17, 23, 50, tzinfo=IST))
    assert mn is not None and mn["minVisibilityM"] == 300.0 and mn["windowHoursMatched"] == 7

    # UTC aware input converted cleanly to IST (2026-12-17 08:30 UTC == 14:00 IST -> clear)
    with patch("urllib.request.urlopen", return_value=_mock_urlopen(raw)):
        u = fetch_station_visibility(26.45, 80.35, now_ist=datetime(2026, 12, 17, 8, 30, tzinfo=timezone.utc))
    assert u is not None and u["fogCategory"] == "clear"


def test_weather_forecast_boundaries_and_missing_hours():
    # Only 2 hours remain at end of 48h window (22:00 and 23:00 Dec 18)
    raw = json.dumps(_make_48h_hourly("2026-12-17T00:00", lambda dt: 800.0)).encode("utf-8")
    with patch("urllib.request.urlopen", return_value=_mock_urlopen(raw)):
        partial = fetch_station_visibility(26.45, 80.35, now_ist=datetime(2026, 12, 18, 22, 0, tzinfo=IST))
    assert partial is not None
    assert partial["windowHoursRequested"] == 6
    assert partial["windowHoursMatched"] == 2
    assert partial["fogCategory"] == "light"

    # Past forecast horizon -> None
    with patch("urllib.request.urlopen", return_value=_mock_urlopen(raw)):
        assert fetch_station_visibility(26.45, 80.35, now_ist=datetime(2026, 12, 20, 0, 0, tzinfo=IST)) is None

    # Missing hourly.time must NOT silently slice [:6]
    no_time = json.dumps({"hourly": {"visibility": [100, 100, 100]}}).encode("utf-8")
    with patch("urllib.request.urlopen", return_value=_mock_urlopen(no_time)):
        assert fetch_station_visibility(26.45, 80.35, now_ist=datetime(2026, 12, 17, 14, 0, tzinfo=IST)) is None

    # Null visibility hours skipped; all-null returns None
    payload = _make_48h_hourly("2026-12-17T00:00", lambda dt: None if dt.hour % 2 == 0 else 600.0)
    with patch("urllib.request.urlopen", return_value=_mock_urlopen(json.dumps(payload).encode("utf-8"))):
        gap = fetch_station_visibility(26.45, 80.35, now_ist=datetime(2026, 12, 17, 10, 0, tzinfo=IST))
    assert gap is not None and gap["windowHoursMatched"] == 3 and gap["minVisibilityM"] == 600.0

    all_null = _make_48h_hourly("2026-12-17T00:00", lambda dt: None)
    with patch("urllib.request.urlopen", return_value=_mock_urlopen(json.dumps(all_null).encode("utf-8"))):
        assert fetch_station_visibility(26.45, 80.35, now_ist=datetime(2026, 12, 17, 10, 0, tzinfo=IST)) is None


@pytest.mark.parametrize(
    "raw_body",
    [
        b'{"hourly": {"time": ["2026-12-17T10:00"], "visibility": [NaN]}}',
        b'{"hourly": {"time": ["2026-12-17T10:00"], "visibility": [Infinity]}}',
        b'{"hourly": {"time": ["2026-12-17T10:00"], "visibility": [-Infinity]}}',
        b'{"hourly": {"time": ["2026-12-17T10:00"], "visibility": ["NaN"]}}',
        b'{"hourly": {"time": ["2026-12-17T10:00"], "visibility": [-50]}}',
        b'{"hourly": {"time": ["2026-12-17T10:00"], "visibility": [true]}}',
        b'not-json',
        b'[]',
        b'{"hourly": "bad"}',
    ],
)
def test_weather_rejects_malformed_and_non_finite_json(raw_body):
    with patch("urllib.request.urlopen", return_value=_mock_urlopen(raw_body)):
        assert fetch_station_visibility(26.45, 80.35, now_ist=datetime(2026, 12, 17, 10, 0, tzinfo=IST)) is None


def test_get_corridor_fog_fallback_provenance():
    off = get_corridor_fog("CNB", fallback_fog="moderate", enable_live=False)
    assert off["source"] == "manual-preset" and off["fallbackReason"] == "live_disabled"

    unk = get_corridor_fog("ZZZZ", fallback_fog="light", enable_live=True)
    assert unk["source"] == "manual-preset" and unk["fallbackReason"] == "unknown_station"

    with patch("urllib.request.urlopen", side_effect=OSError("down")):
        down = get_corridor_fog("CNB", fallback_fog="dense", enable_live=True)
    assert down["source"] == "manual-preset" and down["fallbackReason"] == "forecast_unavailable"
    assert down["isPartial"] is True and down["stationsMatched"] == 0


def test_weather_duplicate_timestamps_and_partial_station_window():
    # 6 duplicate 14:00 entries -> only 1 distinct hour matched, marked partial!
    dup = json.dumps({
        "hourly": {
            "time": ["2026-12-17T14:00"] * 6,
            "visibility": [4000, 4000, 180, 4000, 4000, 4000],
        }
    }).encode("utf-8")
    with patch("urllib.request.urlopen", return_value=_mock_urlopen(dup)):
        res = fetch_station_visibility(26.45, 80.35, now_ist=datetime(2026, 12, 17, 14, 0, tzinfo=IST))
    assert res is not None
    assert res["windowHoursRequested"] == 6
    assert res["windowHoursMatched"] == 1
    assert res["isPartial"] is True
    assert res["minVisibilityM"] == 180.0  # conservative min kept for duplicate hour


def test_weather_future_only_visibility_does_not_populate_current():
    # 14:00..18:00 missing (null), only 19:00 present
    payload = json.dumps({
        "hourly": {
            "time": [f"2026-12-17T{h:02d}:00" for h in range(14, 20)],
            "visibility": [None, None, None, None, None, 5000.0],
            "relative_humidity_2m": [80.0] * 6,
            "temperature_2m": [15.0] * 6,
        }
    }).encode("utf-8")
    with patch("urllib.request.urlopen", return_value=_mock_urlopen(payload)):
        res = fetch_station_visibility(26.45, 80.35, now_ist=datetime(2026, 12, 17, 14, 0, tzinfo=IST))
    assert res is not None
    assert res["currentVisibilityM"] is None
    assert res["currentObservationAvailable"] is False
    assert res["humidityPct"] is None
    assert res["tempC"] is None
    assert res["minVisibilityM"] == 5000.0
    assert res["isPartial"] is True


def test_weather_sub_hour_window_includes_end_boundary_hour():
    # Fog hits at 20:00 IST. At exact 14:00 (14:00..19:00), 20:00 is excluded (6 buckets).
    # At 14:55 (full 6h ahead -> 20:55), 20:00 MUST be included (7 buckets).
    payload = json.dumps(_make_48h_hourly("2026-12-17T00:00", lambda dt: 120.0 if (dt.day == 17 and dt.hour == 20) else 5000.0)).encode("utf-8")
    with patch("urllib.request.urlopen", return_value=_mock_urlopen(payload)):
        exact = fetch_station_visibility(26.45, 80.35, now_ist=datetime(2026, 12, 17, 14, 0, tzinfo=IST))
    assert exact["windowHoursRequested"] == 6 and exact["fogCategory"] == "clear"

    with patch("urllib.request.urlopen", return_value=_mock_urlopen(payload)):
        sub = fetch_station_visibility(26.45, 80.35, now_ist=datetime(2026, 12, 17, 14, 55, tzinfo=IST))
    assert sub["windowHoursRequested"] == 7 and sub["fogCategory"] == "dense"


def test_corridor_fog_reports_partial_station_coverage():
    calls = {"n": 0}
    full_clear = json.dumps(_make_48h_hourly("2026-12-17T00:00", lambda dt: 5000.0)).encode("utf-8")

    def _side(*a, **k):
        calls["n"] += 1
        # With max_retries=1 (2 attempts/station), fail the first 2 stations (calls 1..4) and succeed on station 3.
        if calls["n"] <= 4:
            raise OSError("timeout")
        return _mock_urlopen(full_clear)

    with patch("common.http_retry.time.sleep"), patch("urllib.request.urlopen", side_effect=_side):
        cg = get_corridor_fog("CNB", now_ist=datetime(2026, 12, 17, 14, 0, tzinfo=IST))
    assert cg["stationsRequested"] == 3
    assert cg["stationsMatched"] == 1
    assert cg["isPartial"] is True
    assert cg["coverageWarning"] is not None and "1/3" in cg["coverageWarning"]


def test_route_weather_origin_at_transfer_and_unknown_leg2_origin():
    prefetched = {
        "fogCategory": "dense",
        "minVisibilityM": 100.0,
        "segments": [
            {"station": "TDL", "minVisibilityM": 100.0, "isPartial": False},
            {"station": "ETW", "minVisibilityM": 150.0, "isPartial": False},
            {"station": "CNB", "minVisibilityM": 2000.0, "isPartial": False},
        ],
        "stationsRequested": 3,
        "stationsMatched": 3,
        "isPartial": False,
        "source": "open-meteo",
        "kind": "forecast",
    }
    with patch("urllib.request.urlopen", side_effect=AssertionError("should reuse prefetched CNB")):
        # Leg 2 originates at CNB -> only CNB evaluated, route-specific, clear (not TDL's 100 m)
        w_orig = get_route_weather("CNB", leg="leg2", origin_stn="CNB", prefetched_weather=prefetched)
        assert w_orig["routeBasis"] == "origin_at_transfer"
        assert w_orig["routeSpecific"] is True
        assert w_orig["minVisibilityM"] == 2000.0
        assert w_orig["fogCategory"] == "clear"
        assert w_orig["isPartial"] is False
        assert w_orig["coverageWarning"] is None

        # Leg 2 with unknown origin -> only CNB evaluated (does NOT copy TDL/ETW), marked non-route-specific & partial
        w_unk = get_route_weather("CNB", leg="leg2", prefetched_weather=prefetched)
        assert w_unk["routeBasis"] == "transfer_station_only_unknown_origin"
        assert w_unk["routeSpecific"] is False
        assert w_unk["minVisibilityM"] == 2000.0
        assert w_unk["isPartial"] is True
        assert "inbound route unavailable" in (w_unk["coverageWarning"] or "")


def test_route_weather_explicit_route_unmapped_station_and_reverse_corridor():
    # Reverse corridor slice ending at index 0 (NDLS) must not return empty
    codes, basis, specific = _resolve_route_codes("NDLS", leg="leg2", origin_stn="CNB")
    assert codes == ["ALJN", "GZB", "NDLS"]
    assert basis == "demo_corridor_approximation"
    assert specific is False

    # Explicit route with unmapped station ZZZ
    prefetched = {
        "segments": [
            {"station": "ETW", "minVisibilityM": 800.0, "isPartial": False},
            {"station": "CNB", "minVisibilityM": 1500.0, "isPartial": False},
        ],
        "source": "open-meteo",
        "kind": "forecast",
    }
    w_exp = get_route_weather("CNB", leg="leg2", route_stations=["ZZZ", "ETW", "CNB"], prefetched_weather=prefetched)
    assert w_exp["routeBasis"] == "explicit_route"
    assert w_exp["routeSpecific"] is True
    assert w_exp["stationsUnknown"] == ["ZZZ"]
    assert w_exp["stationsRequested"] == 3
    assert w_exp["stationsMatched"] == 2
    assert w_exp["isPartial"] is True
    assert w_exp["minVisibilityM"] == 800.0

    # Live disabled preserves configured fallback_fog (never forces dense)
    w_off = get_route_weather("CNB", fallback_fog="light", enable_live=False, leg="leg2")
    assert w_off["fogCategory"] == "light"
    assert w_off["source"] == "manual-preset"

