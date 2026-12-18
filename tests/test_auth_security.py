"""Phase 6B authentication, ownership isolation, SNS protection, and RailRadar safeguard tests."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from test_integration import _http_event, wired_app  # noqa: F401, E402


def _create_sample_trip(api, user_id: str = "user-a", email: str | None = None, claim_email: str | None = None, headers=None):
    body = {
        "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
        "leg2": {"train": "12418", "schedDep": "14:45"},
        "transferStn": "CNB",
        "destStn": "PRYJ",
        "fog": "clear",
        "scenario": "normal_journey",
    }
    if email is not None:
        body["email"] = email
    return api.handler(
        _http_event("POST", "/trips", body, user_id=user_id, email=claim_email, headers=headers),
        None,
    )


def test_public_routes_accessible_without_auth(wired_app):
    api, *_ = wired_app
    h = api.handler(_http_event("GET", "/health", auth=False), None)
    assert h["statusCode"] == 200
    assert json.loads(h["body"]) == {"ok": True, "service": "fogmode"}

    s = api.handler(_http_event("GET", "/scenarios", auth=False), None)
    assert s["statusCode"] == 200
    assert "scenarios" in json.loads(s["body"])


@pytest.mark.parametrize(
    "method,path,params,raw_body",
    [
        ("GET", "/trips", {}, None),
        ("POST", "/trips", {}, '{"scenario":"normal_journey"}'),
        ("POST", "/trips", {}, "{not-json"),
        ("GET", "/trips/abc", {"id": "abc"}, None),
        ("PATCH", "/trips/abc", {"id": "abc"}, '{"fog":"dense"}'),
        ("DELETE", "/trips/abc", {"id": "abc"}, None),
        ("POST", "/trips/abc/tick", {"id": "abc"}, None),
        ("POST", "/trips/abc/explain", {"id": "abc"}, '{"question":"hi"}'),
        ("GET", "/weather/CNB", {"station": "CNB"}, None),
        ("GET", "/railradar/train/12424", {"number": "12424"}, None),
    ],
)
def test_protected_routes_return_401_when_unauthenticated(wired_app, method, path, params, raw_body):
    api, *_ = wired_app
    ev = {
        "requestContext": {"http": {"method": method}},
        "rawPath": path,
        "pathParameters": params,
        "body": raw_body,
    }
    resp = api.handler(ev, None)
    assert resp["statusCode"] == 401
    assert "Unauthorized" in json.loads(resp["body"])["error"]


def test_trip_creation_assigns_full_uuid_and_owner_and_isolates_other_users(wired_app):
    api, _, trips, _, _, _, _ = wired_app
    res_a = _create_sample_trip(api, user_id="user-a")
    assert res_a["statusCode"] == 201
    tid = json.loads(res_a["body"])["tripId"]
    assert re.fullmatch(r"[0-9a-f]{32}", tid)
    assert trips.get_item(Key={"tripId": tid})["Item"]["userId"] == "user-a"

    api.lam.invoke.reset_mock()

    # user-b cannot GET, PATCH, DELETE, tick, or explain user-a's trip
    assert api.handler(_http_event("GET", f"/trips/{tid}", path_params={"id": tid}, user_id="user-b"), None)["statusCode"] == 403
    assert api.handler(_http_event("PATCH", f"/trips/{tid}", {"fog": "dense"}, path_params={"id": tid}, user_id="user-b"), None)["statusCode"] == 403
    assert api.handler(_http_event("DELETE", f"/trips/{tid}", path_params={"id": tid}, user_id="user-b"), None)["statusCode"] == 403
    assert api.handler(_http_event("POST", f"/trips/{tid}/tick", path_params={"id": tid}, user_id="user-b"), None)["statusCode"] == 403
    assert api.handler(_http_event("POST", f"/trips/{tid}/explain", {"question": "status?"}, path_params={"id": tid}, user_id="user-b"), None)["statusCode"] == 403

    # Evaluator was never invoked and trip state was never modified by user-b
    api.lam.invoke.assert_not_called()
    stored = trips.get_item(Key={"tripId": tid})["Item"]
    assert stored["fog"] == "clear"
    assert stored["status"] == "ACTIVE"

    # user-a can still access, patch, and delete their own trip
    assert api.handler(_http_event("GET", f"/trips/{tid}", path_params={"id": tid}, user_id="user-a"), None)["statusCode"] == 200
    assert api.handler(_http_event("PATCH", f"/trips/{tid}", {"fog": "dense"}, path_params={"id": tid}, user_id="user-a"), None)["statusCode"] == 200
    assert api.handler(_http_event("DELETE", f"/trips/{tid}", path_params={"id": tid}, user_id="user-a"), None)["statusCode"] == 200
    assert trips.get_item(Key={"tripId": tid})["Item"]["status"] == "ENDED"


def test_list_trips_isolates_users_and_sorts_newest_first(wired_app):
    api, _, trips, _, _, _, _ = wired_app
    trips.put_item({"tripId": "a1", "userId": "user-a", "status": "ACTIVE", "originEpoch": 100})
    trips.put_item({"tripId": "a2", "userId": "user-a", "status": "ENDED", "originEpoch": 300})
    trips.put_item({"tripId": "b1", "userId": "user-b", "status": "ACTIVE", "originEpoch": 500})

    res_a = api.handler(_http_event("GET", "/trips", user_id="user-a"), None)
    assert res_a["statusCode"] == 200
    ids_a = [t["tripId"] for t in json.loads(res_a["body"])["trips"]]
    assert ids_a == ["a2", "a1"]

    res_b = api.handler(_http_event("GET", "/trips", user_id="user-b"), None)
    assert res_b["statusCode"] == 200
    ids_b = [t["tripId"] for t in json.loads(res_b["body"])["trips"]]
    assert ids_b == ["b1"]


def test_legacy_trip_without_userid_is_blocked_when_auth_required(wired_app, monkeypatch):
    api, _, trips, _, _, _, _ = wired_app
    trips.put_item({
        "tripId": "legacy-no-owner",
        "status": "ACTIVE",
        "state": "UNKNOWN",
        "fog": "clear",
        "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
        "leg2": {"train": "12418", "date": "2026-12-17", "schedDep": "14:45"},
        "transferStn": "CNB",
        "arrMinOfDay": 840,
        "gapMin": 45,
        "mctMin": 20,
    })
    assert api.handler(_http_event("GET", "/trips/legacy-no-owner", path_params={"id": "legacy-no-owner"}, user_id="user-a"), None)["statusCode"] == 403
    assert api.handler(_http_event("DELETE", "/trips/legacy-no-owner", path_params={"id": "legacy-no-owner"}, user_id="user-a"), None)["statusCode"] == 403

    monkeypatch.setenv("AUTH_REQUIRED", "false")
    assert api.handler(_http_event("GET", "/trips/legacy-no-owner", path_params={"id": "legacy-no-owner"}, auth=False), None)["statusCode"] == 200


def test_active_trip_quota_and_pagination(wired_app, monkeypatch):
    api, _, trips, _, _, _, _ = wired_app
    monkeypatch.setenv("MAX_ACTIVE_TRIPS_PER_USER", "5")
    created_ids = []
    for _ in range(5):
        r = _create_sample_trip(api, user_id="user-quota")
        assert r["statusCode"] == 201
        created_ids.append(json.loads(r["body"])["tripId"])

    r6 = _create_sample_trip(api, user_id="user-quota")
    assert r6["statusCode"] == 429

    # Ending one trip frees a slot
    assert api.handler(_http_event("DELETE", f"/trips/{created_ids[0]}", path_params={"id": created_ids[0]}, user_id="user-quota"), None)["statusCode"] == 200
    assert _create_sample_trip(api, user_id="user-quota")["statusCode"] == 201

    # Paginated query: 50 ended trips on page 1 + 5 active trips on page 2 must still hit 429
    orig_trips = api.TRIPS
    page1 = [{"tripId": f"e{i}", "userId": "user-paged", "status": "ENDED"} for i in range(50)]
    page2 = [{"tripId": f"a{i}", "userId": "user-paged", "status": "ACTIVE"} for i in range(5)]

    class _PagedTrips:
        def query(self, **kwargs):
            if kwargs.get("ExclusiveStartKey") is None:
                return {"Items": page1, "LastEvaluatedKey": {"tripId": "e49"}}
            return {"Items": page2}

        def put_item(self, **kwargs):
            return orig_trips.put_item(**kwargs)

    monkeypatch.setattr(api, "TRIPS", _PagedTrips())
    assert _create_sample_trip(api, user_id="user-paged")["statusCode"] == 429


def test_sns_email_mismatch_and_cognito_get_user_verification(wired_app, monkeypatch):
    api, *_ = wired_app

    # Claim email present -> mismatch rejected with 403
    bad = _create_sample_trip(api, user_id="user-a", email="victim@example.com", claim_email="alice@example.com")
    assert bad["statusCode"] == 403

    # Claim email present -> match allowed (case-insensitive)
    ok = _create_sample_trip(api, user_id="user-a", email="Alice@Example.com", claim_email="alice@example.com")
    assert ok["statusCode"] == 201

    # Access token without `email` claim + COGNITO_USER_POOL_ID configured -> verify via Cognito GetUser
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "ap-south-1_TestPool")

    # 1. Missing bearer header -> 403
    no_hdr = _create_sample_trip(api, user_id="user-b", email="bob@example.com", claim_email=None)
    assert no_hdr["statusCode"] == 403

    # 2. Mismatched verified email -> 403
    api.cognito_idp.get_user.return_value = {
        "UserAttributes": [{"Name": "email", "Value": "bob@example.com"}, {"Name": "email_verified", "Value": "true"}]
    }
    mismatch = _create_sample_trip(
        api, user_id="user-b", email="victim@example.com", claim_email=None, headers={"Authorization": "Bearer tok-123"}
    )
    assert mismatch["statusCode"] == 403

    # 3. Unverified email -> 403
    api.cognito_idp.get_user.return_value = {
        "UserAttributes": [{"Name": "email", "Value": "bob@example.com"}, {"Name": "email_verified", "Value": "false"}]
    }
    unverified = _create_sample_trip(
        api, user_id="user-b", email="bob@example.com", claim_email=None, headers={"Authorization": "Bearer tok-123"}
    )
    assert unverified["statusCode"] == 403

    # 4. Matching verified email -> 201
    api.cognito_idp.get_user.return_value = {
        "UserAttributes": [{"Name": "email", "Value": "bob@example.com"}, {"Name": "email_verified", "Value": "true"}]
    }
    matched = _create_sample_trip(
        api, user_id="user-b", email="bob@example.com", claim_email=None, headers={"Authorization": "Bearer tok-123"}
    )
    assert matched["statusCode"] == 201


def test_sns_per_email_trip_cap_returns_limit_reached(wired_app, monkeypatch):
    api, _, trips, _, _, sns_mock, _ = wired_app
    monkeypatch.setenv("MAX_SNS_TRIPS_PER_EMAIL", "5")
    for tid in ("t1", "t2", "t3", "t4", "t5"):
        trips.put_item({"tripId": tid, "email": "alice@example.com", "status": "ACTIVE"})
    paginator = MagicMock()
    paginator.paginate.return_value = [
        {
            "Subscriptions": [
                {
                    "Protocol": "email",
                    "Endpoint": "alice@example.com",
                    "SubscriptionArn": "arn:aws:sns:ap-south-1:000000000000:fog:sub-1",
                }
            ]
        }
    ]
    sns_mock.get_paginator.return_value = paginator
    sns_mock.get_subscription_attributes.return_value = {
        "Attributes": {"FilterPolicy": json.dumps({"tripId": ["t1", "t2", "t3", "t4", "t5"]})}
    }

    status = api._ensure_email_subscription("alice@example.com", "t6")
    assert status == "limit_reached"
    sns_mock.set_subscription_attributes.assert_not_called()


def test_sns_prunes_stale_ended_trips_before_enforcing_cap(wired_app, monkeypatch):
    api, _, trips, _, _, sns_mock, _ = wired_app
    monkeypatch.setenv("MAX_SNS_TRIPS_PER_EMAIL", "5")
    # Only t1 is still ACTIVE; t2 is ENDED and t3..t5 no longer exist in DynamoDB
    trips.put_item({"tripId": "t1", "email": "alice@example.com", "status": "ACTIVE"})
    trips.put_item({"tripId": "t2", "email": "alice@example.com", "status": "ENDED"})
    state = _mock_sns_filter(sns_mock, "alice@example.com", ["t1", "t2", "t3", "t4", "t5"])

    status = api._ensure_email_subscription("alice@example.com", "t6")
    assert status == "active"
    assert json.loads(state["policy"]) == {"tripId": ["t1", "t6"]}


def test_railradar_train_validation_and_rate_limit(wired_app, monkeypatch):
    api, *_ = wired_app
    import common.railradar as rr

    monkeypatch.setattr(rr, "fetch_train_schedule", lambda tno: {"number": tno, "halts": []})

    for bad_tno in ("", "12", "../etc", "12345678901", "124 24"):
        r = api.handler(
            _http_event("GET", f"/railradar/train/{bad_tno}", path_params={"number": bad_tno}, user_id="user-a"),
            None,
        )
        assert r["statusCode"] == 400

    for _ in range(api.MAX_RAILRADAR_REQ_PER_MIN):
        r = api.handler(
            _http_event("GET", "/railradar/train/12424", path_params={"number": "12424"}, user_id="user-a"),
            None,
        )
        assert r["statusCode"] == 200

    blocked = api.handler(
        _http_event("GET", "/railradar/train/12424", path_params={"number": "12424"}, user_id="user-a"),
        None,
    )
    assert blocked["statusCode"] == 429

    # Different user is not throttled by user-a
    other = api.handler(
        _http_event("GET", "/railradar/train/12424", path_params={"number": "12424"}, user_id="user-b"),
        None,
    )
    assert other["statusCode"] == 200


def test_500_error_does_not_leak_tokens_or_secrets(wired_app, monkeypatch, capsys):
    api, *_ = wired_app
    monkeypatch.setattr(api, "_list_trips", MagicMock(side_effect=RuntimeError("Bearer super-secret-jwt-value")))
    resp = api.handler(
        _http_event("GET", "/trips", user_id="user-a", headers={"Authorization": "Bearer super-secret-jwt-value"}),
        None,
    )
    assert resp["statusCode"] == 500
    assert "super-secret-jwt-value" not in resp["body"]
    captured = capsys.readouterr().out
    assert "super-secret-jwt-value" not in captured
    assert '"errType": "RuntimeError"' in captured


def test_template_yaml_contains_phase_6b_auth_and_gsi_resources():
    tpl = (Path(__file__).resolve().parents[1] / "template.yaml").read_text(encoding="utf-8")
    for required in (
        "FogModeUserPool:",
        "Type: AWS::Cognito::UserPool",
        "FogModeUserPoolClient:",
        "Type: AWS::Cognito::UserPoolClient",
        "GenerateSecret: false",
        "PreventUserExistenceErrors: ENABLED",
        "- authorization",
        "IndexName: UserIdIndex",
        "AUTH_REQUIRED: 'false'",
        "COGNITO_USER_POOL_ID: !Ref FogModeUserPool",
        "MAX_ACTIVE_TRIPS_PER_USER: '5'",
        "MAX_SNS_TRIPS_PER_EMAIL: '5'",
        "ListTrips:",
        "CognitoUserPoolId:",
        "CognitoUserPoolClientId:",
        "CognitoRegion:",
        "EnableTokenRevocation: true",
        "StreamSpecification:",
        "StreamViewType: OLD_IMAGE",
        "SnsCleanupFunction:",
        "Handler: cleanup.app.handler",
        "ReportBatchItemFailures",
        "anything-but",
        "RATELIMIT#",
        "SnsCleanupLogGroup:",
    ):
        assert required in tpl, f"Missing expected template.yaml entry: {required}"
    # EvaluatorFunction, TripApiFunction, and SnsCleanupFunction have SNS FilterPolicy permissions
    assert tpl.count("sns:SetSubscriptionAttributes") == 3


def _mock_sns_filter(sns_mock, email: str, initial_ids: list[str]):
    state = {"policy": json.dumps({"tripId": initial_ids})}
    paginator = MagicMock()
    paginator.paginate.return_value = [
        {
            "Subscriptions": [
                {
                    "Protocol": "email",
                    "Endpoint": email,
                    "SubscriptionArn": "arn:aws:sns:ap-south-1:000000000000:fog:sub-1",
                }
            ]
        }
    ]
    sns_mock.get_paginator.return_value = paginator
    sns_mock.get_subscription_attributes.side_effect = lambda **kw: {"Attributes": {"FilterPolicy": state["policy"]}}

    def _set_attr(**kw):
        state["policy"] = kw["AttributeValue"]
        return {}

    sns_mock.set_subscription_attributes.side_effect = _set_attr
    return state


def test_sns_filter_policy_cleanup_on_delete_preserves_other_trips_and_uses_sentinel(wired_app):
    api, _, trips, _, _, sns_mock, _ = wired_app
    from common.sns_filters import EMPTY_FILTER_SENTINEL

    state = _mock_sns_filter(sns_mock, "alice@example.com", ["t1", "t2"])
    trips.put_item({"tripId": "t1", "userId": "user-a", "email": "alice@example.com", "status": "ACTIVE"})
    trips.put_item({"tripId": "t2", "userId": "user-a", "email": "alice@example.com", "status": "ACTIVE"})

    # Deleting t1 keeps t2 intact
    r1 = api.handler(_http_event("DELETE", "/trips/t1", path_params={"id": "t1"}, user_id="user-a"), None)
    assert r1["statusCode"] == 200
    assert json.loads(state["policy"]) == {"tripId": ["t2"]}

    # Deleting last trip t2 writes __none__ sentinel (never [] or {})
    r2 = api.handler(_http_event("DELETE", "/trips/t2", path_params={"id": "t2"}, user_id="user-a"), None)
    assert r2["statusCode"] == 200
    assert json.loads(state["policy"]) == {"tripId": [EMPTY_FILTER_SENTINEL]}

    # Re-subscribing after __none__ replaces sentinel and does not count __none__ against cap=1
    status = api._ensure_email_subscription("alice@example.com", "t3")
    assert status == "active"
    assert json.loads(state["policy"]) == {"tripId": ["t3"]}


def test_evaluator_prunes_sns_filter_policy_when_simulation_ends(wired_app, monkeypatch):
    _, ev, trips, _, _, sns_mock, _ = wired_app
    from common.sns_filters import EMPTY_FILTER_SENTINEL

    state = _mock_sns_filter(sns_mock, "alice@example.com", ["sim-done", "sim-other"])
    trips.put_item(
        {
            "tripId": "sim-done",
            "userId": "user-a",
            "email": "alice@example.com",
            "status": "ACTIVE",
            "state": "UNKNOWN",
            "fog": "clear",
            "provider": "sim",
            "scenario": "normal_journey",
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

    class _DoneProvider:
        def clock(self, trip, now_epoch):
            return 400.0, {"simCursor": 99}  # >= 340 triggers finished_sim

        def fetch(self, train_no, d, stn, now_min, trip, leg="leg1"):
            return {"t_min": 400, "delay_min": 5, "run_left_min": 0, "status": "RUNNING", "source": "sim", "kind": "simulated"}

    monkeypatch.setattr(ev, "get_provider", lambda t: _DoneProvider())
    ev.handler({"tripId": "sim-done"}, None)
    assert trips.get_item(Key={"tripId": "sim-done"})["Item"]["status"] == "ENDED"
    assert json.loads(state["policy"]) == {"tripId": ["sim-other"]}

    # Also test ending last trip via helper directly uses sentinel
    state["policy"] = json.dumps({"tripId": ["sim-done"]})
    trips.items["sim-done"]["status"] = "ACTIVE"
    ev.handler({"tripId": "sim-done"}, None)
    assert json.loads(state["policy"]) == {"tripId": [EMPTY_FILTER_SENTINEL]}


def test_create_trip_and_get_trip_enforce_railradar_guards(wired_app, monkeypatch):
    api, _, trips, _, _, _, _ = wired_app
    from decimal import Decimal
    import common.railradar as rr

    sched_mock = MagicMock(return_value={"number": "12424", "halts": []})
    between_mock = MagicMock(return_value=[])
    monkeypatch.setattr(rr, "fetch_train_schedule", sched_mock)
    monkeypatch.setattr(rr, "recommend_trains_between", between_mock)

    # 1. Invalid train number rejected with 400 BEFORE calling RailRadar
    bad = api.handler(
        _http_event(
            "POST",
            "/trips",
            {
                "provider": "railradar",
                "leg1": {"train": "../bad", "date": "2026-12-17", "schedArr": "14:00"},
                "leg2": {"train": "12418", "schedDep": "14:45"},
                "transferStn": "CNB",
                "destStn": "PRYJ",
            },
            user_id="user-rr",
        ),
        None,
    )
    assert bad["statusCode"] == 400
    sched_mock.assert_not_called()

    # 2. Over active-trip quota rejected with 429 BEFORE calling RailRadar
    monkeypatch.setenv("MAX_ACTIVE_TRIPS_PER_USER", "1")
    trips.put_item({"tripId": "existing-1", "userId": "user-rr", "status": "ACTIVE"})
    over_quota = api.handler(
        _http_event(
            "POST",
            "/trips",
            {
                "provider": "railradar",
                "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
                "leg2": {"train": "12418", "schedDep": "14:45"},
                "transferStn": "CNB",
                "destStn": "PRYJ",
            },
            user_id="user-rr",
        ),
        None,
    )
    assert over_quota["statusCode"] == 429
    sched_mock.assert_not_called()

    # 3. Rate limit exhausted -> POST /trips returns 429 without calling RailRadar
    monkeypatch.setenv("MAX_ACTIVE_TRIPS_PER_USER", "10")
    monkeypatch.setattr(api, "_check_railradar_rate_limit", lambda uid: False)
    limited = api.handler(
        _http_event(
            "POST",
            "/trips",
            {
                "provider": "railradar",
                "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
                "leg2": {"train": "12418", "schedDep": "14:45"},
                "transferStn": "CNB",
                "destStn": "PRYJ",
            },
            user_id="user-rr",
        ),
        None,
    )
    assert limited["statusCode"] == 429
    sched_mock.assert_not_called()

    # 4. GET /trips/{id} when rate-limited falls back gracefully with warning (HTTP 200)
    trips.put_item(
        {
            "tripId": "rr-trip-1",
            "userId": "user-rr",
            "status": "ACTIVE",
            "state": "WATCH",
            "provider": "railradar",
            "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
            "leg2": {"train": "12418", "date": "2026-12-17", "schedDep": "14:45"},
            "transferStn": "CNB",
            "destStn": "PRYJ",
            "arrMinOfDay": 840,
            "mctMin": 20,
            "mu": Decimal("25.0"),
            "sigma": Decimal("8.0"),
        }
    )
    get_res = api.handler(_http_event("GET", "/trips/rr-trip-1", path_params={"id": "rr-trip-1"}, user_id="user-rr"), None)
    assert get_res["statusCode"] == 200
    between_mock.assert_not_called()
    warnings = json.loads(get_res["body"])["recommendations"]["warnings"]
    assert any("rate-limited" in w.lower() for w in warnings)


def test_weather_rejects_invalid_station_code(wired_app):
    api, *_ = wired_app
    for bad_stn in ("", "A", "../etc", "STATIONTOOLONG123"):
        r = api.handler(_http_event("GET", f"/weather/{bad_stn}", path_params={"station": bad_stn}, user_id="user-a"), None)
        assert r["statusCode"] == 400


def test_railradar_rate_limit_is_atomic_under_concurrent_requests_and_expires(wired_app, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from botocore.exceptions import ClientError

    api, _, trips, _, _, _, _ = wired_app
    fixed_ts = 1_700_000_040.0  # epoch_min = 28333334
    epoch_min = int(fixed_ts // 60)

    # 40 concurrent calls from different simulated Lambda containers sharing one DynamoDB table
    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(lambda _: api._check_railradar_rate_limit("user-conc", now_s=fixed_ts), range(40)))
    assert sum(1 for r in results if r) == api.MAX_RAILRADAR_REQ_PER_MIN
    assert sum(1 for r in results if not r) == 40 - api.MAX_RAILRADAR_REQ_PER_MIN

    # Stored row omits userId (excluded from sparse UserIdIndex), sets TTL, and is hidden from /trips & /trips/{id}
    rl_key = api._rate_limit_key("user-conc", epoch_min)
    assert rl_key.startswith("RATELIMIT#railradar#")
    row = trips.get_item(Key={"tripId": rl_key})["Item"]
    assert "userId" not in row
    assert row["count"] == api.MAX_RAILRADAR_REQ_PER_MIN
    assert row["expiresAt"] == (epoch_min + 2) * 60
    assert row["recordKind"] == "rate_limit"

    listed = json.loads(api.handler(_http_event("GET", "/trips", user_id="user-conc"), None)["body"])["trips"]
    assert all(not t["tripId"].startswith("RATELIMIT#") for t in listed)

    for method in ("GET", "PATCH", "DELETE"):
        probe = api.handler(_http_event(method, f"/trips/{rl_key}", {"fog": "dense"} if method == "PATCH" else None, path_params={"id": rl_key}, user_id="user-conc"), None)
        assert probe["statusCode"] == 404

    # Next minute bucket starts fresh (counter expiry)
    assert api._check_railradar_rate_limit("user-conc", now_s=fixed_ts + 60.0) is True

    # Delimiter collision sanitization: user_id with '#' cannot collide
    assert api._rate_limit_key("a#1", 100) != api._rate_limit_key("a", 100)
    assert "#" not in api._rate_limit_key("a#1", 100).split("#")[2]

    # Non-conditional DynamoDB error fails closed
    def _boom(**kwargs):
        raise ClientError({"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "throttled"}}, "UpdateItem")

    monkeypatch.setattr(trips, "update_item", _boom)
    assert api._check_railradar_rate_limit("user-conc", now_s=fixed_ts + 120.0) is False


def test_sns_cleanup_stream_handler_multiple_active_expired_repeated_and_partial_failure(monkeypatch, capsys):
    import importlib
    from botocore.exceptions import ClientError
    from common.sns_filters import EMPTY_FILTER_SENTINEL

    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-south-1")
    monkeypatch.setenv("ALERT_TOPIC_ARN", "arn:aws:sns:ap-south-1:000000000000:fog")
    sys.modules.pop("cleanup.app", None)
    cleanup = importlib.import_module("cleanup.app")

    sns_mock = MagicMock()
    cleanup.sns = sns_mock
    state = _mock_sns_filter(sns_mock, "alice@example.com", ["t1", "t2", "t3"])

    def _rec(event_name, trip_id, email=None, seq="1", record_kind=None):
        old_img = {"tripId": {"S": trip_id}}
        if email is not None:
            old_img["email"] = {"S": email}
        if record_kind is not None:
            old_img["recordKind"] = {"S": record_kind}
        return {"eventName": event_name, "dynamodb": {"SequenceNumber": seq, "OldImage": old_img}}

    # Batch with ignored events (INSERT, MODIFY, RATELIMIT#, no email) + two expired trips t1, t2 (t3 stays active)
    event = {
        "Records": [
            _rec("INSERT", "t9", "alice@example.com", seq="1"),
            _rec("MODIFY", "t9", "alice@example.com", seq="2"),
            _rec("REMOVE", "RATELIMIT#railradar#u1#100", "alice@example.com", seq="3", record_kind="rate_limit"),
            _rec("REMOVE", "t-no-email", None, seq="4"),
            _rec("REMOVE", "t1", "alice@example.com", seq="5"),
            _rec("REMOVE", "t2", "alice@example.com", seq="6"),
        ]
    }
    res = cleanup.handler(event, None)
    assert res == {"batchItemFailures": []}
    assert json.loads(state["policy"]) == {"tripId": ["t3"]}
    assert sns_mock.set_subscription_attributes.call_count == 2

    # Repeated/replayed cleanup of t1 is strictly idempotent (zero extra writes)
    sns_mock.set_subscription_attributes.reset_mock()
    res_replay = cleanup.handler({"Records": [_rec("REMOVE", "t1", "alice@example.com", seq="5")]}, None)
    assert res_replay == {"batchItemFailures": []}
    sns_mock.set_subscription_attributes.assert_not_called()
    assert json.loads(state["policy"]) == {"tripId": ["t3"]}

    # Expiring the last remaining trip t3 writes __none__ sentinel (never [] or {})
    res_last = cleanup.handler({"Records": [_rec("REMOVE", "t3", "alice@example.com", seq="7")]}, None)
    assert res_last == {"batchItemFailures": []}
    assert json.loads(state["policy"]) == {"tripId": [EMPTY_FILTER_SENTINEL]}

    # Logs must never contain the raw email address
    out = capsys.readouterr().out
    assert "alice@example.com" not in out

    # Partial batch failure: transient SNS error returns itemIdentifier for retry without aborting batch
    def _flaky_remove(_sns, _topic, email, trip_id):
        return "error" if trip_id == "t-fail" else "removed"

    monkeypatch.setattr(cleanup, "remove_trip_from_email_subscription", _flaky_remove)
    res_partial = cleanup.handler(
        {
            "Records": [
                _rec("REMOVE", "t-ok", "alice@example.com", seq="10"),
                _rec("REMOVE", "t-fail", "alice@example.com", seq="11"),
            ]
        },
        None,
    )
    assert res_partial == {"batchItemFailures": [{"itemIdentifier": "11"}]}
