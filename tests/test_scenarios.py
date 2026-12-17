"""Scenario replay and regression tests verifying deterministic end-to-end alert behaviour.

Note: These tests replay synthetic scenarios to verify logical invariants and alert
consistency. They do NOT establish real-world predictive accuracy.
"""
import sys
from pathlib import Path
from typing import List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest

from common.fogmode_risk import (
    DataStatus,
    Report,
    Trip,
    assess_connection,
    should_alert,
)
from common.providers import load_scenario


def replay(scenario_name: str, leg2_override: Optional[List[Report]] = None):
    sc = load_scenario(scenario_name)
    trip = Trip(gap_min=sc["gapMin"], mct_min=sc["mctMin"])
    leg1_all = [
        Report(
            r["t"],
            r.get("delay"),
            r.get("runLeft"),
            status=r.get("status"),
            terminated_at=r.get("terminatedAt"),
            terminated_before_transfer=r.get("terminatedBeforeTransfer"),
        )
        for r in sc["reports"]
    ]
    if leg2_override is not None:
        leg2_all = list(leg2_override)
    else:
        leg2_all = [
            Report(
                r["t"],
                r.get("delay"),
                r.get("runLeft"),
                status=r.get("status"),
                terminated_at=r.get("terminatedAt"),
                terminated_before_transfer=r.get("terminatedBeforeTransfer"),
            )
            for r in sc.get("leg2Reports", [])
        ]

    state, alerted = "UNKNOWN", "UNKNOWN"
    last_p, last_t = None, None
    last_disruption_reason = None
    prev_seen1, prev_seen2 = None, None
    events = []

    for now in range(30, 241, 10):
        r1 = [r for r in leg1_all if r.t_min <= now]
        r2 = [r for r in leg2_all if r.t_min <= now]
        if not r1 and not r2:
            continue

        assessment = assess_connection(
            trip=trip,
            now_min=now,
            leg1_reports=r1,
            leg2_reports=r2,
            fog=sc["fog"],
            prev_state=state,
            prev_seen_leg1=prev_seen1,
            prev_seen_leg2=prev_seen2,
        )
        if not r1 and not assessment.disrupted:
            continue

        status_unknown = (
            assessment.leg1.data_status == DataStatus.UNKNOWN_STATUS.value
            or assessment.leg2.data_status == DataStatus.UNKNOWN_STATUS.value
        )
        alert, why = should_alert(
            alerted_state=alerted,
            new_state=assessment.state,
            p=assessment.risk_score,
            last_alert_p=last_p,
            now_min=now,
            last_alert_t=last_t,
            stale_min=assessment.stale_min,
            eta_left_min=assessment.eta_left_min,
            fresh=assessment.fresh_for_recovery,
            status_unknown=status_unknown,
            disruption_reason=assessment.disruption_reason,
            last_disruption_reason=last_disruption_reason,
            conditional_on_leg2_schedule=assessment.conditional_on_leg2_schedule,
        )
        if alert:
            last_p, last_t, alerted = assessment.risk_score, now, assessment.state
            last_disruption_reason = assessment.disruption_reason if assessment.state == "DISRUPTED" else None
        events.append(
            {
                "now": now,
                "p": assessment.risk_score,
                "score_range": assessment.risk_score_range,
                "state": assessment.state,
                "alert": alert,
                "why": why,
                "stale": assessment.stale_min,
                "stale_leg1": assessment.stale_min_leg1,
                "stale_leg2": assessment.stale_min_leg2,
                "uncertainty": assessment.uncertainty_level,
                "confidence": assessment.confidence,
                "leg1_data_status": assessment.leg1.data_status,
                "leg2_data_status": assessment.leg2.data_status,
                "conditional_leg2": assessment.conditional_on_leg2_schedule,
                "is_calibrated": assessment.is_calibrated_probability,
                "mu": assessment.leg1.mu,
                "sigma": assessment.leg1.sigma,
                "mu_conn": assessment.leg2.mu,
            }
        )
        state = assessment.state
        if assessment.leg1.last_delay_min is not None and assessment.leg1.last_report_t is not None:
            prev_seen1 = assessment.leg1.last_report_t
        if assessment.leg2.last_delay_min is not None and assessment.leg2.last_report_t is not None:
            prev_seen2 = assessment.leg2.last_report_t
    return events


def test_normal_journey_zero_alerts_and_not_confirmed_safe_without_leg2():
    ev = replay("normal_journey")
    assert all(not e["alert"] for e in ev)
    # Conservative policy: missing leg-2 reports prevent claiming confirmed SAFE
    assert all(e["state"] == "UNKNOWN" for e in ev)
    assert all(e["is_calibrated"] is False for e in ev)
    assert all(e["mu_conn"] is None for e in ev)
    assert all(e["leg2_data_status"] == "MISSING" for e in ev)
    assert all(e["conditional_leg2"] is True for e in ev)


