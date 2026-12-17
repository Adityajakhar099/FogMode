"""Integration tests connecting tripapi.app and evaluator.app over an in-memory DynamoDB fake."""
from __future__ import annotations

import copy
import importlib
import io
import json
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from botocore.exceptions import ClientError

from common.fogmode_risk import phi


def _validate_ddb_value(val: Any) -> None:
    """Reject raw floats and non-finite Decimals just like DynamoDB."""
    if val is None or isinstance(val, (bool, str, int, bytes)):
        return
    if isinstance(val, float):
        raise TypeError(f"DynamoDB does not allow float types: {val!r}")
    if isinstance(val, Decimal):
        if val.is_nan() or val.is_infinite():
            raise ValueError(f"DynamoDB does not allow non-finite Decimal: {val!r}")
        return
    if isinstance(val, list):
        for item in val:
            _validate_ddb_value(item)
        return
    if isinstance(val, dict):
        for k, v in val.items():
            assert isinstance(k, str)
            _validate_ddb_value(v)
        return
    raise TypeError(f"Unsupported DynamoDB value type: {type(val)}")


class FakeDynamoTable:
    """Minimal in-memory DynamoDB table supporting get, put, conditional update, and query."""

    def __init__(self, key_name: str = "tripId", sort_key: str | None = None):
        self.key_name = key_name
        self.sort_key = sort_key
        self.items: Dict[Any, Dict[str, Any]] = {}
        self.force_conflict_next = False

    def _pk(self, key: Dict[str, Any]) -> Any:
        if self.sort_key:
            return (key[self.key_name], key[self.sort_key])
        return key[self.key_name]

    def put_item(self, Item: Dict[str, Any], ConditionExpression: str | None = None) -> Dict[str, Any]:
        _validate_ddb_value(Item)
        pk = self._pk(Item)
        if ConditionExpression == f"attribute_not_exists({self.key_name})" and pk in self.items:
            raise ClientError(
                {"Error": {"Code": "ConditionalCheckFailedException", "Message": "Exists"}},
                "PutItem",
            )
        self.items[pk] = copy.deepcopy(Item)
        return {}

    def get_item(self, Key: Dict[str, Any]) -> Dict[str, Any]:
        item = self.items.get(self._pk(Key))
        return {"Item": copy.deepcopy(item)} if item is not None else {}

    def update_item(
        self,
        Key: Dict[str, Any],
        UpdateExpression: str,
        ExpressionAttributeNames: Dict[str, str],
        ExpressionAttributeValues: Dict[str, Any],
        ConditionExpression: str | None = None,
    ) -> Dict[str, Any]:
        _validate_ddb_value(ExpressionAttributeValues)
        pk = self._pk(Key)
        cur = copy.deepcopy(self.items.get(pk, {}))
        if self.force_conflict_next:
            self.force_conflict_next = False
            raise ClientError(
                {"Error": {"Code": "ConditionalCheckFailedException", "Message": "Forced conflict"}},
                "UpdateItem",
            )
        if ConditionExpression == "#version = :expected":
            expected = ExpressionAttributeValues[":expected"]
            if cur.get("version") != expected:
                raise ClientError(
                    {"Error": {"Code": "ConditionalCheckFailedException", "Message": "Version mismatch"}},
                    "UpdateItem",
                )
        assert UpdateExpression.startswith("SET ")
        for clause in UpdateExpression[4:].split(","):
            lhs, rhs = [p.strip() for p in clause.split("=", 1)]
            attr = ExpressionAttributeNames[lhs]
            val = ExpressionAttributeValues[rhs]
            cur[attr] = copy.deepcopy(val)
        self.items[pk] = cur
        return {"Attributes": copy.deepcopy(cur)}

    def query(
        self,
        KeyConditionExpression: Any,
        ScanIndexForward: bool = True,
        Limit: int = 50,
    ) -> Dict[str, Any]:
        # Extract simple equality/gte values from boto3 ConditionExpression
        expr = KeyConditionExpression.get_expression()
        rows = list(self.items.values())

        def _match(item: Dict[str, Any], node: Dict[str, Any]) -> bool:
            op = node["operator"]
            vals = node["values"]
            if op == "AND":
                return all(_match(item, v.get_expression()) for v in vals)
            key_attr = vals[0].name
            target = vals[1]
            actual = item.get(key_attr)
            if op == "=":
                return actual == target
            if op == ">=":
                return actual is not None and actual >= target
            raise NotImplementedError(op)

        matched = [copy.deepcopy(r) for r in rows if _match(r, expr)]
        if self.sort_key:
            matched.sort(key=lambda r: r[self.sort_key], reverse=not ScanIndexForward)
        return {"Items": matched[:Limit]}


