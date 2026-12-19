"""Unit tests for recommender, messages, weather fallback, explainer, and all 7 scenarios."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from common.explainer import explain_trip
from common.messages import render_alert
from common.providers import SCENARIO_DIR
from common.recommend import next_services_from_csv
from common.weather import get_corridor_fog, load_stations
from test_scenarios import replay


def test_all_seven_scenarios_exist_and_run():
    expected = {
        "normal_journey",
        "feeder_delay",
        "future_fog",
        "both_trains_affected",
        "fog_patch",
        "critical_risk",
        "risk_recovery",
    }
    found = {p.stem for p in SCENARIO_DIR.glob("*.json")}
    assert expected.issubset(found)
    for name in expected:
        ev = replay(name)
        assert len(ev) > 0


def test_feeder_delay_and_future_fog_trigger_warnings():
    assert any(e["alert"] for e in replay("feeder_delay"))
    assert any(e["alert"] for e in replay("future_fog"))


def test_next_services_csv_filters_by_eta_and_excludes_leg2():
    # ETA 14:40 (880 min) + MCT 20 min = 900 min (15:00)
    opts = next_services_from_csv("CNB", eta_min_of_day=880, mct_min=20, exclude_train="12802", k=3)
    assert len(opts) == 3
    assert all(o["train"] != "12802" for o in opts)
    assert all(o["depMin"] >= 900 for o in opts)
    assert opts[0]["waitMin"] == opts[0]["depMin"] - 880


def test_weather_offline_fallback_and_stations():
    stations = load_stations()
    assert "CNB" in stations and "NDLS" in stations
    res = get_corridor_fog("CNB", fallback_fog="dense", enable_live=False)
    assert res["fogCategory"] == "dense"
    assert res["kind"] == "estimated"


def test_alert_renderer_and_explainer_grounded():
    trip = {
        "leg1": {"train": "12424"},
        "leg2": {"train": "12418"},
        "transferStn": "CNB",
        "gapMin": 45,
        "mctMin": 20,
        "fog": "dense",
        "effectiveFog": "dense",
        "state": "AT_RISK",
        "lastP": 0.74,
        "mu": 32.0,
        "sigma": 10.0,
        "muConn": 0.0,
        "staleMin": 50.0,
        "dataSource": "simulator:fog_patch",
        "dataKind": "simulated",
        "lastAlertWhy": "feed silent - running blind",
    }
    opts = next_services_from_csv("CNB", eta_min_of_day=880, mct_min=20, k=3)
    subj, body = render_alert(trip, "AT_RISK", 0.74, "feed silent - running blind", 32.0, 50.0, opts, visibility_m=180)
    assert "74%" in subj
    assert "silent for 45+" in body
    assert "180 m" in body
    assert "Advisory only" in body

    exp = explain_trip(trip, opts, question="Why is my connection risky?")
    assert "74%" in exp["answer"]
    assert "50 min" in exp["answer"]
    assert exp["engine"] == "deterministic-grounded"

    exp_next = explain_trip(trip, opts, question="What are my next trains?")
    assert opts[0]["name"] in exp_next["answer"]


def test_alert_renderer_and_explainer_disrupted_and_missing_values():
    trip = {
        "leg1": {"train": "12424"},
        "leg2": {"train": "12418"},
        "transferStn": "CNB",
        "gapMin": 45,
        "mctMin": 20,
        "fog": "dense",
        "effectiveFog": "dense",
        "state": "DISRUPTED",
        "lastP": None,
        "riskScore": None,
        "mu": None,
        "sigma": None,
        "muConn": None,
        "staleMin": 5.0,
        "leg1DataStatus": "DISRUPTED",
        "disruptionReason": "leg1_cancelled",
        "dataSource": "http-provider",
        "dataKind": "observed",
    }
    subj, body = render_alert(
        trip, "DISRUPTED", None, "disrupted: leg1_cancelled", None, 5.0, [], disruption_reason="leg1_cancelled"
    )
    assert "DISRUPTED" in subj
    assert "cancelled" in body.lower()

    exp = explain_trip(trip, [], question="Why is my connection disrupted?")
    assert "DISRUPTED" in exp["answer"]
    assert "0 min" not in exp["answer"]

    exp_next = explain_trip(trip, [], question="What are my next trains?")
    assert "withheld" in exp_next["answer"].lower()


def test_alert_renderer_notes_missing_leg2_conditional():
    trip = {
        "leg1": {"train": "12424"},
        "leg2": {"train": "12418"},
        "transferStn": "CNB",
        "gapMin": 45,
        "mctMin": 20,
        "fog": "light",
    }
    _, body = render_alert(
        trip,
        "AT_RISK",
        0.65,
        "escalated to AT_RISK",
        30.0,
        0.0,
        [],
        mu_conn=None,
        conditional_on_leg2_schedule=True,
        uncertainty_level="MODERATE",
    )
    assert "conditional on scheduled departure" in body.lower()
    assert "uncalibrated" in body.lower()


def _load_lambda_module(monkeypatch, module_name: str):
    """Import evaluator.app or tripapi.app with boto3/botocore stubbed (no AWS access)."""
    import importlib
    import types
    from unittest.mock import MagicMock

    class _FakeClientError(Exception):
        def __init__(self, code="Error"):
            super().__init__(code)
            self.response = {"Error": {"Code": code}}

    fake_boto3 = types.ModuleType("boto3")
    fake_ddb = MagicMock()
    tables = {}

    def _table(name):
        if name not in tables:
            tables[name] = MagicMock()
            tables[name].query.return_value = {"Items": []}
        return tables[name]

    fake_ddb.Table.side_effect = _table
    fake_boto3.resource = MagicMock(return_value=fake_ddb)
    fake_boto3.client = MagicMock(side_effect=lambda svc: MagicMock(name=svc))

    fake_botocore = types.ModuleType("botocore")
    fake_exc = types.ModuleType("botocore.exceptions")
    fake_exc.ClientError = _FakeClientError
    fake_botocore.exceptions = fake_exc

    fake_cond = types.ModuleType("boto3.dynamodb.conditions")
    fake_cond.Key = MagicMock()
    fake_ddb_pkg = types.ModuleType("boto3.dynamodb")
    fake_ddb_pkg.conditions = fake_cond

    monkeypatch.setitem(sys.modules, "boto3", fake_boto3)
    monkeypatch.setitem(sys.modules, "boto3.dynamodb", fake_ddb_pkg)
    monkeypatch.setitem(sys.modules, "boto3.dynamodb.conditions", fake_cond)
    monkeypatch.setitem(sys.modules, "botocore", fake_botocore)
    monkeypatch.setitem(sys.modules, "botocore.exceptions", fake_exc)

    monkeypatch.setenv("TRIPS_TABLE", "trips")
    monkeypatch.setenv("SNAPSHOTS_TABLE", "snaps")
    monkeypatch.setenv("TIMETABLE_TABLE", "timetable")
    monkeypatch.setenv("ALERT_TOPIC_ARN", "arn:aws:sns:ap-south-1:000000000000:fog")
    monkeypatch.setenv("EVALUATOR_ARN", "arn:aws:lambda:ap-south-1:000000000000:function:eval")
    monkeypatch.setenv("SCHEDULER_ROLE_ARN", "arn:aws:iam::000000000000:role/sched")

    sys.modules.pop(module_name, None)
    return importlib.import_module(module_name)


def test_evaluator_handler_cancellation_and_stale_leg2(monkeypatch):
    from unittest.mock import MagicMock

    ev_mod = _load_lambda_module(monkeypatch, "evaluator.app")

    # 1. Leg 1 cancelled -> DISRUPTED, lastP=None, mu=None, no onward options from CNB
    trip_item = {
        "tripId": "t1",
        "status": "ACTIVE",
        "state": "SAFE",
        "alertedState": "SAFE",
        "leg1": {"train": "12424", "date": "2026-12-17", "schedArr": "14:00"},
        "leg2": {"train": "12418", "schedDep": "14:45"},
        "transferStn": "CNB",
        "arrMinOfDay": 840,
        "gapMin": 45,
        "mctMin": 20,
        "fog": "dense",
        "version": 1,
    }
    ev_mod.TRIPS.get_item.return_value = {"Item": trip_item}
    fake_prov = MagicMock()
    fake_prov.clock.return_value = (60.0, {})
    fake_prov.fetch.side_effect = [
        {"t_min": 60.0, "delay_min": None, "run_left_min": None, "status": "CANCELLED", "source": "test", "kind": "observed"},
        {"t_min": 60.0, "delay_min": 0.0, "run_left_min": 120.0, "status": "RUNNING", "source": "test", "kind": "observed"},
    ]
    monkeypatch.setattr(ev_mod, "get_provider", lambda t: fake_prov)

    res = ev_mod.handler({"tripId": "t1"}, None)
    assert res["state"] == "DISRUPTED"
    assert res["disruptionReason"] == "leg1_cancelled"
    assert res["p"] is None
    assert res["alert"] is True
    assert ev_mod.TIMETABLE.query.call_count == 0  # withheld because leg 1 cancelled

    # 2. Fresh leg 1 + stale leg 2 -> combined staleMin=60, recovery blocked
    trip_item2 = {
        **trip_item,
        "tripId": "t2",
        "state": "CRITICAL",
        "alertedState": "CRITICAL",
        "lastAlertP": 0.9,
        "lastAlertMin": 60,
        "lastSeenMin": 60,
        "lastSeenMinLeg2": 60,
        "leg1Reports": [{"t_min": 60.0, "delay_min": 40.0, "run_left_min": 180.0, "status": "RUNNING"}],
        "leg2Reports": [{"t_min": 60.0, "delay_min": 0.0, "run_left_min": 180.0, "status": "RUNNING"}],
    }
    ev_mod.TRIPS.get_item.return_value = {"Item": trip_item2}
    fake_prov2 = MagicMock()
    fake_prov2.clock.return_value = (120.0, {})
    fake_prov2.fetch.side_effect = [
        {"t_min": 120.0, "delay_min": 0.0, "run_left_min": 120.0, "status": "RUNNING", "source": "test", "kind": "observed"},
        None,  # leg 2 silent
    ]
    monkeypatch.setattr(ev_mod, "get_provider", lambda t: fake_prov2)

    res2 = ev_mod.handler({"tripId": "t2"}, None)
    assert res2["staleMin"] == 60.0
    assert res2["state"] == "CRITICAL"  # recovery blocked because leg 2 is stale

    # 3. Missing leg 2 -> muConn stored as None (not 0.0)
    trip_item3 = {**trip_item, "tripId": "t3"}
    ev_mod.TRIPS.get_item.return_value = {"Item": trip_item3}
    fake_prov3 = MagicMock()
    fake_prov3.clock.return_value = (30.0, {})
    fake_prov3.fetch.side_effect = [
        {"t_min": 30.0, "delay_min": 5.0, "run_left_min": 150.0, "status": "RUNNING", "source": "test", "kind": "observed"},
        None,
    ]
    monkeypatch.setattr(ev_mod, "get_provider", lambda t: fake_prov3)

    ev_mod.handler({"tripId": "t3"}, None)
    snap_item = ev_mod.SNAPS.put_item.call_args.kwargs["Item"]
    assert snap_item["muConn"] is None
    assert snap_item["leg2DataStatus"] == "MISSING"
    assert snap_item["isCalibratedProbability"] is False


def test_tripapi_initializes_unknown_and_missing_honestly(monkeypatch):
    from unittest.mock import MagicMock

    api_mod = _load_lambda_module(monkeypatch, "tripapi.app")
    api_mod.lam.invoke.return_value = {"Payload": MagicMock(read=lambda: b'{"state":"SAFE"}')}

    resp = api_mod._create_trip({"leg1": {"schedArr": "14:00"}, "leg2": {"schedDep": "14:45"}})
    assert resp["statusCode"] == 201
    created = api_mod.TRIPS.put_item.call_args.kwargs["Item"]
    assert created["muConn"] is None
    assert created["mu"] is None
    assert created["lastP"] is None
    assert created["leg1Status"] == "UNKNOWN"
    assert created["leg2DataStatus"] == "MISSING"
    assert created["isCalibratedProbability"] is False

    # _lookup_options safely returns [] when mu is None or leg 1 is disrupted
    assert api_mod._lookup_options(created) == []


def test_formal_gmail_alert_structure_and_notification_counter():
    trip = {
        "leg1": {"train": "12424", "boardingStn": "NDLS", "schedArr": "14:00", "date": "2026-12-19"},
        "leg2": {"train": "12418", "schedDep": "14:45"},
        "transferStn": "CNB",
        "destStn": "PRYJ",
        "gapMin": 45,
        "mctMin": 20,
        "fog": "dense",
        "effectiveFog": "dense",
        "historicalContext": {
            "leg1": {"available": True, "matchLevel": "route_stop", "count": 42, "medianMin": 18.0, "p90Min": 55.0}
        },
    }
    opts = next_services_from_csv("CNB", eta_min_of_day=880, mct_min=20, k=3)
    subj, body = render_alert(
        trip,
        "CRITICAL",
        0.88,
        "escalated to CRITICAL",
        42.0,
        4.0,
        opts,
        mu_conn=5.0,
        visibility_m=150,
        alert_number=2,
        max_alerts=6,
    )
    assert "88%" in subj
    assert "FOGMODE" in body
    assert "Railway Connection Protection Advisory" in body
    assert "Notification 2 of 6 | Interchange: CNB" in body
    assert "JOURNEY OVERVIEW" in body
    assert "CONNECTION RISK ASSESSMENT" in body
    assert "TRAIN STATUS" in body
    assert "TRANSFER ANALYSIS" in body
    assert "RECOMMENDED ACTION" in body
    assert "IMPORTANT INFORMATION" in body
    assert "Journey Date: 2026-12-19" in body
    assert "estimated arrival ~14:42" in body
    assert "uncalibrated heuristic risk indicator, not a verified probability" in body
    assert "High probability" not in body
    assert "====" not in body
    assert "----" not in body


