"""Phase 6E.4 — End-to-end passenger workflow tests using controlled test data and mocked external services."""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import MagicMock

from tests.test_integration import _http_event, wired_app  # noqa: F401


class _ScriptedProvider:
    """Deterministic multi-leg provider for E2E workflow tests."""

    def __init__(self, ticks: List[Dict[str, Optional[Dict[str, Any]]]]):
        self.ticks = ticks
        self.idx = 0

    def clock(self, trip: Dict[str, Any], now_epoch: float) -> Tuple[float, Dict[str, Any]]:
        step = min(self.idx, len(self.ticks) - 1)
        return float(step * 15), {"simNowMin": float(step * 15)}

    def fetch(
        self,
        train_no: str,
        date: str,
        station: str,
        now_min: float,
        trip: Dict[str, Any],
        leg: str = "leg1",
    ) -> Optional[Dict[str, Any]]:
        step = min(self.idx, len(self.ticks) - 1)
        table = self.ticks[step]
        return table.get(f"{train_no}@{station}") or table.get(train_no)


def test_e2e_full_passenger_journey_lifecycle_with_alerts_explain_hotels_and_delete(
    wired_app, monkeypatch, capsys  # noqa: F811
):
    api, _, _, _, _, sns_mock, sched_mock = wired_app
    from common import hotels as hotels_mod

    fake_jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJhbGljZSJ9.signaturepart12345"
    auth_headers = {"Authorization": f"Bearer {fake_jwt}"}

    # Cognito GetUser verifies alice's email for SNS alerts
    api.cognito_idp.get_user.return_value = {
        "UserAttributes": [
            {"Name": "email", "Value": "alice@example.com"},
            {"Name": "email_verified", "Value": "true"},
        ]
    }
    sns_paginator = MagicMock()
    sns_paginator.paginate.return_value = [{"Subscriptions": []}]
    sns_mock.get_paginator.return_value = sns_paginator

    # 1. Public health & scenario discovery
    assert api.handler(_http_event("GET", "/health", auth=False), None)["statusCode"] == 200
    scen = json.loads(api.handler(_http_event("GET", "/scenarios", auth=False), None)["body"])
    assert any(s["name"] == "fog_patch" for s in scen["scenarios"])

    # 2. Empty initial journey list
    assert json.loads(api.handler(_http_event("GET", "/trips", user_id="alice"), None)["body"])["trips"] == []

    # 3. Create fog_patch journey with SNS email
    create_resp = api.handler(
        _http_event(
            "POST",
            "/trips",
            {
                "email": "alice@example.com",
                "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
                "leg2": {"train": "12418", "schedDep": "14:45"},
                "transferStn": "CNB",
                "destStn": "PRYJ",
                "fog": "dense",
                "scenario": "fog_patch",
            },
            user_id="alice",
            headers=auth_headers,
        ),
        None,
    )
    assert create_resp["statusCode"] == 201
    created = json.loads(create_resp["body"])
    tid = created["tripId"]
    assert created["subscriptionStatus"] == "pending_confirmation"
    assert sched_mock.create_schedule.called

    # 4. List trips: alice sees 1, bob sees 0
    assert len(json.loads(api.handler(_http_event("GET", "/trips", user_id="alice"), None)["body"])["trips"]) == 1
    assert len(json.loads(api.handler(_http_event("GET", "/trips", user_id="bob"), None)["body"])["trips"]) == 0

    # 5. Advance ticks until simulation produces an escalation alert
    for _ in range(18):
        tr = api.handler(_http_event("POST", f"/trips/{tid}/tick", path_params={"id": tid}, user_id="alice"), None)
        assert tr["statusCode"] == 200
        if json.loads(tr["body"]).get("stopped"):
            break

    detail = json.loads(api.handler(_http_event("GET", f"/trips/{tid}", path_params={"id": tid}, user_id="alice"), None)["body"])
    assert len(detail["snapshots"]) >= 2
    assert len(detail["alerts"]) >= 1
    assert sns_mock.publish.called
    assert "recommendations" in detail

    # 6. Ask Fog Mode explainer
    for q in ("Why this risk?", "Next trains?"):
        er = api.handler(
            _http_event("POST", f"/trips/{tid}/explain", {"question": q}, path_params={"id": tid}, user_id="alice"),
            None,
        )
        assert er["statusCode"] == 200
        assert json.loads(er["body"]).get("answer")

    # 7. Discover nearby hotels at interchange
    monkeypatch.setattr(
        hotels_mod,
        "find_nearby_hotels",
        lambda stn, lat, lon, **kw: {
            "station": stn,
            "status": "OK",
            "hotels": [{"id": "n10", "name": "Kanpur Rest House", "category": "hotel", "distanceM": 420}],
            "disclaimer": "Locations only. Live room availability, prices and booking status are not verified.",
            "attribution": "© OpenStreetMap contributors",
        },
    )
    hr = api.handler(
        _http_event("GET", "/hotels/CNB", path_params={"station": "CNB"}, query_params={"tripId": tid}, user_id="alice"),
        None,
    )
    assert hr["statusCode"] == 200
    hb = json.loads(hr["body"])
    assert hb["hotels"][0]["name"] == "Kanpur Rest House"
    assert "not verified" in hb["disclaimer"].lower()

    # 8. Delete owned journey
    dr = api.handler(_http_event("DELETE", f"/trips/{tid}", path_params={"id": tid}, user_id="alice"), None)
    assert dr["statusCode"] == 200
    assert json.loads(dr["body"])["status"] == "ENDED"
    assert sched_mock.delete_schedule.called
    listed = json.loads(api.handler(_http_event("GET", "/trips", user_id="alice"), None)["body"])["trips"]
    assert listed[0]["status"] == "ENDED"

    # 9. Verify stdout telemetry is valid JSON, contains EMF metrics, and never leaks email or JWT
    out = capsys.readouterr().out
    assert "alice@example.com" not in out
    assert fake_jwt not in out
    parsed = [json.loads(line) for line in out.splitlines() if line.strip()]
    emf = [x for x in parsed if "_aws" in x]
    assert any("TripCreateSuccess" in x for x in emf)
    assert any("EvaluationSuccess" in x for x in emf)


