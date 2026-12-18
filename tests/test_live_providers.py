"""Category C — Live external provider integration tests (opt-in only).

Run explicitly with:
  $env:FOGMODE_RUN_LIVE_TESTS="1"; pytest -m live -v

Never executed during standard offline `pytest` runs. Never uses mocks or fabricated data.
"""
from __future__ import annotations

import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

LIVE_ENABLED = os.environ.get("FOGMODE_RUN_LIVE_TESTS", "").strip() == "1"
IST = timezone(timedelta(hours=5, minutes=30))


@pytest.mark.live
@pytest.mark.skipif(not LIVE_ENABLED, reason="Set FOGMODE_RUN_LIVE_TESTS=1 to run live network tests")
def test_live_open_meteo_station_visibility():
    from common.weather import fetch_station_visibility

    res = fetch_station_visibility(26.45, 80.35, timeout_s=10.0)
    assert res is not None, "Open-Meteo returned None (check network connectivity)"
    assert res["source"] == "open-meteo"
    assert res["kind"] == "forecast"


@pytest.mark.live
@pytest.mark.skipif(not LIVE_ENABLED, reason="Set FOGMODE_RUN_LIVE_TESTS=1 to run live network tests")
def test_live_overpass_nearby_hotels():
    from common.hotels import _CACHE, find_nearby_hotels

    _CACHE.clear()
    res = find_nearby_hotels("NDLS", 28.6429, 77.2191, radius_m=1500, limit=3)
    print(f"OVERPASS_LIVE status={res['status']} endpoint={res.get('providerEndpoint')} tried={res.get('endpointsTried')} count={len(res['hotels'])} reason={res.get('failureReason')}")
    assert res["source"] == "openstreetmap-overpass"
    assert res["availabilityVerified"] is False
    assert res["status"] in ("OK", "NO_RESULTS")


@pytest.mark.live
@pytest.mark.skipif(not LIVE_ENABLED, reason="Set FOGMODE_RUN_LIVE_TESTS=1 to run live network tests")
@pytest.mark.skipif(not os.environ.get("RAILRADAR_API_KEY", "").strip(), reason="RAILRADAR_API_KEY not set")
def test_live_railradar_schedule_and_status():
    from common.railradar import _RESP_CACHE, fetch_live_train, fetch_train_schedule

    _RESP_CACHE.clear()
    sched = fetch_train_schedule("12424")
    assert sched is not None and len(sched.get("halts") or []) >= 2
    now_ep = time.time()
    today_ist = datetime.now(timezone.utc).astimezone(IST).strftime("%Y-%m-%d")
    live = fetch_live_train("12424", today_ist, "CNB", 0.0, now_ep, now_ep)
    assert live is None or live["provider"] == "railradar"