def test_normal_journey_with_confirmed_leg2_is_safe():
    leg2_on_time = [Report(t, 0.0, 240 - t) for t in range(30, 211, 30)]
    ev = replay("normal_journey", leg2_override=leg2_on_time)
    assert all(not e["alert"] for e in ev)
    assert all(e["state"] == "SAFE" for e in ev)


def test_feeder_delay_escalates_cleanly():
    ev = replay("feeder_delay")
    alerts = [e for e in ev if e["alert"]]
    assert len(alerts) == 3
    assert alerts[0]["now"] == 60 and alerts[0]["state"] == "AT_RISK"
    assert alerts[1]["now"] == 90 and alerts[1]["state"] == "CRITICAL"
    # Multi-point Theil-Sen smooths t=90's +7 bump (p=0.826 vs prior 2-pt 0.875), so
    # R3 emits one material-increase alert 90 min later when risk reaches 0.990.
    assert alerts[2]["now"] == 180 and alerts[2]["why"] == "risk increased materially"
    assert ev[-1]["state"] == "CRITICAL"


def test_future_fog_suppresses_early_then_escalates():
    ev = replay("future_fog")
    assert ev[0]["now"] == 30 and ev[0]["state"] == "WATCH" and not ev[0]["alert"]
    alerts = [e for e in ev if e["alert"]]
    assert alerts[0]["now"] == 60 and alerts[0]["state"] == "AT_RISK"
    assert alerts[1]["now"] == 90 and alerts[1]["state"] == "CRITICAL"


def test_fog_patch_warns_early_detects_silence_and_keeps_score_invariant_during_silence():
    ev = replay("fog_patch")
    alerts = [e for e in ev if e["alert"]]
    assert 2 <= len(alerts) <= 5
    assert alerts[0]["now"] == 60
    assert alerts[0]["state"] == "AT_RISK"
    # During silence (t=90..150), point risk score stays invariant while sigma & range widen
    by_t = {e["now"]: e for e in ev}
    assert by_t[120]["p"] == pytest.approx(by_t[90]["p"])
    assert by_t[150]["p"] == pytest.approx(by_t[90]["p"])
    assert by_t[150]["sigma"] > by_t[120]["sigma"] > by_t[90]["sigma"]
    assert by_t[150]["score_range"][1] - by_t[150]["score_range"][0] > 0.0
    assert by_t[150]["confidence"] == "LOW"
    assert any("silent" in a["why"] for a in alerts)


def test_both_trains_affected_tracks_leg2_staleness_and_recovers():
    ev = replay("both_trains_affected")
    by_t = {e["now"]: e for e in ev}
    # At t=110, leg1 is 20 min old (reported at 90) while leg2 is 50 min old (reported at 60)
    assert by_t[110]["stale_leg1"] == 20.0
    assert by_t[110]["stale_leg2"] == 50.0
    assert by_t[110]["stale"] == 50.0
    assert by_t[110]["leg2_data_status"] == "STALE"
    # Late in journey, leg-2 delay (~42 min) offsets leg-1 delay (~40 min) so score drops below 0.35
    assert ev[-1]["p"] < 0.35
    assert ev[-1]["state"] == "SAFE"
    assert any(e["why"] == "all clear" for e in ev if e["alert"])


def test_risk_recovery_blocks_all_clear_when_leg2_missing():
    ev = replay("risk_recovery")
    alerts = [e for e in ev if e["alert"]]
    assert any(a["state"] in ("WATCH", "AT_RISK", "CRITICAL") for a in alerts)
    # Never fires confusing falling-risk high-risk alert
    assert not any("materially" in a["why"] for a in alerts)
    # Conservative policy: leg2Reports is empty (MISSING), so all-clear is withheld
    assert not any(a["why"] == "all clear" for a in alerts)


def test_risk_recovery_with_confirmed_leg2_sends_all_clear():
    leg2_on_time = [Report(t, 0.0, 240 - t) for t in range(30, 211, 30)]
    ev = replay("risk_recovery", leg2_override=leg2_on_time)
    alerts = [e for e in ev if e["alert"]]
    assert any(a["state"] in ("WATCH", "AT_RISK", "CRITICAL") for a in alerts)
    assert not any("materially" in a["why"] for a in alerts)
    assert alerts[-1]["why"] == "all clear"
    assert alerts[-1]["state"] == "SAFE"


def test_critical_risk_reaches_critical():
    ev = replay("critical_risk")
    assert any(e["state"] == "CRITICAL" and e["alert"] for e in ev)