def test_e2e_multileg_platform_change_and_transfer_isolation(wired_app, monkeypatch):  # noqa: F811
    api, ev, *_ = wired_app
    # Tick 0: baseline live platforms; Tick 1: leg 3 departure at PRYJ moves PF 4 -> PF 7
    live_meta = {"status": "RUNNING", "source": "railradar-live", "kind": "observed"}
    prov = _ScriptedProvider(
        [
            {
                "12424@CNB": {"t_min": 0.0, "delay_min": 5.0, "run_left_min": 90.0, "platform": "2", **live_meta},
                "12418@CNB": {"t_min": 0.0, "delay_min": 0.0, "run_left_min": 110.0, "platform": "5", **live_meta},
                "12418@PRYJ": {"t_min": 0.0, "delay_min": 0.0, "run_left_min": 120.0, "platform": "1", **live_meta},
                "12302@PRYJ": {"t_min": 0.0, "delay_min": 0.0, "run_left_min": 140.0, "platform": "4", **live_meta},
            },
            {
                "12424@CNB": {"t_min": 15.0, "delay_min": 5.0, "run_left_min": 75.0, "platform": "2", **live_meta},
                "12418@CNB": {"t_min": 15.0, "delay_min": 0.0, "run_left_min": 95.0, "platform": "5", **live_meta},
                "12418@PRYJ": {"t_min": 15.0, "delay_min": 0.0, "run_left_min": 105.0, "platform": "1", **live_meta},
                "12302@PRYJ": {"t_min": 15.0, "delay_min": 0.0, "run_left_min": 125.0, "platform": "7", **live_meta},
            },
        ]
    )
    monkeypatch.setattr(ev, "get_provider", lambda _t: prov)

    body = {
        "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
        "leg2": {"train": "12418", "schedDep": "14:45", "schedArr": "17:00", "destStn": "PRYJ"},
        "transferStn": "CNB",
        "destStn": "PRYJ",
        "legs": [
            {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
            {"train": "12418", "schedDep": "14:45", "schedArr": "17:00", "destStn": "PRYJ"},
            {"train": "12302", "schedDep": "17:45", "destStn": "PNBE"},
        ],
        "transfers": [
            {"station": "CNB", "destStn": "PRYJ"},
            {"station": "PRYJ", "destStn": "PNBE", "schedArr": "17:00", "schedDep": "17:45"},
        ],
        "provider": "http",
        "useLiveWeather": False,
    }
    tid = json.loads(api.handler(_http_event("POST", "/trips", body), None)["body"])["tripId"]

    # Baseline tick: no confirmed platform changes yet
    d0 = json.loads(api.handler(_http_event("GET", f"/trips/{tid}", path_params={"id": tid}), None)["body"])
    assert d0["trip"].get("platformChanges") in (None, [])

    # Tick 1: PF 4 -> PF 7 detected on transfer 1 departing leg (leg3)
    prov.idx = 1
    tick_res = api.handler(_http_event("POST", f"/trips/{tid}/tick", path_params={"id": tid}), None)
    assert tick_res["statusCode"] == 200
    d1 = json.loads(api.handler(_http_event("GET", f"/trips/{tid}", path_params={"id": tid}, query_params={"transferIndex": "1"}), None)["body"])
    changes = d1["trip"].get("platformChanges") or json.loads(tick_res["body"]).get("platformChanges") or []
    assert any(c.get("leg") == "leg3" and str(c.get("from")) == "4" and str(c.get("to")) == "7" for c in changes)
    assert d1["selectedTransferIndex"] == 1


def test_e2e_unavailable_and_nodata_never_claims_safe(wired_app, monkeypatch, capsys):  # noqa: F811
    api, ev, *_ = wired_app
    prov = _ScriptedProvider([{}])  # Returns None for every train
    monkeypatch.setattr(ev, "get_provider", lambda _t: prov)

    capsys.readouterr()
    r = api.handler(
        _http_event(
            "POST",
            "/trips",
            {
                "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
                "leg2": {"train": "12418", "schedDep": "14:45"},
                "transferStn": "CNB",
                "destStn": "PRYJ",
                "provider": "http",
                "useLiveWeather": False,
            },
        ),
        None,
    )
    assert r["statusCode"] == 201
    created = json.loads(r["body"])
    assert created["initial"]["noData"] is True
    assert created["initial"]["state"] == "UNKNOWN"

    detail = json.loads(api.handler(_http_event("GET", f"/trips/{created['tripId']}", path_params={"id": created["tripId"]}), None)["body"])
    assert detail["trip"]["state"] == "UNKNOWN"
    assert detail["trip"]["state"] != "SAFE"

    emf = [json.loads(l) for l in capsys.readouterr().out.splitlines() if l.strip() and '"_aws"' in l]
    assert sum(x.get("EvaluationNoData", 0) for x in emf) >= 1
    assert sum(x.get("ProviderDataUnavailable", 0) for x in emf if x.get("Provider") == "http") >= 2


def test_e2e_cancelled_connecting_train_produces_disrupted_and_alert(wired_app, monkeypatch):  # noqa: F811
    api, ev, _, _, _, sns_mock, _ = wired_app
    prov = _ScriptedProvider(
        [
            {
                "12424@CNB": {"t_min": 0.0, "delay_min": 0.0, "run_left_min": 120.0, "status": "RUNNING"},
                "12418@CNB": {"t_min": 0.0, "delay_min": None, "run_left_min": 120.0, "status": "CANCELLED"},
            }
        ]
    )
    monkeypatch.setattr(ev, "get_provider", lambda _t: prov)

    r = api.handler(
        _http_event(
            "POST",
            "/trips",
            {
                "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
                "leg2": {"train": "12418", "schedDep": "14:45"},
                "transferStn": "CNB",
                "destStn": "PRYJ",
                "provider": "http",
                "useLiveWeather": False,
            },
        ),
        None,
    )
    assert r["statusCode"] == 201
    tid = json.loads(r["body"])["tripId"]
    detail = json.loads(api.handler(_http_event("GET", f"/trips/{tid}", path_params={"id": tid}), None)["body"])
    assert detail["trip"]["state"] == "DISRUPTED"
    assert detail["trip"]["disrupted"] is True
    assert sns_mock.publish.called