def _http_event(method: str, path: str, body: Dict[str, Any] | None = None, path_params: Dict[str, str] | None = None):
    return {
        "requestContext": {"http": {"method": method}},
        "rawPath": path,
        "pathParameters": path_params or {},
        "body": json.dumps(body) if body is not None else None,
    }


@pytest.fixture
def wired_app(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-south-1")
    monkeypatch.setenv("TRIPS_TABLE", "trips")
    monkeypatch.setenv("SNAPSHOTS_TABLE", "snaps")
    monkeypatch.setenv("TIMETABLE_TABLE", "timetable")
    monkeypatch.setenv("ALERT_TOPIC_ARN", "arn:aws:sns:ap-south-1:000000000000:fog")
    monkeypatch.setenv("EVALUATOR_ARN", "arn:aws:lambda:ap-south-1:000000000000:function:eval")
    monkeypatch.setenv("SCHEDULER_ROLE_ARN", "arn:aws:iam::000000000000:role/sched")

    trips = FakeDynamoTable("tripId")
    snaps = FakeDynamoTable("tripId", "ts")
    timetable = FakeDynamoTable("station", "depKey")
    sns_mock = MagicMock()
    sched_mock = MagicMock()

    sys.modules.pop("evaluator.app", None)
    sys.modules.pop("tripapi.app", None)
    ev = importlib.import_module("evaluator.app")
    api = importlib.import_module("tripapi.app")

    ev.TRIPS = trips
    ev.SNAPS = snaps
    ev.TIMETABLE = timetable
    ev.sns = sns_mock
    ev.scheduler = sched_mock

    api.TRIPS = trips
    api.SNAPS = snaps
    api.TIMETABLE = timetable
    api.sns = sns_mock
    api.scheduler = sched_mock

    def _invoke(FunctionName, InvocationType, Payload):
        event = json.loads(Payload.decode("utf-8"))
        out = ev.handler(event, None)
        return {"Payload": io.BytesIO(json.dumps(out).encode("utf-8"))}

    api.lam = MagicMock()
    api.lam.invoke.side_effect = _invoke

    return api, ev, trips, snaps, timetable, sns_mock, sched_mock


def test_full_trip_lifecycle_decimal_none_serialization_and_score_reproducibility(wired_app):
    api, ev, trips, snaps, _, sns_mock, _ = wired_app

    # Create trip (normal_journey has leg2Reports=[])
    resp = api.handler(
        _http_event(
            "POST",
            "/trips",
            {
                "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
                "leg2": {"train": "12418", "schedDep": "14:45"},
                "transferStn": "CNB",
                "destStn": "PRYJ",
                "fog": "clear",
                "scenario": "normal_journey",
            },
        ),
        None,
    )
    assert resp["statusCode"] == 201
    created = json.loads(resp["body"])
    trip_id = created["tripId"]

    # GET trip -> JSON clean (no Decimal leakage, explicit nulls)
    get_resp = api.handler(_http_event("GET", f"/trips/{trip_id}", path_params={"id": trip_id}), None)
    assert get_resp["statusCode"] == 200
    payload = json.loads(get_resp["body"])
    t = payload["trip"]
    assert t["muConn"] is None
    assert t["sigmaConn"] is None
    assert t["leg2DataStatus"] == "MISSING"
    assert t["state"] == "UNKNOWN"  # conservative: leg2 missing
    assert t["isCalibratedProbability"] is False

    # Verify persisted model components reproduce riskScore directly
    reproduced = phi(t["shortfallMin"] / t["baseSd"])
    assert t["riskScore"] == pytest.approx(reproduced, abs=1e-3)

    # Raw DynamoDB item stores Decimal (never float)
    raw = trips.get_item(Key={"tripId": trip_id})["Item"]
    assert isinstance(raw["mu"], Decimal)
    assert raw["muConn"] is None

    # PATCH dropFeedLeg2
    patch_resp = api.handler(
        _http_event("PATCH", f"/trips/{trip_id}", {"dropFeedLeg2": True}, path_params={"id": trip_id}),
        None,
    )
    assert patch_resp["statusCode"] == 200

    # EXPLAIN mentions UNKNOWN (never SAFE)
    exp_resp = api.handler(
        _http_event("POST", f"/trips/{trip_id}/explain", {"question": "Why is my status this way?"}, path_params={"id": trip_id}),
        None,
    )
    assert exp_resp["statusCode"] == 200
    exp = json.loads(exp_resp["body"])
    assert "UNKNOWN" in exp["answer"]
    assert "Status is SAFE" not in exp["answer"]


def test_cross_midnight_leg2_date_and_ist_default(wired_app, monkeypatch):
    api, ev, trips, _, _, _, _ = wired_app

    fetched: List[tuple] = []

    class _SpyProvider:
        def clock(self, trip, now_epoch):
            return 30.0, {"simNowMin": 30.0}

        def fetch(self, train_no, date_str, transfer_stn, now_min, trip, leg="leg1"):
            fetched.append((leg, train_no, date_str))
            return {"t_min": 30.0, "delay_min": 0.0, "run_left_min": 120.0, "status": "RUNNING", "source": "spy", "kind": "observed"}

    monkeypatch.setattr(ev, "get_provider", lambda t: _SpyProvider())

    # 2026-12-17 20:00 UTC == 2026-12-18 01:30 IST
    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            base = datetime(2026, 12, 17, 20, 0, 0, tzinfo=timezone.utc)
            return base.astimezone(tz) if tz else base.replace(tzinfo=None)

    monkeypatch.setattr(api, "datetime", _FixedDatetime)

    # Cross-midnight: 23:40 -> 00:25
    resp = api.handler(
        _http_event(
            "POST",
            "/trips",
            {
                "leg1": {"train": "12424", "schedArr": "23:40"},
                "leg2": {"train": "12418", "schedDep": "00:25"},
            },
        ),
        None,
    )
    assert resp["statusCode"] == 201
    trip_id = json.loads(resp["body"])["tripId"]
    stored = trips.get_item(Key={"tripId": trip_id})["Item"]
    assert stored["leg1"]["date"] == "2026-12-18"  # IST date, not UTC 2026-12-17
    assert stored["leg2"]["date"] == "2026-12-19"  # next calendar day
    assert stored["crossesMidnight"] is True
    assert ("leg1", "12424", "2026-12-18") in fetched
    assert ("leg2", "12418", "2026-12-19") in fetched


def test_nodata_persists_unknown_and_advances_clock_without_claiming_safe(wired_app, monkeypatch):
    api, ev, trips, _, _, _, _ = wired_app

    class _EmptyLeg1Provider:
        def clock(self, trip, now_epoch):
            prev = float(trip.get("simNowMin", 0))
            nxt = 30.0 if prev == 0 else prev + 10.0
            return nxt, {"simNowMin": nxt}

        def fetch(self, train_no, date_str, transfer_stn, now_min, trip, leg="leg1"):
            if leg == "leg2" and now_min == 30.0:
                return {"t_min": 30.0, "delay_min": 5.0, "run_left_min": 120.0, "status": "RUNNING", "source": "spy", "kind": "observed"}
            return None

    monkeypatch.setattr(ev, "get_provider", lambda t: _EmptyLeg1Provider())

    resp = api.handler(_http_event("POST", "/trips", {}), None)
    assert resp["statusCode"] == 201
    body = json.loads(resp["body"])
    assert body["initial"]["noData"] is True
    assert body["initial"]["state"] == "UNKNOWN"

    trip_id = body["tripId"]
    stored = trips.get_item(Key={"tripId": trip_id})["Item"]
    assert stored["state"] == "UNKNOWN"
    assert float(stored["simNowMin"]) == 30.0
    assert len(stored["leg2Reports"]) == 1  # preserved instead of dropped


def test_sns_failure_and_conditional_update_conflict(wired_app, monkeypatch):
    api, ev, trips, _, _, sns_mock, _ = wired_app

    class _CancelProvider:
        def __init__(self, reason="leg1"):
            self.reason = reason

        def clock(self, trip, now_epoch):
            return 60.0, {"simNowMin": 60.0}

        def fetch(self, train_no, date_str, transfer_stn, now_min, trip, leg="leg1"):
            if leg == "leg1":
                return {"t_min": 60.0, "delay_min": None, "run_left_min": None, "status": "CANCELLED", "source": "spy", "kind": "observed"}
            return {"t_min": 60.0, "delay_min": 0.0, "run_left_min": 120.0, "status": "RUNNING", "source": "spy", "kind": "observed"}

    monkeypatch.setattr(ev, "get_provider", lambda t: _CancelProvider())
    sns_mock.publish.side_effect = ClientError(
        {"Error": {"Code": "InternalError", "Message": "SNS down"}}, "Publish"
    )

    resp = api.handler(_http_event("POST", "/trips", {}), None)
    assert resp["statusCode"] == 201
    body = json.loads(resp["body"])
    assert body["initial"]["state"] == "DISRUPTED"
    assert body["initial"]["alert"] is True
    assert body["initial"]["alertDelivered"] is False  # handled gracefully

    # State was still committed (claim-before-send)
    trip_id = body["tripId"]
    assert trips.get_item(Key={"tripId": trip_id})["Item"]["state"] == "DISRUPTED"

    # Now simulate ConditionalCheckFailedException on tick -> no SNS call
    sns_mock.publish.reset_mock()
    sns_mock.publish.side_effect = None
    trips.force_conflict_next = True
    tick_resp = api.handler(_http_event("POST", f"/trips/{trip_id}/tick", path_params={"id": trip_id}), None)
    assert tick_resp["statusCode"] == 200
    assert json.loads(tick_resp["body"])["conflict"] is True
    assert sns_mock.publish.call_count == 0


def test_disruption_reason_change_and_leg2_cancelled_returns_onward_options(wired_app, monkeypatch):
    api, ev, trips, _, timetable, sns_mock, _ = wired_app

    timetable.put_item(
        {
            "station": "CNB",
            "depKey": "0960#12302",
            "train": "12302",
            "name": "Howrah Rajdhani",
            "destination": "PRYJ",
            "depMin": 960,
        }
    )
    timetable.put_item(
        {
            "station": "CNB",
            "depKey": "0930#99999",
            "train": "99999",
            "name": "Wrong Dest Express",
            "destination": "HWH",
            "depMin": 930,
        }
    )

    phase = {"step": 1}

    class _SeqProvider:
        def clock(self, trip, now_epoch):
            return 60.0 if phase["step"] == 1 else 70.0, {}

        def fetch(self, train_no, date_str, transfer_stn, now_min, trip, leg="leg1"):
            if phase["step"] == 1:
                if leg == "leg1":
                    return {"t_min": 60.0, "delay_min": 5.0, "run_left_min": 120.0, "status": "RUNNING", "source": "spy", "kind": "observed"}
                return {"t_min": 60.0, "delay_min": None, "run_left_min": None, "status": "CANCELLED", "source": "spy", "kind": "observed"}
            return {"t_min": 70.0, "delay_min": None, "run_left_min": None, "status": "CANCELLED", "source": "spy", "kind": "observed"}

    monkeypatch.setattr(ev, "get_provider", lambda t: _SeqProvider())

    resp = api.handler(_http_event("POST", "/trips", {}), None)
    body = json.loads(resp["body"])
    trip_id = body["tripId"]
    assert body["initial"]["state"] == "DISRUPTED"
    assert body["initial"]["disruptionReason"] == "leg2_cancelled"
    assert sns_mock.publish.call_count == 1
    assert "Howrah Rajdhani" in sns_mock.publish.call_args.kwargs["Message"]
    assert "Wrong Dest Express" not in sns_mock.publish.call_args.kwargs["Message"]

    # Step 2: leg 1 also cancels -> disruption reason changes -> second alert fires
    phase["step"] = 2
    tick = ev.handler({"tripId": trip_id}, None)
    assert tick["disruptionReason"] == "both_trains_cancelled"
    assert tick["alert"] is True
    assert sns_mock.publish.call_count == 2


@pytest.mark.parametrize("bad_now", [float("nan"), float("inf"), float("-inf")])
def test_evaluator_handles_invalid_clock_conservatively_without_crashing(wired_app, monkeypatch, bad_now):
    api, ev, trips, _, _, sns_mock, _ = wired_app

    # Seed a SAFE trip and a CRITICAL trip
    for tid, start_state, expected_state in [("safe-t", "SAFE", "UNKNOWN"), ("crit-t", "CRITICAL", "CRITICAL")]:
        trips.put_item(
            {
                "tripId": tid,
                "status": "ACTIVE",
                "state": start_state,
                "alertedState": start_state,
                "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
                "leg2": {"train": "12418", "date": "2026-12-17", "schedDep": "14:45"},
                "transferStn": "CNB",
                "arrMinOfDay": 840,
                "depMinOfDay": 885,
                "gapMin": 45,
                "mctMin": 20,
                "fog": "clear",
                "version": 1,
            }
        )

        class _BadClockProvider:
            def clock(self, trip, now_epoch):
                return bad_now, {"simNowMin": bad_now}

            def fetch(self, *a, **k):
                raise AssertionError("fetch must not be called with invalid clock")

        monkeypatch.setattr(ev, "get_provider", lambda t: _BadClockProvider())
        res = ev.handler({"tripId": tid}, None)
        assert res["invalidClock"] is True
        assert res["state"] == expected_state
        assert res["p"] is None
        assert res["alert"] is False

        stored = trips.get_item(Key={"tripId": tid})["Item"]
        assert stored["state"] == expected_state
        assert stored["uncertaintyLevel"] == "INSUFFICIENT_DATA"
        assert "invalid_clock_time" in stored["uncertaintyReasons"]
        assert "simNowMin" not in stored  # invalid extra not persisted
        assert sns_mock.publish.call_count == 0


@pytest.mark.parametrize("bad_val", [float("nan"), float("inf"), float("-inf"), Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")])
def test_dec_rejects_non_finite_values_in_evaluator_and_tripapi(wired_app, bad_val):
    api, ev, _, _, _, _, _ = wired_app
    with pytest.raises(ValueError, match="non-finite"):
        ev._dec({"nested": [bad_val]})
    with pytest.raises(ValueError, match="non-finite"):
        api._dec({"nested": [bad_val]})


def test_dec_preserves_valid_zero_and_none(wired_app):
    api, ev, _, _, _, _, _ = wired_app
    assert ev._dec({"z": 0.0, "n": None, "b": False}) == {"z": Decimal("0.0"), "n": None, "b": False}
    assert api._dec({"z": 0.0, "n": None, "b": True}) == {"z": Decimal("0.0"), "n": None, "b": True}


def test_evaluator_http_provider_nan_degrades_gracefully(wired_app, monkeypatch):
    from unittest.mock import patch as _patch

    _, ev, trips, _, _, _, _ = wired_app
    trips.put_item(
        {
            "tripId": "http-nan",
            "status": "ACTIVE",
            "state": "UNKNOWN",
            "alertedState": "UNKNOWN",
            "provider": "http",
            "originEpoch": 0,
            "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
            "leg2": {"train": "12418", "date": "2026-12-17", "schedDep": "14:45"},
            "transferStn": "CNB",
            "arrMinOfDay": 840,
            "depMinOfDay": 885,
            "gapMin": 45,
            "mctMin": 20,
            "fog": "clear",
            "version": 1,
            "leg1Reports": [{"t_min": Decimal("30"), "delay_min": Decimal("5"), "run_left_min": Decimal("120"), "status": "RUNNING"}],
        }
    )
    monkeypatch.setenv("RAIL_API_URL", "https://example.test")
    monkeypatch.setattr(ev.time, "time", lambda: 3600.0)  # now_min = 60

    mock_resp = MagicMock()
    mock_resp.read.return_value = b'{"status": "running", "delay_min": NaN, "run_left_min": 90, "t_min": 60}'
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.__exit__.return_value = False

    with _patch("urllib.request.urlopen", return_value=mock_resp):
        res = ev.handler({"tripId": "http-nan"}, None)

    # Degraded gracefully: did not crash, kept prior t=30 report (stale=30)
    assert res["staleMin"] == 30.0
    assert res["state"] == "UNKNOWN"


def test_evaluator_propagates_out_of_order_report_flag(wired_app, monkeypatch):
    _, ev, trips, snaps, _, _, _ = wired_app
    trips.put_item(
        {
            "tripId": "ooo-t",
            "status": "ACTIVE",
            "state": "SAFE",
            "alertedState": "UNKNOWN",
            "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
            "leg2": {"train": "12418", "date": "2026-12-17", "schedDep": "14:45"},
            "transferStn": "CNB",
            "arrMinOfDay": 840,
            "depMinOfDay": 885,
            "gapMin": 45,
            "mctMin": 20,
            "fog": "clear",
            "version": 1,
            "leg1Reports": [{"t_min": Decimal("60"), "delay_min": Decimal("0"), "run_left_min": Decimal("120"), "status": "RUNNING"}],
            "leg2Reports": [{"t_min": Decimal("60"), "delay_min": Decimal("0"), "run_left_min": Decimal("120"), "status": "RUNNING"}],
        }
    )

    class _LateReportProvider:
        def clock(self, trip, now_epoch):
            return 60.0, {}

        def fetch(self, train_no, date_str, transfer_stn, now_min, trip, leg="leg1"):
            if leg == "leg1":
                # Late-arriving report with t_min=30 < existing t_min=60
                return {"t_min": 30.0, "delay_min": 15.0, "run_left_min": 150.0, "status": "RUNNING", "source": "spy", "kind": "observed"}
            return None

    monkeypatch.setattr(ev, "get_provider", lambda t: _LateReportProvider())
    ev.handler({"tripId": "ooo-t"}, None)

    stored = trips.get_item(Key={"tripId": "ooo-t"})["Item"]
    assert "leg1_out_of_order_reports" in stored["uncertaintyReasons"]
    assert stored["uncertaintyLevel"] == "MODERATE"
    # Stored list remains chronologically sorted
    assert [float(r["t_min"]) for r in stored["leg1Reports"]] == [30.0, 60.0]

    # Snapshot also records the flag
    snap = next(iter(snaps.items.values()))
    assert "leg1_out_of_order_reports" in snap["uncertaintyReasons"]


def test_tripapi_get_and_explain_return_structured_recommendations_and_filter_destination(wired_app):
    api, _, _, _, _, _, _ = wired_app
    resp = api.handler(
        _http_event(
            "POST",
            "/trips",
            {
                "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
                "leg2": {"train": "12418", "schedDep": "14:45"},
                "transferStn": "CNB",
                "destStn": "PRYJ",
                "fog": "clear",
                "scenario": "normal_journey",
            },
        ),
        None,
    )
    trip_id = json.loads(resp["body"])["tripId"]
    get_body = json.loads(api.handler(_http_event("GET", f"/trips/{trip_id}", path_params={"id": trip_id}), None)["body"])
    assert "recommendations" in get_body
    rec = get_body["recommendations"]
    assert rec["destination"] == "PRYJ"
    assert rec["isDemoTimetable"] is True
    assert all(o["destination"] == "PRYJ" for o in get_body["options"])
    assert all(o["isConfirmedService"] is False for o in get_body["options"])

    # Missing station coverage (NDLS not in timetable_demo.csv)
    resp_ndls = api.handler(
        _http_event(
            "POST",
            "/trips",
            {
                "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
                "leg2": {"train": "12418", "schedDep": "14:45"},
                "transferStn": "NDLS",
                "destStn": "PRYJ",
                "fog": "clear",
                "scenario": "normal_journey",
            },
        ),
        None,
    )
    tid_ndls = json.loads(resp_ndls["body"])["tripId"]
    get_ndls = json.loads(api.handler(_http_event("GET", f"/trips/{tid_ndls}", path_params={"id": tid_ndls}), None)["body"])
    assert get_ndls["options"] == []
    assert get_ndls["recommendations"]["coverageStatus"] == "MISSING_STATION"
    assert "NDLS" in get_ndls["recommendations"]["explanation"]

    exp_ndls = json.loads(
        api.handler(
            _http_event("POST", f"/trips/{tid_ndls}/explain", {"question": "What are my next trains?"}, path_params={"id": tid_ndls}),
            None,
        )["body"]
    )
    assert "NDLS" in exp_ndls["answer"]
