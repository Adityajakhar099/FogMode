"""Scenario replay tests verifying deterministic end-to-end alert behaviour."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from common.fogmode_risk import Report, Trip, estimate_train_delay, next_state, p_miss, should_alert
from common.providers import load_scenario


def replay(scenario_name: str):
    sc = load_scenario(scenario_name)
    trip = Trip(gap_min=sc["gapMin"], mct_min=sc["mctMin"])
    leg1_all = [Report(r["t"], r["delay"], r["runLeft"]) for r in sc["reports"]]
    leg2_all = [Report(r["t"], r["delay"], r["runLeft"]) for r in sc.get("leg2Reports", [])]

    state, alerted = "SAFE", "SAFE"
    last_p, last_t, prev_seen = None, None, -1.0
    events = []

    for now in range(30, 241, 10):
        r1 = [r for r in leg1_all if r.t_min <= now]
        if not r1:
            continue
        mu1, sd1, stale1 = estimate_train_delay(now, r1, sc["fog"])

        r2 = [r for r in leg2_all if r.t_min <= now]
        if r2:
            mu2, sd2, _ = estimate_train_delay(now, r2, sc["fog"])
        else:
            mu2, sd2 = None, 0.0

        p = p_miss(trip, mu1, sd1, mu_conn=mu2, sigma_conn=sd2)
        fresh = r1[-1].t_min > prev_seen
        ns = next_state(state, p, fresh=fresh)
        eta_left = max(0.0, r1[-1].run_left_min - stale1)
        alert, why = should_alert(alerted, ns, p, last_p, now, last_t, stale1, eta_left_min=eta_left)
        if alert:
            last_p, last_t, alerted = p, now, ns
        events.append({"now": now, "p": p, "state": ns, "alert": alert, "why": why, "stale": stale1})
        state, prev_seen = ns, r1[-1].t_min
    return events


def test_normal_journey_zero_alerts():
    ev = replay("normal_journey")
    assert all(not e["alert"] for e in ev)
    assert all(e["state"] == "SAFE" for e in ev)


def test_fog_patch_warns_early_and_detects_silence():
    ev = replay("fog_patch")
    alerts = [e for e in ev if e["alert"]]
    assert 2 <= len(alerts) <= 5
    # First alert at t=60 (100 min before naive delay > 25 at t=160)
    assert alerts[0]["now"] == 60
    assert alerts[0]["state"] == "AT_RISK"
    # Includes a blind-feed alert during the 70-min silence
    assert any("silent" in a["why"] for a in alerts)


def test_both_trains_affected_recovers_when_leg2_delays():
    ev = replay("both_trains_affected")
    # Late in journey, leg-2 delay (~42 min) offsets leg-1 delay (~40 min) so P(miss) drops below 0.35
    assert ev[-1]["p"] < 0.35


def test_risk_recovery_sends_all_clear():
    ev = replay("risk_recovery")
    alerts = [e for e in ev if e["alert"]]
    assert any(a["state"] in ("WATCH", "AT_RISK", "CRITICAL") for a in alerts)
    assert any(a["why"] == "all clear" for a in alerts)


def test_critical_risk_reaches_critical():
    ev = replay("critical_risk")
    assert any(e["state"] == "CRITICAL" and e["alert"] for e in ev)
