"""Comprehensive tests for the hard 6-notification cap, concurrency safety, retry dedup, and redesigned advisory email."""
from __future__ import annotations

import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List

import pytest
from botocore.exceptions import ClientError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from common.messages import render_alert, sanitize_sns_subject
from tests.test_integration import _http_event, wired_app  # noqa: F401


def _seed_live_trip(trips, trip_id: str, *, stn: str = "DEC", alert_count: int = 0) -> None:
    trips.items[trip_id] = {
        "tripId": trip_id,
        "userId": "test-user-1",
        "status": "ACTIVE",
        "provider": "http",
        "email": f"{trip_id}@example.com",
        "subscriptionStatus": "active",
        "leg1": {"train": "12424", "boardingStn": "NDLS", "date": "2026-12-19", "schedArr": "14:00"},
        "leg2": {"train": "12418", "date": "2026-12-19", "schedDep": "14:45"},
        "transferStn": stn,
        "destStn": "PRYJ",
        "arrMinOfDay": Decimal("840"),
        "gapMin": Decimal("45"),
        "mctMin": Decimal("20"),
        "fog": "dense",
        "effectiveFog": "dense",
        "useLiveWeather": False,
        "alertedState": "UNKNOWN",
        "alertCount": alert_count,
        "maxAlertsPerTrip": 6,
        "version": 0,
        "originEpoch": 1797650000,
    }


def _scripted_provider(steps: List[Dict[str, Any]]):
    """Return a provider whose `clock`/`fetch` yields scripted alert-triggering observations."""
    idx = {"n": 0}
    lock = threading.Lock()

    class _P:
        def clock(self, trip, now_epoch):
            with lock:
                i = min(idx["n"], len(steps) - 1)
                idx["n"] += 1
            return float(steps[i]["now"]), {"_stepIdx": i}

        def fetch(self, train_no, d, stn, now_min, trip, leg="leg1"):
            # Match step by now_min so concurrent threads get their own step cleanly
            st = next((s for s in steps if abs(float(s["now"]) - float(now_min)) < 0.01), steps[-1])
            return st["rep1"] if leg == "leg1" else st["rep2"]

    return _P()


def _ten_alert_steps() -> List[Dict[str, Any]]:
    """Build 8+ distinct ticks that would all fire alerts if uncapped (including CRITICAL, DISRUPTED, PF change, R4)."""
    return [
        # 1. Escalate to WATCH (buffer=25m, delay=22m -> WATCH)
        {"now": 10.0, "rep1": {"t_min": 10.0, "delay_min": 22.0, "run_left_min": 90.0, "status": "RUNNING", "platform": "1"},
         "rep2": {"t_min": 10.0, "delay_min": 0.0, "run_left_min": 120.0, "status": "RUNNING", "platform": "2"}},
        # 2. Platform change (PF 1->3) while WATCH -> #2
        {"now": 20.0, "rep1": {"t_min": 20.0, "delay_min": 22.0, "run_left_min": 80.0, "status": "RUNNING", "platform": "3"},
         "rep2": {"t_min": 20.0, "delay_min": 0.0, "run_left_min": 110.0, "status": "RUNNING", "platform": "2"}},
        # 3. Escalate to CRITICAL -> #3
        {"now": 30.0, "rep1": {"t_min": 30.0, "delay_min": 48.0, "run_left_min": 70.0, "status": "RUNNING", "platform": "3"},
         "rep2": {"t_min": 30.0, "delay_min": 0.0, "run_left_min": 100.0, "status": "RUNNING", "platform": "2"}},
        # 4. Platform change (PF 3->4) while CRITICAL -> #4
        {"now": 40.0, "rep1": {"t_min": 40.0, "delay_min": 48.0, "run_left_min": 60.0, "status": "RUNNING", "platform": "4"},
         "rep2": {"t_min": 40.0, "delay_min": 0.0, "run_left_min": 90.0, "status": "RUNNING", "platform": "2"}},
        # 5. Escalate to DISRUPTED (leg1 cancelled)
        {"now": 50.0, "rep1": {"t_min": 50.0, "delay_min": None, "run_left_min": 50.0, "status": "CANCELLED"},
         "rep2": {"t_min": 50.0, "delay_min": 0.0, "run_left_min": 80.0, "status": "RUNNING"}},
        # 6. Disruption reason changes (both cancelled) -> 6th notification
        {"now": 60.0, "rep1": {"t_min": 60.0, "delay_min": None, "run_left_min": 40.0, "status": "CANCELLED"},
         "rep2": {"t_min": 60.0, "delay_min": None, "run_left_min": 70.0, "status": "CANCELLED"}},
        # 7. Would be 7th (disruption cleared -> CRITICAL, previously bypassed cap!) -> MUST BE SUPPRESSED
        {"now": 70.0, "rep1": {"t_min": 70.0, "delay_min": 55.0, "run_left_min": 30.0, "status": "RUNNING", "platform": "6"},
         "rep2": {"t_min": 70.0, "delay_min": 0.0, "run_left_min": 60.0, "status": "RUNNING"}},
        # 8. Would be 8th (all clear / platform change, previously bypassed cap!) -> MUST BE SUPPRESSED
        {"now": 80.0, "rep1": {"t_min": 80.0, "delay_min": 0.0, "run_left_min": 20.0, "status": "RUNNING", "platform": "7"},
         "rep2": {"t_min": 80.0, "delay_min": 0.0, "run_left_min": 50.0, "status": "RUNNING"}},
    ]


