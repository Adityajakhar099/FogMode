"""Integration tests connecting tripapi.app and evaluator.app over an in-memory DynamoDB fake."""
from __future__ import annotations

import copy
import importlib
import io
import json
import re
import sys
import threading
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
        self._lock = threading.Lock()

    def _pk(self, key: Dict[str, Any]) -> Any:
        if self.sort_key:
            return (key[self.key_name], key[self.sort_key])
        return key[self.key_name]

    def put_item(self, Item: Dict[str, Any], ConditionExpression: str | None = None) -> Dict[str, Any]:
        _validate_ddb_value(Item)
        pk = self._pk(Item)
        cond_no_exist = (
            ConditionExpression == f"attribute_not_exists({self.key_name})"
            or (
                self.sort_key is not None
                and ConditionExpression in (
                    f"attribute_not_exists({self.sort_key})",
                    f"attribute_not_exists({self.key_name}) AND attribute_not_exists({self.sort_key})",
                )
            )
        )
        if cond_no_exist and pk in self.items:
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
        with self._lock:
            cur = copy.deepcopy(self.items.get(pk, {self.key_name: Key[self.key_name]} if not self.sort_key else {self.key_name: Key[self.key_name], self.sort_key: Key[self.sort_key]}))
            if self.force_conflict_next:
                self.force_conflict_next = False
                raise ClientError(
                    {"Error": {"Code": "ConditionalCheckFailedException", "Message": "Forced conflict"}},
                    "UpdateItem",
                )
            if ConditionExpression == f"attribute_exists({self.key_name})" and pk not in self.items:
                raise ClientError(
                    {"Error": {"Code": "ConditionalCheckFailedException", "Message": "Does not exist"}},
                    "UpdateItem",
                )
            if ConditionExpression == f"attribute_exists({self.key_name}) AND #uid = :uid":
                if pk not in self.items or cur.get(ExpressionAttributeNames["#uid"]) != ExpressionAttributeValues[":uid"]:
                    raise ClientError(
                        {"Error": {"Code": "ConditionalCheckFailedException", "Message": "Owner mismatch or missing"}},
                        "UpdateItem",
                    )
            if ConditionExpression == "#version = :expected":
                expected = ExpressionAttributeValues[":expected"]
                if cur.get("version") != expected:
                    raise ClientError(
                        {"Error": {"Code": "ConditionalCheckFailedException", "Message": "Version mismatch"}},
                        "UpdateItem",
                    )
            if ConditionExpression == "#version = :expected AND (attribute_not_exists(#alertCount) OR #alertCount < :max_alerts)":
                expected = ExpressionAttributeValues[":expected"]
                max_alerts = ExpressionAttributeValues[":max_alerts"]
                cur_cnt = cur.get("alertCount")
                if cur.get("version") != expected or (cur_cnt is not None and not (cur_cnt < max_alerts)):
                    raise ClientError(
                        {"Error": {"Code": "ConditionalCheckFailedException", "Message": "Version mismatch or alert cap reached"}},
                        "UpdateItem",
                    )
            if ConditionExpression == "#lastAlertEventId = :claimed_evt AND #alertCount = :claimed_cnt":
                if (
                    cur.get("lastAlertEventId") != ExpressionAttributeValues[":claimed_evt"]
                    or cur.get("alertCount") != ExpressionAttributeValues[":claimed_cnt"]
                ):
                    raise ClientError(
                        {"Error": {"Code": "ConditionalCheckFailedException", "Message": "Claim mismatch"}},
                        "UpdateItem",
                    )
            if ConditionExpression == "attribute_not_exists(#c) OR #c < :limit":
                attr_c = ExpressionAttributeNames["#c"]
                limit = ExpressionAttributeValues[":limit"]
                if attr_c in cur and not (cur[attr_c] < limit):
                    raise ClientError(
                        {"Error": {"Code": "ConditionalCheckFailedException", "Message": "Limit reached"}},
                        "UpdateItem",
                    )
            assert UpdateExpression.startswith("SET ")
            add_part = ""
            set_part = UpdateExpression[4:]
            if " ADD " in set_part:
                set_part, add_part = set_part.split(" ADD ", 1)
            for clause in re.split(r",\s*(?![^()]*\))", set_part):
                clause = clause.strip()
                if not clause:
                    continue
                lhs, rhs = [p.strip() for p in clause.split("=", 1)]
                attr = ExpressionAttributeNames[lhs]
                m = re.fullmatch(r"if_not_exists\(\s*([^,\s]+)\s*,\s*([^\s)]+)\s*\)", rhs)
                if m:
                    chk_attr = ExpressionAttributeNames[m.group(1)]
                    if chk_attr not in cur:
                        cur[attr] = copy.deepcopy(ExpressionAttributeValues[m.group(2)])
                else:
                    cur[attr] = copy.deepcopy(ExpressionAttributeValues[rhs])
            if add_part.strip():
                for clause in add_part.split(","):
                    lhs, rhs = clause.strip().split()
                    attr = ExpressionAttributeNames[lhs]
                    cur[attr] = cur.get(attr, 0) + copy.deepcopy(ExpressionAttributeValues[rhs])
            self.items[pk] = cur
            return {"Attributes": copy.deepcopy(cur)}

    def query(
        self,
        KeyConditionExpression: Any,
        ScanIndexForward: bool = True,
        Limit: int = 50,
        IndexName: str | None = None,
        ExclusiveStartKey: Any = None,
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


def _http_event(
    method: str,
    path: str,
    body: Dict[str, Any] | None = None,
    path_params: Dict[str, str] | None = None,
    user_id: str | None = "test-user-1",
    email: str | None = None,
    auth: bool = True,
    headers: Dict[str, str] | None = None,
    query_params: Dict[str, str] | None = None,
):
    rc: Dict[str, Any] = {"http": {"method": method}}
    if auth and user_id is not None:
        claims: Dict[str, Any] = {"sub": user_id}
        if email is not None:
            claims["email"] = email
        rc["authorizer"] = {"jwt": {"claims": claims}}
    ev: Dict[str, Any] = {
        "requestContext": rc,
        "rawPath": path,
        "pathParameters": path_params or {},
        "body": json.dumps(body) if body is not None else None,
    }
    if headers:
        ev["headers"] = headers
    if query_params:
        ev["queryStringParameters"] = query_params
    return ev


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
    api.cognito_idp = MagicMock()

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


def test_evaluator_r7_outside_horizon_does_not_suppress_later_at_risk_escalation(wired_app, monkeypatch):
    _, ev, trips, _, _, sns_mock, _ = wired_app
    trips.put_item(
        {
            "tripId": "r7-esc",
            "status": "ACTIVE",
            "state": "UNKNOWN",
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
        }
    )

    step = {"n": 1}

    class _Prov:
        def clock(self, trip, now_epoch):
            return (30.0 if step["n"] == 1 else 100.0), {}

        def fetch(self, train_no, date_str, transfer_stn, now_min, trip, leg="leg1"):
            if step["n"] == 1:
                # Outside 180-min horizon (run_left=220), leg1 AT_RISK (delay=28), leg2 UNKNOWN
                if leg == "leg1":
                    return {"t_min": 30.0, "delay_min": 28.0, "run_left_min": 220.0, "status": "RUNNING", "source": "spy", "kind": "observed"}
                return {"t_min": 30.0, "delay_min": None, "run_left_min": None, "status": "UNKNOWN", "source": "spy", "kind": "observed"}
            # Inside horizon (run_left=120), leg2 now RUNNING on time, leg1 still AT_RISK (delay=28)
            if leg == "leg1":
                return {"t_min": 100.0, "delay_min": 28.0, "run_left_min": 120.0, "status": "RUNNING", "source": "spy", "kind": "observed"}
            return {"t_min": 100.0, "delay_min": 0.0, "run_left_min": 120.0, "status": "RUNNING", "source": "spy", "kind": "observed"}

    monkeypatch.setattr(ev, "get_provider", lambda t: _Prov())

    r1 = ev.handler({"tripId": "r7-esc"}, None)
    assert r1["alert"] is True and "unknown" in r1["why"].lower()
    # alertedState must remain UNKNOWN (not AT_RISK) so later escalation fires
    assert trips.get_item(Key={"tripId": "r7-esc"})["Item"]["alertedState"] == "UNKNOWN"

    step["n"] = 2
    r2 = ev.handler({"tripId": "r7-esc"}, None)
    assert r2["alert"] is True and "escalated to AT_RISK" in r2["why"]
    assert trips.get_item(Key={"tripId": "r7-esc"})["Item"]["alertedState"] == "AT_RISK"


@pytest.mark.parametrize(
    "case,weather_payload,expect_partial,expect_reason,expect_fog",
    [
        (
            "complete",
            {
                "fogCategory": "clear",
                "minVisibilityM": 5000.0,
                "segments": [{"station": "CNB", "isPartial": False}] * 3,
                "stationsRequested": 3,
                "stationsMatched": 3,
                "isPartial": False,
                "coverageWarning": None,
                "source": "open-meteo",
                "kind": "forecast",
            },
            False,
            None,
            "clear",
        ),
        (
            "one_missing_station",
            {
                "fogCategory": "clear",
                "minVisibilityM": 5000.0,
                "segments": [{"station": "CNB", "isPartial": False}] * 2,
                "stationsRequested": 3,
                "stationsMatched": 2,
                "isPartial": True,
                "coverageWarning": "Partial weather coverage: 2/3 corridor stations matched.",
                "source": "open-meteo",
                "kind": "forecast",
            },
            True,
            "weather_coverage_partial",
            "clear",  # NOT forced to dense
        ),
        (
            "partial_hourly",
            {
                "fogCategory": "clear",
                "minVisibilityM": 5000.0,
                "segments": [{"station": "CNB", "isPartial": True}],
                "stationsRequested": 3,
                "stationsMatched": 3,
                "isPartial": True,
                "coverageWarning": "Partial weather coverage: one or more stations have incomplete hourly windows.",
                "source": "open-meteo",
                "kind": "forecast",
            },
            True,
            "weather_coverage_partial",
            "clear",
        ),
        (
            "all_unavailable",
            {
                "fogCategory": "light",
                "minVisibilityM": None,
                "segments": [],
                "stationsRequested": 3,
                "stationsMatched": 0,
                "isPartial": True,
                "coverageWarning": "Using fallback preset (forecast unavailable); live forecast unavailable.",
                "source": "manual-preset",
                "kind": "estimated",
                "fallbackReason": "forecast_unavailable",
            },
            True,
            "weather_forecast_unavailable",
            "light",  # preserves configured fallback_fog, NOT forced to dense
        ),
    ],
)
def test_evaluator_propagates_weather_coverage_without_altering_score(
    wired_app, monkeypatch, case, weather_payload, expect_partial, expect_reason, expect_fog
):
    _, ev, trips, snaps, _, sns_mock, _ = wired_app
    tid = f"wx-{case}"
    trips.put_item(
        {
            "tripId": tid,
            "status": "ACTIVE",
            "state": "UNKNOWN",
            "alertedState": "UNKNOWN",
            "useLiveWeather": True,
            "fog": "light",
            "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
            "leg2": {"train": "12418", "date": "2026-12-17", "schedDep": "14:45"},
            "transferStn": "CNB",
            "arrMinOfDay": 840,
            "depMinOfDay": 885,
            "gapMin": 45,
            "mctMin": 20,
            "version": 1,
        }
    )

    class _ClearTrains:
        def clock(self, trip, now_epoch):
            return 60.0, {}

        def fetch(self, train_no, date_str, transfer_stn, now_min, trip, leg="leg1"):
            return {"t_min": 60.0, "delay_min": 5.0, "run_left_min": 120.0, "status": "RUNNING", "source": "spy", "kind": "observed"}

    monkeypatch.setattr(ev, "get_provider", lambda t: _ClearTrains())
    monkeypatch.setattr(ev, "get_corridor_fog", lambda *a, **k: weather_payload)

    res = ev.handler({"tripId": tid}, None)
    stored = trips.get_item(Key={"tripId": tid})["Item"]
    assert stored["effectiveFog"] == expect_fog
    assert stored["weatherIsPartial"] is expect_partial
    assert res["weatherIsPartial"] is expect_partial

    if expect_partial:
        assert expect_reason in stored["uncertaintyReasons"]
        assert stored["uncertaintyLevel"] == "MODERATE"
        assert stored["confidence"] == "MEDIUM"
        assert stored["weatherCoverageWarning"] == weather_payload["coverageWarning"]
    else:
        assert "weather_coverage_partial" not in stored["uncertaintyReasons"]
        assert "weather_forecast_unavailable" not in stored["uncertaintyReasons"]
        assert stored["uncertaintyLevel"] == "LOW"
        assert stored["confidence"] == "HIGH"


def test_partial_weather_alert_and_explainer_include_warning():
    from common.explainer import explain_trip
    from common.messages import render_alert

    trip = {
        "leg1": {"train": "12424"},
        "leg2": {"train": "12418"},
        "transferStn": "CNB",
        "gapMin": 45,
        "mctMin": 20,
        "fog": "clear",
        "effectiveFog": "clear",
        "state": "AT_RISK",
        "lastP": 0.6,
        "mu": 28.0,
        "sigma": 6.0,
        "muConn": 0.0,
        "staleMin": 0.0,
        "weatherIsPartial": True,
        "weatherCoverageWarning": "Partial weather coverage: 2/3 corridor stations matched.",
        "weatherLeg2CoverageWarning": "Route weather notice (leg2): connecting-train inbound route unavailable; evaluated at transfer station only.",
    }
    _, body = render_alert(
        trip, "AT_RISK", 0.6, "escalated to AT_RISK", 28.0, 0.0, [],
        visibility_m=5000.0,
        weather_warning=trip["weatherCoverageWarning"],
        weather_is_partial=True,
    )
    assert "partial coverage" in body.lower()
    assert "2/3 corridor stations matched" in body

    exp = explain_trip(trip, [])
    assert set(exp.keys()) == {"answer", "facts", "engine", "disclaimer"}
    assert any("2/3 corridor stations matched" in f for f in exp["facts"])
    assert any("Connecting-train weather coverage:" in f for f in exp["facts"])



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


def test_evaluator_persists_contradictory_duplicate_across_invocations_and_ignores_exact_dup(wired_app, monkeypatch):
    _, ev, trips, snaps, _, _, _ = wired_app
    tid = "contra-persist"
    trips.put_item(
        {
            "tripId": tid,
            "status": "ACTIVE",
            "state": "UNKNOWN",
            "alertedState": "UNKNOWN",
            "fog": "clear",
            "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
            "leg2": {"train": "12418", "date": "2026-12-17", "schedDep": "14:45"},
            "transferStn": "CNB",
            "arrMinOfDay": 840,
            "depMinOfDay": 885,
            "gapMin": 45,
            "mctMin": 20,
            "version": 1,
        }
    )

    step = {"n": 1}

    class _Prov:
        def clock(self, trip, now_epoch):
            return 60.0 if step["n"] in (1, 2, 3, 4) else 65.0, {}

        def fetch(self, train_no, date_str, transfer_stn, now_min, trip, leg="leg1"):
            if leg == "leg2":
                return {"t_min": 60.0, "delay_min": 0.0, "run_left_min": 120.0, "status": "RUNNING", "source": "spy", "kind": "observed"}
            if step["n"] in (1, 2):
                # Tick 1: 5 min; Tick 2: exact duplicate 5 min at same t_min=60
                return {"t_min": 60.0, "delay_min": 5.0, "run_left_min": 120.0, "status": "RUNNING", "source": "spy", "kind": "observed"}
            if step["n"] == 3:
                # Tick 3: conflicting 45 min at identical t_min=60
                return {"t_min": 60.0, "delay_min": 45.0, "run_left_min": 120.0, "status": "RUNNING", "source": "spy", "kind": "observed"}
            if step["n"] == 4:
                # Tick 4: conflicting lower 10 min arrives later at same t_min=60 (must NOT overwrite 45)
                return {"t_min": 60.0, "delay_min": 10.0, "run_left_min": 120.0, "status": "RUNNING", "source": "spy", "kind": "observed"}
            # Tick 5: no new report (t=65)
            return None

    monkeypatch.setattr(ev, "get_provider", lambda t: _Prov())

    ev.handler({"tripId": tid}, None)
    item1 = trips.get_item(Key={"tripId": tid})["Item"]
    assert len(item1["leg1Reports"]) == 1
    assert "leg1_contradictory_duplicate_reports" not in item1["uncertaintyReasons"]

    # Exact duplicate must not be duplicated or flagged
    step["n"] = 2
    ev.handler({"tripId": tid}, None)
    item2 = trips.get_item(Key={"tripId": tid})["Item"]
    assert len(item2["leg1Reports"]) == 1
    assert "leg1_contradictory_duplicate_reports" not in item2["uncertaintyReasons"]

    # Conflicting higher delay at same t_min=60 must be retained and flagged
    step["n"] = 3
    ev.handler({"tripId": tid}, None)
    item3 = trips.get_item(Key={"tripId": tid})["Item"]
    assert len(item3["leg1Reports"]) == 2
    assert "leg1_contradictory_duplicate_reports" in item3["uncertaintyReasons"]
    assert item3["uncertaintyLevel"] == "HIGH"
    assert item3["confidence"] == "LOW"
    latest_snap3 = [s for s in snaps.items.values() if s["tripId"] == tid][-1]
    assert float(latest_snap3["delayMin"]) == pytest.approx(45.0)

    # Conflicting lower delay arriving later at same t_min=60 must NOT be trusted over conservative 45.0
    step["n"] = 4
    ev.handler({"tripId": tid}, None)
    item4 = trips.get_item(Key={"tripId": tid})["Item"]
    assert len(item4["leg1Reports"]) == 3
    latest_snap4 = [s for s in snaps.items.values() if s["tripId"] == tid][-1]
    assert float(latest_snap4["delayMin"]) == pytest.approx(45.0)

    # Next invocation with no new report preserves contradiction detection
    step["n"] = 5
    ev.handler({"tripId": tid}, None)
    item5 = trips.get_item(Key={"tripId": tid})["Item"]
    assert len(item5["leg1Reports"]) == 3
    assert "leg1_contradictory_duplicate_reports" in item5["uncertaintyReasons"]


def test_evaluator_handles_legacy_trip_without_new_3b1_fields(wired_app, monkeypatch):
    _, ev, trips, _, _, _, _ = wired_app
    tid = "legacy-3b1"
    # Minimal legacy record with no uncertaintyReasons, weatherIsPartial, or anomaly fields
    trips.put_item(
        {
            "tripId": tid,
            "status": "ACTIVE",
            "state": "SAFE",
            "fog": "clear",
            "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
            "leg2": {"train": "12418", "date": "2026-12-17", "schedDep": "14:45"},
            "transferStn": "CNB",
            "gapMin": 45,
            "mctMin": 20,
            "leg1Reports": [{"t_min": 30, "delay_min": 2, "run_left_min": 150}],
            "leg2Reports": [{"t_min": 30, "delay_min": 0, "run_left_min": 150}],
            "version": 1,
        }
    )

    class _Prov:
        def clock(self, trip, now_epoch):
            return 60.0, {}

        def fetch(self, train_no, date_str, transfer_stn, now_min, trip, leg="leg1"):
            return {"t_min": 60.0, "delay_min": 3.0 if leg == "leg1" else 0.0, "run_left_min": 120.0, "status": "RUNNING", "source": "spy", "kind": "observed"}

    monkeypatch.setattr(ev, "get_provider", lambda t: _Prov())
    res = ev.handler({"tripId": tid}, None)
    assert res["state"] == "SAFE"
    assert res["uncertaintyLevel"] == "LOW"


def test_append_report_normalizes_status_and_preserves_short_terminated_conflicts(wired_app):
    _, ev, _, _, _, _, _ = wired_app
    # Legacy None vs "RUNNING" -> deduped
    raw, _ = ev._append_report([{"t_min": 60, "delay_min": 10}], {"t_min": 60, "delay_min": 10, "status": "RUNNING"})
    assert len(raw) == 1
    # Lowercase "running" vs "RUNNING" -> deduped
    raw, _ = ev._append_report([{"t_min": 60, "delay_min": 10, "status": "running"}], {"t_min": 60, "delay_min": 10, "status": "RUNNING"})
    assert len(raw) == 1
    # Case-insensitive terminated_at -> deduped
    raw, _ = ev._append_report(
        [{"t_min": 60, "status": "SHORT_TERMINATED", "delay_min": 10, "terminated_at": "cnb"}],
        {"t_min": 60, "status": "SHORT_TERMINATED", "delay_min": 10, "terminated_at": "CNB"},
    )
    assert len(raw) == 1
    # Different terminated_at (CNB vs AGC) -> BOTH retained
    raw, _ = ev._append_report(
        [{"t_min": 60, "status": "SHORT_TERMINATED", "delay_min": 10, "terminated_at": "CNB"}],
        {"t_min": 60, "status": "SHORT_TERMINATED", "delay_min": 10, "terminated_at": "AGC"},
        leg="leg1",
        transfer_stn="CNB",
    )
    assert len(raw) == 2
    # Different terminated_before_transfer -> BOTH retained
    raw, _ = ev._append_report(
        [{"t_min": 60, "status": "SHORT_TERMINATED", "delay_min": 10, "terminated_before_transfer": False}],
        {"t_min": 60, "status": "SHORT_TERMINATED", "delay_min": 10, "terminated_before_transfer": True},
        leg="leg1",
        transfer_stn="CNB",
    )
    assert len(raw) == 2


def test_append_report_retention_protects_conservative_entries_under_burst(wired_app):
    _, ev, _, _, _, _, _ = wired_app
    from common.fogmode_risk import estimate_train_state

    # leg1: 50 followed by 10 distinct delays 1..10 at t=80 -> 50 and 1 kept, cap <= 10
    raw1 = []
    raw1, _ = ev._append_report(raw1, {"t_min": 80, "delay_min": 50, "status": "RUNNING"}, leg="leg1")
    for d in range(1, 11):
        raw1, _ = ev._append_report(raw1, {"t_min": 80, "delay_min": d, "status": "RUNNING"}, leg="leg1")
    assert len(raw1) <= ev.MAX_STORED_REPORTS
    est1 = estimate_train_state(80, ev._to_reports(raw1), fog="clear", leg="leg1")
    assert est1.last_delay_min == pytest.approx(50.0)
    assert est1.duplicate_conflict_detected is True
    assert est1.sigma_conflict == pytest.approx(0.5 * 49.0)

    # leg1: CANCELLED followed by 10 distinct RUNNING delays 1..10 -> CANCELLED preserved
    raw_c = []
    raw_c, _ = ev._append_report(raw_c, {"t_min": 80, "delay_min": None, "status": "CANCELLED"}, leg="leg1")
    for d in range(1, 11):
        raw_c, _ = ev._append_report(raw_c, {"t_min": 80, "delay_min": d, "status": "RUNNING"}, leg="leg1")
    assert len(raw_c) <= ev.MAX_STORED_REPORTS
    est_c = estimate_train_state(80, ev._to_reports(raw_c), fog="clear", leg="leg1")
    assert est_c.operational_status == "CANCELLED"
    assert est_c.status_conflict_detected is True

    # leg1: disrupting SHORT_TERMINATED(AGC) followed by 10 RUNNING delays -> preserved
    raw_s = []
    raw_s, _ = ev._append_report(
        raw_s, {"t_min": 80, "delay_min": 5, "status": "SHORT_TERMINATED", "terminated_at": "AGC"}, leg="leg1", transfer_stn="CNB"
    )
    for d in range(1, 11):
        raw_s, _ = ev._append_report(raw_s, {"t_min": 80, "delay_min": d, "status": "RUNNING"}, leg="leg1", transfer_stn="CNB")
    assert len(raw_s) <= ev.MAX_STORED_REPORTS
    est_s = estimate_train_state(80, ev._to_reports(raw_s), fog="clear", transfer_stn="CNB", leg="leg1")
    assert est_s.operational_status == "SHORT_TERMINATED"
    assert est_s.terminated_at == "AGC"

    # leg2: 5 followed by 10..20 -> 5 (most conservative min) and 20 kept
    raw2 = []
    raw2, _ = ev._append_report(raw2, {"t_min": 80, "delay_min": 5, "status": "RUNNING"}, leg="leg2")
    for d in range(10, 21):
        raw2, _ = ev._append_report(raw2, {"t_min": 80, "delay_min": d, "status": "RUNNING"}, leg="leg2")
    assert len(raw2) <= ev.MAX_STORED_REPORTS
    est2 = estimate_train_state(80, ev._to_reports(raw2), fog="clear", leg="leg2")
    assert est2.last_delay_min == pytest.approx(5.0)
    assert est2.duplicate_conflict_detected is True


def test_append_report_evicted_late_report_not_flagged_out_of_order(wired_app):
    _, ev, _, _, _, _, _ = wired_app
    base = [{"t_min": t, "delay_min": 10, "status": "RUNNING"} for t in range(10, 110, 10)]
    # Strictly older than entire 10-report window -> immediately evicted, out_of_order=False
    kept_old, ooo_old = ev._append_report(base, {"t_min": 0, "delay_min": 99, "status": "RUNNING"})
    assert [r["t_min"] for r in kept_old] == list(range(10, 110, 10))
    assert ooo_old is False

    # Inside the 10-report window -> retained (t=10 evicted), out_of_order=True
    kept_mid, ooo_mid = ev._append_report(base, {"t_min": 55, "delay_min": 12, "status": "RUNNING"})
    assert 55 in [r["t_min"] for r in kept_mid]
    assert 10 not in [r["t_min"] for r in kept_mid]
    assert ooo_mid is True


def test_evaluator_persists_sigma_conflict_representative_metadata_and_clears_after_three_ticks(wired_app, monkeypatch):
    import math
    from common.fogmode_risk import phi

    _, ev, trips, _, _, _, _ = wired_app
    tid = "meta-clear-3b11"
    trips.put_item(
        {
            "tripId": tid,
            "status": "ACTIVE",
            "state": "UNKNOWN",
            "alertedState": "UNKNOWN",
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

    seq = [
        # (now_min, leg1_rep, leg2_rep)
        (0.0, {"t_min": 0.0, "delay_min": 40.0, "run_left_min": 120.0, "status": "RUNNING", "source": "feed-a", "kind": "observed"},
              {"t_min": 0.0, "delay_min": 0.0, "run_left_min": 120.0, "status": "RUNNING", "source": "feed-a", "kind": "observed"}),
        (0.0, {"t_min": 0.0, "delay_min": 30.0, "run_left_min": 120.0, "status": "RUNNING", "source": "feed-b", "kind": "estimated"}, None),
        (10.0, {"t_min": 10.0, "delay_min": 40.0, "run_left_min": 110.0, "status": "RUNNING", "source": "feed-a", "kind": "observed"},
               {"t_min": 10.0, "delay_min": 0.0, "run_left_min": 110.0, "status": "RUNNING", "source": "feed-a", "kind": "observed"}),
        (20.0, {"t_min": 20.0, "delay_min": 41.0, "run_left_min": 100.0, "status": "RUNNING", "source": "feed-a", "kind": "observed"},
               {"t_min": 20.0, "delay_min": 0.0, "run_left_min": 100.0, "status": "RUNNING", "source": "feed-a", "kind": "observed"}),
        (30.0, {"t_min": 30.0, "delay_min": 42.0, "run_left_min": 90.0, "status": "RUNNING", "source": "feed-a", "kind": "observed"},
               {"t_min": 30.0, "delay_min": 0.0, "run_left_min": 90.0, "status": "RUNNING", "source": "feed-a", "kind": "observed"}),
    ]
    idx = {"i": 0}

    class _Prov:
        def clock(self, trip, now_epoch):
            return seq[idx["i"]][0], {}

        def fetch(self, train_no, date_str, transfer_stn, now_min, trip, leg="leg1"):
            return seq[idx["i"]][1 if leg == "leg1" else 2]

    monkeypatch.setattr(ev, "get_provider", lambda t: _Prov())

    # Tick 0: initial 40
    ev.handler({"tripId": tid}, None)
    # Tick 1: conflicting lower 30 arrives later -> representative stays 40 (feed-a / observed), sigmaConflict=5.0
    idx["i"] = 1
    ev.handler({"tripId": tid}, None)
    item = trips.get_item(Key={"tripId": tid})["Item"]
    assert item["dataSource"] == "feed-a"
    assert item["dataKind"] == "observed"
    assert float(item["sigmaConflict"]) == pytest.approx(5.0)
    assert float(item["sigmaConflictConn"]) == pytest.approx(0.0)
    # Reconstruct baseSd at shortfall >= 0 from persisted sigmaModel, sigmaConflict, sigmaModelConn, mctSd
    s1_clean = math.sqrt(max(0.0, float(item["sigmaModel"]) ** 2 - float(item["sigmaConflict"]) ** 2))
    s2_clean = math.sqrt(max(0.0, float(item["sigmaModelConn"]) ** 2 - float(item["sigmaConflictConn"]) ** 2))
    rebuilt_base_sd = math.sqrt(s1_clean ** 2 + s2_clean ** 2 + float(item["mctSd"]) ** 2)
    assert rebuilt_base_sd == pytest.approx(float(item["baseSd"]), abs=1e-3)
    assert phi(float(item["shortfallMin"]) / float(item["baseSd"])) == pytest.approx(float(item["riskScore"]), abs=1e-3)

    # Ticks 2 & 3 (1 and 2 consistent timestamps after t=0): conflict still active
    for i in (2, 3):
        idx["i"] = i
        ev.handler({"tripId": tid}, None)
        it = trips.get_item(Key={"tripId": tid})["Item"]
        assert "leg1_contradictory_duplicate_reports" in it["uncertaintyReasons"]

    # Tick 4 (3rd consistent timestamp after t=0): conflict clears while old entries remain in history
    idx["i"] = 4
    ev.handler({"tripId": tid}, None)
    it4 = trips.get_item(Key={"tripId": tid})["Item"]
    assert len(it4["leg1Reports"]) == 5  # old conflict entries still stored
    assert "leg1_contradictory_duplicate_reports" not in it4["uncertaintyReasons"]
    assert float(it4["sigmaConflict"]) == pytest.approx(0.0)


def test_evaluator_short_terminated_conflict_transitions_to_disrupted(wired_app, monkeypatch):
    _, ev, trips, _, _, _, _ = wired_app
    tid = "st-conflict-e2e"
    trips.put_item(
        {
            "tripId": tid,
            "status": "ACTIVE",
            "state": "UNKNOWN",
            "alertedState": "UNKNOWN",
            "fog": "clear",
            "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
            "leg2": {"train": "12418", "date": "2026-12-17", "schedDep": "14:45"},
            "transferStn": "CNB",
            "gapMin": 45,
            "mctMin": 20,
            "version": 1,
        }
    )
    step = {"n": 1}

    class _Prov:
        def clock(self, trip, now_epoch):
            return 60.0, {}

        def fetch(self, train_no, date_str, transfer_stn, now_min, trip, leg="leg1"):
            if leg == "leg2":
                return {"t_min": 60.0, "delay_min": 0.0, "run_left_min": 120.0, "status": "RUNNING", "source": "spy", "kind": "observed"}
            if step["n"] == 1:
                return {"t_min": 60.0, "delay_min": 10.0, "run_left_min": 120.0, "status": "SHORT_TERMINATED", "terminated_at": "CNB", "source": "a", "kind": "observed"}
            return {"t_min": 60.0, "delay_min": 10.0, "run_left_min": 120.0, "status": "SHORT_TERMINATED", "terminated_at": "AGC", "source": "b", "kind": "observed"}

    monkeypatch.setattr(ev, "get_provider", lambda t: _Prov())
    ev.handler({"tripId": tid}, None)
    assert trips.get_item(Key={"tripId": tid})["Item"]["state"] != "DISRUPTED"

    step["n"] = 2
    ev.handler({"tripId": tid}, None)
    stored = trips.get_item(Key={"tripId": tid})["Item"]
    assert stored["state"] == "DISRUPTED"
    assert stored["disruptionReason"] == "leg1_short_terminated"
    assert len(stored["leg1Reports"]) == 2
    assert "leg1_status_conflict_reports" in stored["uncertaintyReasons"]
    assert stored["dataSource"] == "b"


def test_tripapi_validates_delay_correlation_and_persists_route_fields(wired_app):
    api, _, trips, _, _, _, _ = wired_app
    base_body = {
        "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
        "leg2": {"train": "12418", "schedDep": "14:45"},
        "transferStn": "CNB",
        "destStn": "PRYJ",
        "fog": "clear",
        "scenario": "normal_journey",
    }
    for bad in (1.5, -1.5, True):
        r_bad = api.handler(_http_event("POST", "/trips", {**base_body, "delayCorrelation": bad}), None)
        assert r_bad["statusCode"] == 400

    ok_body = {
        **base_body,
        "delayCorrelation": 0.4,
        "leg2": {"train": "12418", "schedDep": "14:45", "origin": "cnb", "originatesAtTransfer": True},
    }
    r_ok = api.handler(_http_event("POST", "/trips", ok_body), None)
    assert r_ok["statusCode"] == 201
    tid = json.loads(r_ok["body"])["tripId"]
    stored = trips.get_item(Key={"tripId": tid})["Item"]
    assert float(stored["delayCorrelation"]) == pytest.approx(0.4)
    assert stored["leg2"]["origin"] == "CNB"
    assert stored["leg2"]["originatesAtTransfer"] is True
    assert stored["weatherLeg2RouteSpecific"] is True


def test_evaluator_corrupted_rho_falls_back_and_separates_leg_weather(wired_app, monkeypatch):
    _, ev, trips, _, _, _, _ = wired_app
    tid = "route-wx-rho"
    trips.put_item(
        {
            "tripId": tid,
            "status": "ACTIVE",
            "state": "UNKNOWN",
            "alertedState": "UNKNOWN",
            "useLiveWeather": True,
            "fog": "light",
            "delayCorrelation": Decimal("2.5"),
            "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
            "leg2": {"train": "12418", "date": "2026-12-17", "schedDep": "14:45"},
            "transferStn": "CNB",
            "destStn": "PRYJ",
            "gapMin": 45,
            "mctMin": 20,
            "version": 1,
        }
    )

    class _Prov:
        def clock(self, trip, now_epoch):
            return 60.0, {}

        def fetch(self, train_no, date_str, transfer_stn, now_min, trip, leg="leg1"):
            return {"t_min": 60.0, "delay_min": 5.0, "run_left_min": 120.0, "status": "RUNNING", "source": "spy", "kind": "observed"}

    feeder_wx = {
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
        "coverageWarning": None,
        "source": "open-meteo",
        "kind": "forecast",
    }
    monkeypatch.setattr(ev, "get_provider", lambda t: _Prov())
    monkeypatch.setattr(ev, "get_corridor_fog", lambda *a, **k: feeder_wx)

    ev.handler({"tripId": tid}, None)
    stored = trips.get_item(Key={"tripId": tid})["Item"]
    assert float(stored["rhoUsed"]) == 0.0
    assert "invalid_correlation_fallback" in stored["uncertaintyReasons"]
    assert stored["effectiveFog"] == "dense"
    assert float(stored["visibilityMLeg1"]) == pytest.approx(100.0)
    assert stored["effectiveFogLeg2"] == "clear"
    assert float(stored["visibilityMLeg2"]) == pytest.approx(2000.0)
    assert stored["weatherLeg2RouteSpecific"] is False
    assert stored["weatherLeg2CoverageWarning"] is not None
    assert stored["fogParamSource"] == "visibility_interpolated"
    assert stored["fogParamSourceConn"] == "visibility_interpolated"



