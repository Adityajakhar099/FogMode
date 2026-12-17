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