def test_hard_cap_of_six_suppresses_seventh_and_eighth_with_sequential_numbering(wired_app, monkeypatch, capsys):  # noqa: F811
    _, ev, trips, _, _, sns_mock, _ = wired_app
    _seed_live_trip(trips, "trip-cap-1", stn="DEC")
    prov = _scripted_provider(_ten_alert_steps())
    monkeypatch.setattr(ev, "get_provider", lambda _t: prov)

    published_bodies: List[str] = []
    published_subjects: List[str] = []

    def _capture_publish(**kwargs):
        published_subjects.append(kwargs["Subject"])
        published_bodies.append(kwargs["Message"])
        return {"MessageId": f"msg-{len(published_bodies)}"}

    sns_mock.publish.side_effect = _capture_publish

    results = [ev.handler({"tripId": "trip-cap-1", "trigger": "scheduled"}, None) for _ in range(8)]

    # Exactly 6 notifications delivered
    assert sns_mock.publish.call_count == 6
    assert [r["alertDelivered"] for r in results[:6]] == [True] * 6
    assert [r["alertCount"] for r in results[:6]] == [1, 2, 3, 4, 5, 6]

    # 7th and 8th are strictly suppressed (even for CRITICAL / DISRUPTED / platform change / all clear)
    assert results[6]["alert"] is False
    assert results[6]["alertDelivered"] is False
    assert results[6]["alertSuppressedReason"] == "max_alerts_reached"
    assert results[6]["alertCount"] == 6

    assert results[7]["alert"] is False
    assert results[7]["alertDelivered"] is False
    assert results[7]["alertSuppressedReason"] == "max_alerts_reached"
    assert results[7]["alertCount"] == 6

    # Persisted DB counter stays at 6 (never 7 or 8)
    assert int(trips.items["trip-cap-1"]["alertCount"]) == 6

    # Sequential numbering 1 of 6 .. 6 of 6 and strictly ASCII < 100 subjects
    for idx, (subj, body) in enumerate(zip(published_subjects, published_bodies), start=1):
        assert f"Notification {idx} of 6 | Interchange: DEC" in body
        assert "Notification 7 of 6" not in body
        assert "Notification 8 of 6" not in body
        assert len(subj) <= 99 and all(32 <= ord(c) <= 126 for c in subj)

    # Diagnostic log emitted for suppression
    out = capsys.readouterr().out
    assert "max_alerts_reached" in out
    assert "AlertSuppressedLimit" in out


def test_failed_sns_publish_releases_slot_and_preserves_sequential_numbering(wired_app, monkeypatch):  # noqa: F811
    _, ev, trips, _, _, sns_mock, _ = wired_app
    _seed_live_trip(trips, "trip-fail-slot", stn="CNB")

    steps = [
        # Tick 1: WATCH -> succeeds (#1 of 6)
        {"now": 10.0, "rep1": {"t_min": 10.0, "delay_min": 22.0, "run_left_min": 90.0, "status": "RUNNING"},
         "rep2": {"t_min": 10.0, "delay_min": 0.0, "run_left_min": 120.0, "status": "RUNNING"}},
        # Tick 2: AT_RISK -> SNS publish FAILS -> slot must be released!
        {"now": 20.0, "rep1": {"t_min": 20.0, "delay_min": 32.0, "run_left_min": 80.0, "status": "RUNNING"},
         "rep2": {"t_min": 20.0, "delay_min": 0.0, "run_left_min": 110.0, "status": "RUNNING"}},
        # Tick 3: Still AT_RISK -> retries and succeeds as #2 of 6 (no gap!)
        {"now": 30.0, "rep1": {"t_min": 30.0, "delay_min": 33.0, "run_left_min": 70.0, "status": "RUNNING"},
         "rep2": {"t_min": 30.0, "delay_min": 0.0, "run_left_min": 100.0, "status": "RUNNING"}},
    ]
    prov = _scripted_provider(steps)
    monkeypatch.setattr(ev, "get_provider", lambda _t: prov)

    attempts = {"n": 0}
    delivered: List[str] = []

    def _flaky_publish(**kwargs):
        attempts["n"] += 1
        if attempts["n"] == 2:
            raise ClientError({"Error": {"Code": "InternalError", "Message": "SNS transient error"}}, "Publish")
        delivered.append(kwargs["Message"])
        return {"MessageId": f"ok-{len(delivered)}"}

    sns_mock.publish.side_effect = _flaky_publish

    r1 = ev.handler({"tripId": "trip-fail-slot", "trigger": "scheduled"}, None)
    assert r1["alertDelivered"] is True and r1["alertCount"] == 1

    r2 = ev.handler({"tripId": "trip-fail-slot", "trigger": "scheduled"}, None)
    assert r2["alertDelivered"] is False
    assert r2["alertCount"] == 1  # Slot released!
    assert int(trips.items["trip-fail-slot"]["alertCount"]) == 1
    assert trips.items["trip-fail-slot"]["alertedState"] == "WATCH"  # Reverted so next tick retries AT_RISK

    r3 = ev.handler({"tripId": "trip-fail-slot", "trigger": "scheduled"}, None)
    assert r3["alertDelivered"] is True and r3["alertCount"] == 2
    assert "Notification 1 of 6" in delivered[0]
    assert "Notification 2 of 6" in delivered[1]


