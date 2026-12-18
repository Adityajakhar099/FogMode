"""Phase 6E.3 — Backend integration tests across API Gateway/Lambda, DynamoDB, Cognito, SNS, EventBridge, and external providers."""
from __future__ import annotations

import json
from typing import Any, Dict, List
from unittest.mock import MagicMock

from botocore.exceptions import ClientError

from tests.test_integration import _http_event, wired_app  # noqa: F401


def _parse_stdout_json(captured: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for line in captured.splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def _sample_trip_body(**overrides: Any) -> Dict[str, Any]:
    base: Dict[str, Any] = {
        "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
        "leg2": {"train": "12418", "schedDep": "14:45"},
        "transferStn": "CNB",
        "destStn": "PRYJ",
        "fog": "light",
        "scenario": "normal_journey",
    }
    base.update(overrides)
    return base


def test_public_vs_protected_routes_and_security_headers(wired_app):  # noqa: F811
    api, *_ = wired_app
    for path in ("/health", "/scenarios"):
        resp = api.handler(_http_event("GET", path, auth=False), None)
        assert resp["statusCode"] == 200
        assert resp["headers"]["X-Content-Type-Options"] == "nosniff"
        assert resp["headers"]["Cache-Control"] == "no-store"

    protected = [
        ("GET", "/trips", {}),
        ("POST", "/trips", {}),
        ("GET", "/trips/t-1", {"id": "t-1"}),
        ("PATCH", "/trips/t-1", {"id": "t-1"}),
        ("DELETE", "/trips/t-1", {"id": "t-1"}),
        ("POST", "/trips/t-1/tick", {"id": "t-1"}),
        ("POST", "/trips/t-1/explain", {"id": "t-1"}),
        ("GET", "/weather/CNB", {"station": "CNB"}),
        ("GET", "/hotels/CNB", {"station": "CNB"}),
        ("GET", "/railradar/train/12424", {"number": "12424"}),
    ]
    for method, path, params in protected:
        resp = api.handler(_http_event(method, path, path_params=params, auth=False), None)
        assert resp["statusCode"] == 401, f"{method} {path} should require auth"
        assert resp["headers"]["X-Content-Type-Options"] == "nosniff"


def test_body_size_limit_malformed_json_and_explain_question_cap(wired_app):  # noqa: F811
    api, *_ = wired_app

    # Oversized body (> 64 KB) -> 413
    big_ev = _http_event("POST", "/trips")
    big_ev["body"] = json.dumps({"pad": "x" * 70_000})
    assert api.handler(big_ev, None)["statusCode"] == 413

    # Malformed JSON -> 400
    bad_ev = _http_event("POST", "/trips")
    bad_ev["body"] = "{not-json"
    assert api.handler(bad_ev, None)["statusCode"] == 400

    # JSON array -> 400
    arr_ev = _http_event("POST", "/trips")
    arr_ev["body"] = "[1, 2, 3]"
    assert api.handler(arr_ev, None)["statusCode"] == 400

    # Reserved RATELIMIT# key cannot be read/modified/deleted as a trip
    for method, suffix in (("GET", ""), ("PATCH", ""), ("DELETE", ""), ("POST", "/tick"), ("POST", "/explain")):
        rl_id = "RATELIMIT#railradar#test-user-1#12345"
        r = api.handler(_http_event(method, f"/trips/{rl_id}{suffix}", {"fog": "dense"}, path_params={"id": rl_id}), None)
        assert r["statusCode"] == 404

    # Explain truncates long questions safely
    created = json.loads(api.handler(_http_event("POST", "/trips", _sample_trip_body()), None)["body"])
    tid = created["tripId"]
    exp = api.handler(
        _http_event("POST", f"/trips/{tid}/explain", {"question": "why? " * 500}, path_params={"id": tid}),
        None,
    )
    assert exp["statusCode"] == 200
    assert json.loads(exp["body"]).get("answer")


def test_weather_railradar_and_hotels_routes_mocked_and_rate_limited(wired_app, monkeypatch):  # noqa: F811
    api, *_ = wired_app
    from common import hotels as hotels_mod
    from common import railradar as rr_mod

    # Weather route
    monkeypatch.setattr(api, "get_corridor_fog", lambda stn, enable_live=True: {"station": stn, "fog": "light", "isPartial": False})
    assert api.handler(_http_event("GET", "/weather/CNB", path_params={"station": "CNB"}), None)["statusCode"] == 200
    assert api.handler(_http_event("GET", "/weather/A", path_params={"station": "A"}), None)["statusCode"] == 400
    assert api.handler(_http_event("GET", "/weather/CNB!", path_params={"station": "CNB!"}), None)["statusCode"] == 400

    # RailRadar route: valid + live summary, 404 missing, 400 invalid, 429 rate limit
    monkeypatch.setattr(rr_mod, "fetch_train_schedule", lambda tno: {"number": tno, "destination": "PNBE", "halts": []} if tno == "12424" else None)
    monkeypatch.setattr(
        rr_mod,
        "fetch_live_train",
        lambda *a, **kw: {"delay_min": 22, "status": "RUNNING", "current_station": "ETW", "current_station_name": "Etawah"},
    )
    ok_rr = api.handler(
        _http_event("GET", "/railradar/train/12424", path_params={"number": "12424"}, query_params={"live": "1"}),
        None,
    )
    assert ok_rr["statusCode"] == 200
    assert json.loads(ok_rr["body"])["liveSummary"]["delayMin"] == 22
    assert api.handler(_http_event("GET", "/railradar/train/99999", path_params={"number": "99999"}), None)["statusCode"] == 404
    assert api.handler(_http_event("GET", "/railradar/train/1", path_params={"number": "1"}), None)["statusCode"] == 400

    monkeypatch.setattr(api, "MAX_RAILRADAR_REQ_PER_MIN", 1)
    r_lim = api.handler(
        _http_event("GET", "/railradar/train/12424", path_params={"number": "12424"}, user_id="rr-limited-user"),
        None,
    )
    assert r_lim["statusCode"] == 200
    r_429 = api.handler(
        _http_event("GET", "/railradar/train/12424", path_params={"number": "12424"}, user_id="rr-limited-user"),
        None,
    )
    assert r_429["statusCode"] == 429

    # Hotels route: valid, validation, cross-user tripId 403, rate limit 429
    monkeypatch.setattr(
        hotels_mod,
        "find_nearby_hotels",
        lambda stn, lat, lon, **kw: {
            "station": stn,
            "status": "OK" if lat is not None else "COORDINATES_UNAVAILABLE",
            "hotels": [{"id": "n1", "name": "Station Inn", "distanceM": 300}] if lat is not None else [],
            "disclaimer": "Locations only. Live room availability is not verified.",
        },
    )
    h_ok = api.handler(_http_event("GET", "/hotels/CNB", path_params={"station": "CNB"}), None)
    assert h_ok["statusCode"] == 200
    assert json.loads(h_ok["body"])["status"] == "OK"
    assert api.handler(_http_event("GET", "/hotels/CNB", path_params={"station": "CNB"}, query_params={"radius": "abc"}), None)["statusCode"] == 400
    assert api.handler(_http_event("GET", "/hotels/CNB", path_params={"station": "CNB"}, query_params={"limit": "nope"}), None)["statusCode"] == 400

    # Cross-user tripId lookup for unknown station -> 403
    alice_trip = json.loads(api.handler(_http_event("POST", "/trips", _sample_trip_body(), user_id="alice"), None)["body"])["tripId"]
    h_403 = api.handler(
        _http_event("GET", "/hotels/ZZZ99", path_params={"station": "ZZZ99"}, query_params={"tripId": alice_trip}, user_id="bob"),
        None,
    )
    assert h_403["statusCode"] == 403

    monkeypatch.setattr(api, "MAX_OVERPASS_REQ_PER_MIN", 1)
    assert api.handler(_http_event("GET", "/hotels/CNB", path_params={"station": "CNB"}, user_id="hotel-lim"), None)["statusCode"] == 200
    assert api.handler(_http_event("GET", "/hotels/CNB", path_params={"station": "CNB"}, user_id="hotel-lim"), None)["statusCode"] == 429


def test_patch_mass_assignment_blocked_and_ownership_enforced(wired_app):  # noqa: F811
    api, _, trips, *_ = wired_app
    tid = json.loads(api.handler(_http_event("POST", "/trips", _sample_trip_body(), user_id="alice"), None)["body"])["tripId"]

    # Disallowed fields only -> 400
    bad = api.handler(
        _http_event("PATCH", f"/trips/{tid}", {"userId": "mallory", "status": "ENDED", "provider": "http"}, path_params={"id": tid}, user_id="alice"),
        None,
    )
    assert bad["statusCode"] == 400

    # Valid field mixed with disallowed -> only valid field applied
    ok = api.handler(
        _http_event("PATCH", f"/trips/{tid}", {"fog": "dense", "dropFeed": True, "userId": "mallory"}, path_params={"id": tid}, user_id="alice"),
        None,
    )
    assert ok["statusCode"] == 200
    stored = trips.get_item(Key={"tripId": tid})["Item"]
    assert stored["userId"] == "alice"
    assert stored["fog"] == "dense"
    assert stored["dropFeed"] is True

    # Non-boolean flag -> 400
    assert api.handler(_http_event("PATCH", f"/trips/{tid}", {"dropFeed": "yes"}, path_params={"id": tid}, user_id="alice"), None)["statusCode"] == 400

    # Cross-user isolation -> 403 across all trip routes
    for method, suffix, body in (
        ("GET", "", None),
        ("PATCH", "", {"fog": "clear"}),
        ("DELETE", "", None),
        ("POST", "/tick", None),
        ("POST", "/explain", {"question": "hi"}),
    ):
        r = api.handler(_http_event(method, f"/trips/{tid}{suffix}", body, path_params={"id": tid}, user_id="bob"), None)
        assert r["statusCode"] == 403


def test_scheduler_and_dynamodb_failure_observability(wired_app, monkeypatch, capsys):  # noqa: F811
    api, ev, trips, _, _, _, sched_mock = wired_app

    # 1. Scheduler create failure -> 500 + SchedulerOperationFailure + exactly 1 TripCreateFailure
    sched_mock.create_schedule.side_effect = ClientError({"Error": {"Code": "ServiceQuotaExceededException", "Message": "full"}}, "CreateSchedule")
    capsys.readouterr()
    r = api.handler(_http_event("POST", "/trips", _sample_trip_body()), None)
    assert r["statusCode"] == 500
    emf = [x for x in _parse_stdout_json(capsys.readouterr().out) if "_aws" in x]
    assert sum(x.get("SchedulerOperationFailure", 0) for x in emf if x.get("Service") == "fogmode-tripapi") == 1
    assert sum(x.get("TripCreateFailure", 0) for x in emf) == 1
    sched_mock.create_schedule.side_effect = None

    # Create valid trip for patch/delete/evaluator checks
    tid = json.loads(api.handler(_http_event("POST", "/trips", _sample_trip_body()), None)["body"])["tripId"]

    # 2. Patch DynamoDB throttle -> 500 + DynamoDBThrottle
    orig_update = trips.update_item
    monkeypatch.setattr(
        trips,
        "update_item",
        MagicMock(side_effect=ClientError({"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "hot"}}, "UpdateItem")),
    )
    capsys.readouterr()
    r_patch = api.handler(_http_event("PATCH", f"/trips/{tid}", {"fog": "dense"}, path_params={"id": tid}), None)
    assert r_patch["statusCode"] == 500
    emf_p = [x for x in _parse_stdout_json(capsys.readouterr().out) if "_aws" in x]
    assert sum(x.get("DynamoDBThrottle", 0) for x in emf_p if x.get("Table") == "TripsTable") == 1
    monkeypatch.setattr(trips, "update_item", orig_update)

    # 3. Evaluator GetItem throttle -> re-raises + DynamoDBThrottle + EvaluationFailure
    orig_get = trips.get_item
    monkeypatch.setattr(
        trips,
        "get_item",
        MagicMock(side_effect=ClientError({"Error": {"Code": "ThrottlingException", "Message": "slow down"}}, "GetItem")),
    )
    capsys.readouterr()
    try:
        ev.handler({"tripId": tid, "trigger": "scheduled"}, None)
        raise AssertionError("Expected ClientError")
    except ClientError:
        pass
    emf_e = [x for x in _parse_stdout_json(capsys.readouterr().out) if "_aws" in x]
    assert sum(x.get("DynamoDBThrottle", 0) for x in emf_e if x.get("Table") == "TripsTable") == 1
    assert sum(x.get("EvaluationFailure", 0) for x in emf_e if x.get("Service") == "fogmode-evaluator") == 1
    monkeypatch.setattr(trips, "get_item", orig_get)

    # 4. Delete schedule non-ResourceNotFound failure -> still 200, emits SchedulerOperationFailure
    sched_mock.delete_schedule.side_effect = ClientError({"Error": {"Code": "InternalServerException", "Message": "err"}}, "DeleteSchedule")
    capsys.readouterr()
    r_del = api.handler(_http_event("DELETE", f"/trips/{tid}", path_params={"id": tid}), None)
    assert r_del["statusCode"] == 200
    emf_d = [x for x in _parse_stdout_json(capsys.readouterr().out) if "_aws" in x]
    assert sum(x.get("SchedulerOperationFailure", 0) for x in emf_d if x.get("Service") == "fogmode-tripapi") == 1


def test_prospective_snapshot_capture_and_write_failure_isolation(wired_app, monkeypatch, capsys):  # noqa: F811
    api, ev, _, snaps, _, _, _ = wired_app
    tid = json.loads(api.handler(_http_event("POST", "/trips", _sample_trip_body(scenario="fog_patch", fog="dense")), None)["body"])["tripId"]
    created_snaps = [v for k, v in snaps.items.items() if k[0] == tid]
    assert len(created_snaps) >= 1
    assert any(s.get("modelVersion") for s in created_snaps)

    # Snapshot PutItem failure must not fail the tick handler and must emit SnapshotWriteFailure
    monkeypatch.setattr(
        snaps,
        "put_item",
        MagicMock(side_effect=ClientError({"Error": {"Code": "InternalServerError", "Message": "snap err"}}, "PutItem")),
    )
    capsys.readouterr()
    out = ev.handler({"tripId": tid, "trigger": "manual"}, None)
    assert out["tripId"] == tid
    emf = [x for x in _parse_stdout_json(capsys.readouterr().out) if "_aws" in x]
    assert sum(x.get("SnapshotWriteFailure", 0) for x in emf) >= 1


def test_multileg_3leg_creation_and_transfer_index_validation(wired_app):  # noqa: F811
    api, *_ = wired_app
    body = _sample_trip_body(
        legs=[
            {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
            {"train": "12418", "schedDep": "14:45", "schedArr": "17:00", "destStn": "PRYJ"},
            {"train": "12302", "schedDep": "17:50", "destStn": "PNBE"},
        ],
        transfers=[
            {"station": "CNB", "destStn": "PRYJ"},
            {"station": "PRYJ", "destStn": "PNBE", "schedArr": "17:00", "schedDep": "17:50"},
        ],
    )
    r = api.handler(_http_event("POST", "/trips", body), None)
    assert r["statusCode"] == 201
    tid = json.loads(r["body"])["tripId"]

    g1 = api.handler(_http_event("GET", f"/trips/{tid}", path_params={"id": tid}, query_params={"transferIndex": "1"}), None)
    assert g1["statusCode"] == 200
    g1_body = json.loads(g1["body"])
    assert g1_body["selectedTransferIndex"] == 1
    assert len(g1_body["trip"]["transfers"]) == 2

    g_bad = api.handler(_http_event("GET", f"/trips/{tid}", path_params={"id": tid}, query_params={"transferIndex": "xyz"}), None)
    assert g_bad["statusCode"] == 400