def test_overlapping_concurrent_evaluators_cannot_exceed_six(wired_app, monkeypatch):  # noqa: F811
    _, ev, trips, _, _, sns_mock, _ = wired_app
    # Start at 5 alerts already delivered (1 slot left)
    _seed_live_trip(trips, "trip-race", stn="DEC", alert_count=5)
    trips.items["trip-race"]["alertedState"] = "WATCH"
    trips.items["trip-race"]["version"] = 5

    barrier = threading.Barrier(4)

    class _RaceProvider:
        def clock(self, trip, now_epoch):
            return 30.0, {}

        def fetch(self, train_no, d, stn, now_min, trip, leg="leg1"):
            if leg == "leg1":
                barrier.wait(timeout=5.0)
                return {"t_min": 30.0, "delay_min": 50.0, "run_left_min": 60.0, "status": "RUNNING"}
            return {"t_min": 30.0, "delay_min": 0.0, "run_left_min": 90.0, "status": "RUNNING"}

    monkeypatch.setattr(ev, "get_provider", lambda _t: _RaceProvider())

    pub_lock = threading.Lock()
    published: List[str] = []

    def _capture(**kwargs):
        with pub_lock:
            published.append(kwargs["Message"])
        return {"MessageId": "m"}

    sns_mock.publish.side_effect = _capture

    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [pool.submit(ev.handler, {"tripId": "trip-race", "trigger": "scheduled"}, None) for _ in range(4)]
        outcomes = [f.result() for f in futs]

    # Exactly 1 of the 4 concurrent executions wins the 6th slot; the other 3 get conflict=True and never publish
    assert len(published) == 1
    assert "Notification 6 of 6" in published[0]
    assert sum(1 for o in outcomes if o.get("alertDelivered")) == 1
    assert sum(1 for o in outcomes if o.get("conflict")) == 3
    assert int(trips.items["trip-race"]["alertCount"]) == 6


def test_retry_with_same_delivery_id_does_not_duplicate_and_independent_trips_have_own_caps(wired_app, monkeypatch):  # noqa: F811
    _, ev, trips, _, _, sns_mock, _ = wired_app
    _seed_live_trip(trips, "trip-A", stn="DEC", alert_count=6)
    _seed_live_trip(trips, "trip-B", stn="CNB", alert_count=0)

    class _CritProvider:
        def clock(self, trip, now_epoch):
            return float(trip.get("version", 0) * 10 + 10), {}

        def fetch(self, train_no, d, stn, now_min, trip, leg="leg1"):
            if leg == "leg1":
                return {"t_min": now_min, "delay_min": 55.0, "run_left_min": 60.0, "status": "RUNNING"}
            return {"t_min": now_min, "delay_min": 0.0, "run_left_min": 90.0, "status": "RUNNING"}

    monkeypatch.setattr(ev, "get_provider", lambda _t: _CritProvider())
    sns_mock.publish.return_value = {"MessageId": "ok"}

    # Trip A already at 6/6 -> suppressed
    res_a = ev.handler({"tripId": "trip-A", "trigger": "scheduled", "id": "evt-a1"}, None)
    assert res_a["alertDelivered"] is False
    assert res_a["alertSuppressedReason"] == "max_alerts_reached"
    assert sns_mock.publish.call_count == 0

    # Trip B is independent -> delivers #1 of 6
    res_b1 = ev.handler({"tripId": "trip-B", "trigger": "scheduled", "id": "evt-b1"}, None)
    assert res_b1["alertDelivered"] is True
    assert res_b1["alertCount"] == 1
    assert sns_mock.publish.call_count == 1

    # Retried event with SAME delivery id="evt-b1" (even if state escalates further) -> suppressed!
    trips.items["trip-B"]["alertedState"] = "UNKNOWN"
    res_b_dup = ev.handler({"tripId": "trip-B", "trigger": "scheduled", "id": "evt-b1"}, None)
    assert res_b_dup["alertDelivered"] is False
    assert res_b_dup["alertSuppressedReason"] == "duplicate_delivery_event"
    assert sns_mock.publish.call_count == 1
    assert int(trips.items["trip-B"]["alertCount"]) == 1


def test_counter_persists_across_nodata_and_non_alert_ticks(wired_app, monkeypatch):  # noqa: F811
    _, ev, trips, _, _, sns_mock, _ = wired_app
    _seed_live_trip(trips, "trip-persist", stn="CNB", alert_count=4)
    trips.items["trip-persist"]["alertedState"] = "AT_RISK"

    class _NoDataProvider:
        def clock(self, trip, now_epoch):
            return 20.0, {}

        def fetch(self, train_no, d, stn, now_min, trip, leg="leg1"):
            return None

    monkeypatch.setattr(ev, "get_provider", lambda _t: _NoDataProvider())
    r = ev.handler({"tripId": "trip-persist", "trigger": "scheduled"}, None)
    assert r.get("noData") is True
    assert int(trips.items["trip-persist"]["alertCount"]) == 4


def test_redesigned_advisory_missing_live_data_and_historical_honesty():
    trip = {
        "leg1": {"train": "12424", "trainName": "Rajdhani Express", "boardingStn": "NDLS", "schedArr": "23:40", "date": "2026-12-19"},
        "leg2": {"train": "12418", "trainName": "Prayagraj Express", "schedDep": "00:25"},
        "transferStn": "CNB",
        "destStn": "PRYJ",
        "gapMin": 45,
        "mctMin": 20,
        "fog": "moderate",
        "effectiveFog": "moderate",
        "evaluatedAt": "2026-12-19T18:00:00+00:00",
        "historicalContext": {
            "leg1": {"available": True, "matchLevel": "route_stop", "count": 64, "medianMin": 35.0, "p90Min": 90.0}
        },
    }
    # Case 1: Missing live feeder & connecting data -> must NOT claim train is delayed or running on schedule
    subj, body = render_alert(
        trip,
        "UNKNOWN",
        None,
        "train operational status unknown - verify live",
        None,
        None,
        [],
        mu_conn=None,
        conditional_on_leg2_schedule=True,
        uncertainty_level="INSUFFICIENT_DATA",
        status_unknown=True,
        alert_number=1,
        max_alerts=6,
    )
    assert len(sanitize_sns_subject(subj)) <= 99
    assert "Notification 1 of 6 | Interchange: CNB" in body
    assert "NDLS -> CNB -> PRYJ" in body
    assert "Live delay estimate is currently unavailable" in body
    assert "Live status is unavailable" in body
    assert "conditional on scheduled departure" in body.lower()
    assert "Running near schedule" not in body
    assert "Historical Delay Reference (not live)" in body
    assert "median delay of +35 min" in body
    assert "CRITICAL" not in body  # Must never use CRITICAL when state is UNKNOWN
    assert "verified probability" in body.lower() and "not a verified probability" not in body.lower() or "not be interpreted as verified probabilities" in body.lower()
    assert "High probability" not in body

    # Case 2: Midnight rollover on estimated arrival + canonical backup option date
    subj2, body2 = render_alert(
        trip,
        "AT_RISK",
        0.68,
        "escalated to AT_RISK",
        35.0,
        6.0,
        [
            {
                "station": "CNB",
                "train": "12394",
                "name": "Sampoorna Kranti",
                "depLabel": "01:15 (+1d)",
                "departureDate": "2026-12-20",
                "waitMin": 60,
                "marginStatus": "COMFORTABLE",
                "statusVerified": False,
                "isDemoData": False,
            }
        ],
        mu_conn=0.0,
        conditional_on_leg2_schedule=False,
        uncertainty_level="MODERATE",
        alert_number=3,
        max_alerts=6,
    )
    assert "68%" in subj2
    assert "estimated arrival ~00:15 (+1d)" in body2
    assert "01:15 (+1d) on 2026-12-20 from CNB - 12394 Sampoorna Kranti" in body2
    assert "no booking has been made" in body2.lower()
    assert "Estimated Remaining Buffer: -10 min" in body2
    assert "uncalibrated heuristic risk indicator, not a verified probability" in body2
    assert "CRITICAL" not in body2
