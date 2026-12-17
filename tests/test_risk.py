"""Unit tests for the Fog Mode risk prediction engine, alert policy, and providers."""
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest

from common.fogmode_risk import (
    CONSISTENT_CLEAR_COUNT,
    FOG_PRESETS,
    STATUS_CONFLICT_MIN_SIGMA_MIN,
    ConfidenceLevel,
    DataStatus,
    Report,
    TrainStatus,
    Trip,
    UncertaintyLevel,
    assess_connection,
    cautious_eta_delay,
    classify_visibility_m,
    estimate_arrival_delay,
    estimate_train_delay,
    estimate_train_state,
    interpolate_fog_params,
    next_state,
    normalize_train_status,
    p_miss,
    should_alert,
)
from common.providers import HttpProvider, SimulatorProvider


# ---------------------------------------------------------------------------
# Baseline / backward-compatible math tests
# ---------------------------------------------------------------------------


def test_exact_buffer_no_uncertainty_is_half():
    trip = Trip(gap_min=45, mct_min=20, mct_sd_frac=0.0)
    assert p_miss(trip, mu_feeder=25.0, sigma_feeder=0.0) == pytest.approx(0.5)


def test_delay_far_below_and_above_buffer():
    trip = Trip(gap_min=45, mct_min=20)
    assert p_miss(trip, mu_feeder=2.0, sigma_feeder=5.0) < 0.05
    assert p_miss(trip, mu_feeder=55.0, sigma_feeder=5.0) > 0.95


def test_two_train_connecting_delay_reduces_score():
    trip = Trip(gap_min=45, mct_min=20)
    p_fixed_leg2 = p_miss(trip, mu_feeder=35.0, sigma_feeder=8.0)
    p_delayed_leg2 = p_miss(trip, mu_feeder=35.0, sigma_feeder=8.0, mu_conn=25.0, sigma_conn=6.0)
    assert p_fixed_leg2 > 0.75
    assert p_delayed_leg2 < 0.25


def test_cautious_eta_delay():
    assert cautious_eta_delay(30.0, 10.0) == pytest.approx(38.416, rel=1e-3)


def test_estimate_arrival_delay_wrapper():
    rep = [Report(t_min=60, delay_min=15, run_left_min=120)]
    mu, sd = estimate_arrival_delay(60, rep, fog="dense")
    assert mu > 15.0
    assert sd > 0.0


def test_visibility_classification():
    assert classify_visibility_m(1500) == "clear"
    assert classify_visibility_m(700) == "light"
    assert classify_visibility_m(300) == "moderate"
    assert classify_visibility_m(120) == "dense"
    assert classify_visibility_m(None) == "light"


def test_score_explicitly_marked_uncalibrated():
    trip = Trip(gap_min=45, mct_min=20)
    r1 = [Report(30, 10, 150)]
    r2 = [Report(30, 0, 150)]
    res = assess_connection(trip, 30, r1, r2, fog="clear")
    assert res.is_calibrated_probability is False
    assert res.risk_score_kind == "uncalibrated_heuristic_score"


# ---------------------------------------------------------------------------
# Issue 1: Cancellation, short-termination, and unknown operational status
# ---------------------------------------------------------------------------


def test_first_train_cancelled_is_disrupted_not_delayed():
    trip = Trip(gap_min=45, mct_min=20)
    r1 = [Report(30, 10, 150), Report(60, status=TrainStatus.CANCELLED)]
    r2 = [Report(60, 0, 120)]
    res = assess_connection(trip, 60, r1, r2, fog="dense")
    assert res.state == "DISRUPTED"
    assert res.disrupted is True
    assert res.disruption_reason == "leg1_cancelled"
    assert res.risk_score is None
    assert res.leg1.mu is None
    assert res.leg1.sigma is None
    assert res.leg1.operational_status == "CANCELLED"
    assert res.leg1.data_status == DataStatus.DISRUPTED.value


def test_second_train_cancelled_is_disrupted_not_delayed():
    trip = Trip(gap_min=45, mct_min=20)
    r1 = [Report(60, 5, 120)]
    r2 = [Report(60, status="CANCELLED")]
    res = assess_connection(trip, 60, r1, r2, fog="clear")
    assert res.state == "DISRUPTED"
    assert res.disrupted is True
    assert res.disruption_reason == "leg2_cancelled"
    assert res.risk_score is None
    assert res.leg2.mu is None
    assert res.leg1.mu is not None  # leg 1 still running normally


def test_both_trains_cancelled():
    trip = Trip(gap_min=45, mct_min=20)
    res = assess_connection(
        trip, 60, [Report(60, status="CANCELLED")], [Report(60, status="CANCELLED")]
    )
    assert res.state == "DISRUPTED"
    assert res.disruption_reason == "both_trains_cancelled"


def test_first_train_short_terminated_before_transfer():
    trip = Trip(gap_min=45, mct_min=20, transfer_stn="CNB")
    r1 = [Report(60, status="SHORT_TERMINATED", terminated_at="ETW", terminated_before_transfer=True)]
    res = assess_connection(trip, 60, r1, [Report(60, 0, 120)])
    assert res.state == "DISRUPTED"
    assert res.disruption_reason == "leg1_short_terminated"
    assert res.risk_score is None
    assert res.leg1.terminated_at == "ETW"


def test_first_train_short_terminated_unspecified_defaults_to_disrupted():
    trip = Trip(gap_min=45, mct_min=20, transfer_stn="CNB")
    r1 = [Report(60, status="SHORT_TERMINATED", terminated_at="ETW")]
    res = assess_connection(trip, 60, r1, [Report(60, 0, 120)])
    assert res.state == "DISRUPTED"
    assert res.disruption_reason == "leg1_short_terminated"


def test_first_train_short_terminated_at_transfer_still_reaches_interchange():
    trip = Trip(gap_min=45, mct_min=20, transfer_stn="CNB")
    r1 = [Report(60, delay_min=5, run_left_min=120, status="SHORT_TERMINATED", terminated_at="CNB")]
    res = assess_connection(trip, 60, r1, [Report(60, 0, 120)], fog="clear")
    assert res.disrupted is False
    assert res.state == "SAFE"
    assert res.risk_score is not None


def test_first_train_short_terminated_after_transfer_flag_false():
    trip = Trip(gap_min=45, mct_min=20, transfer_stn="CNB")
    r1 = [
        Report(
            60,
            delay_min=5,
            run_left_min=120,
            status="SHORT_TERMINATED",
            terminated_at="PRYJ",
            terminated_before_transfer=False,
        )
    ]
    res = assess_connection(trip, 60, r1, [Report(60, 0, 120)], fog="clear")
    assert res.disrupted is False
    assert res.state == "SAFE"


def test_unknown_operational_status_leg1_preserves_state_and_marks_insufficient():
    trip = Trip(gap_min=45, mct_min=20)
    r1 = [Report(30, 30, 150), Report(60, status="UNKNOWN")]
    res = assess_connection(trip, 60, r1, [Report(60, 0, 120)], prev_state="AT_RISK", prev_seen_leg1=30)
    assert res.disrupted is False
    assert res.state == "AT_RISK"  # does not downgrade to SAFE or falsely claim DISRUPTED
    assert res.risk_score is None
    assert res.leg1.data_status == DataStatus.UNKNOWN_STATUS.value
    assert res.uncertainty_level == UncertaintyLevel.INSUFFICIENT_DATA.value
    assert res.confidence == ConfidenceLevel.UNAVAILABLE.value
    assert "leg1_status_unknown" in res.uncertainty_reasons


def test_unknown_operational_status_leg2_blocks_recovery_and_marks_high_uncertainty():
    trip = Trip(gap_min=45, mct_min=20)
    r1 = [Report(60, 0, 120)]
    r2 = [Report(60, status="UNKNOWN")]
    res = assess_connection(trip, 60, r1, r2, prev_state="AT_RISK", prev_seen_leg1=30, prev_seen_leg2=30)
    assert res.disrupted is False
    assert res.state == "AT_RISK"  # blocked from stepping down
    assert res.fresh_for_recovery is False
    assert res.leg2.data_status == DataStatus.UNKNOWN_STATUS.value
    assert res.leg2.mu is None
    assert res.uncertainty_level == UncertaintyLevel.HIGH.value
    assert "leg2_status_unknown" in res.uncertainty_reasons


def test_estimate_train_delay_rejects_cancelled_unknown_and_missing():
    with pytest.raises(ValueError):
        estimate_train_delay(60, [])
    with pytest.raises(ValueError):
        estimate_train_delay(60, [Report(60, status="CANCELLED")])
    with pytest.raises(ValueError):
        estimate_train_delay(60, [Report(60, status="UNKNOWN")])
    with pytest.raises(ValueError):
        estimate_train_delay(60, [Report(60, delay_min=None, status="RUNNING")])


def test_normalize_train_status_variants():
    assert normalize_train_status("canceled") == "CANCELLED"
    assert normalize_train_status("short-terminated") == "SHORT_TERMINATED"
    assert normalize_train_status("on_time") == "RUNNING"
    assert normalize_train_status("diverted_weird") == "UNKNOWN"
    assert normalize_train_status(None, has_delay=True) == "RUNNING"
    assert normalize_train_status(None, has_delay=False) == "UNKNOWN"


# ---------------------------------------------------------------------------
# Issue 2: Missing train data vs confirmed on-time vs stale vs unknown
# ---------------------------------------------------------------------------


def test_distinguishes_confirmed_on_time_missing_stale_unknown_and_delayed():
    on_time = estimate_train_state(60, [Report(60, 0.0, 120)], fog="clear")
    assert on_time.data_status == DataStatus.CONFIRMED_ON_TIME.value
    assert on_time.mu == pytest.approx(0.0)

    delayed = estimate_train_state(60, [Report(60, 12.0, 120)], fog="clear")
    assert delayed.data_status == DataStatus.CONFIRMED_DELAYED.value
    assert delayed.mu == pytest.approx(12.0)

    stale = estimate_train_state(120, [Report(60, 0.0, 120)], fog="clear")
    assert stale.data_status == DataStatus.STALE.value
    assert stale.is_stale is True

    missing_empty = estimate_train_state(60, [], fog="clear")
    assert missing_empty.data_status == DataStatus.MISSING.value
    assert missing_empty.mu is None
    assert missing_empty.sigma is None

    missing_delay = estimate_train_state(60, [Report(60, None, 120, status="RUNNING")], fog="clear")
    assert missing_delay.data_status == DataStatus.MISSING.value
    assert missing_delay.mu is None

    unknown = estimate_train_state(60, [Report(60, status="UNKNOWN")], fog="clear")
    assert unknown.data_status == DataStatus.UNKNOWN_STATUS.value
    assert unknown.mu is None


def test_missing_leg2_is_not_silently_zero_and_differs_from_confirmed_on_time():
    trip = Trip(gap_min=45, mct_min=20)
    r1 = [Report(60, 10, 120)]

    res_missing = assess_connection(trip, 60, r1, [], fog="clear")
    res_on_time = assess_connection(trip, 60, r1, [Report(60, 0.0, 120)], fog="clear")

    assert res_missing.leg2.mu is None
    assert res_missing.leg2.data_status == DataStatus.MISSING.value
    assert res_missing.conditional_on_leg2_schedule is True
    assert res_missing.data_sufficient is False
    assert "leg2_data_missing" in res_missing.uncertainty_reasons
    assert res_missing.uncertainty_level == UncertaintyLevel.MODERATE.value
    assert res_missing.confidence == ConfidenceLevel.MEDIUM.value

    assert res_on_time.leg2.mu == pytest.approx(0.0)
    assert res_on_time.leg2.data_status == DataStatus.CONFIRMED_ON_TIME.value
    assert res_on_time.conditional_on_leg2_schedule is False
    assert res_on_time.data_sufficient is True
    assert res_on_time.uncertainty_level == UncertaintyLevel.LOW.value
    assert res_on_time.confidence == ConfidenceLevel.HIGH.value


def test_missing_run_left_does_not_invent_horizon():
    est = estimate_train_state(60, [Report(60, 15.0, None, status="RUNNING")], fog="dense")
    assert est.run_left_missing is True
    assert est.run_left_min is None
    assert est.mu == pytest.approx(15.0)  # no ungrounded drift extrapolation
    assert est.sigma_model == pytest.approx(FOG_PRESETS["dense"]["s0"])


# ---------------------------------------------------------------------------
# Issue 3: Stale data calculations
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fog", list(FOG_PRESETS.keys()))
def test_uncertainty_is_strictly_monotonic_with_staleness(fog):
    rep = [Report(t_min=0, delay_min=10, run_left_min=120)]
    times = [0, 1, 2, 5, 10, 15, 20, 40, 60, 120, 180, 240, 360]
    sigmas = [estimate_train_delay(t, rep, fog=fog)[1] for t in times]
    for prev_sd, curr_sd in zip(sigmas, sigmas[1:]):
        assert curr_sd > prev_sd, f"{fog}: sigma decreased from {prev_sd} to {curr_sd}"


@pytest.mark.parametrize("fog", list(FOG_PRESETS.keys()))
def test_expected_delay_is_bounded_when_staleness_exceeds_run_left(fog):
    rep = [Report(t_min=0, delay_min=10, run_left_min=120)]
    mu_at_0, _, _ = estimate_train_delay(0, rep, fog=fog)
    mu_at_120, _, _ = estimate_train_delay(120, rep, fog=fog)
    mu_at_240, _, _ = estimate_train_delay(240, rep, fog=fog)
    mu_at_1000, _, _ = estimate_train_delay(1000, rep, fog=fog)

    assert mu_at_0 == pytest.approx(mu_at_120)
    assert mu_at_120 == pytest.approx(mu_at_240)
    assert mu_at_240 == pytest.approx(mu_at_1000)

    est_past = estimate_train_state(240, rep, fog=fog)
    assert est_past.stale_exceeds_run_left is True


@pytest.mark.parametrize("delay_min", [5.0, 25.0, 45.0])
def test_risk_score_does_not_change_from_staleness_alone(delay_min):
    trip = Trip(gap_min=45, mct_min=20)
    r1 = [Report(0, delay_min, 120)]
    r2 = [Report(0, 0.0, 120)]

    fresh = assess_connection(trip, 0, r1, r2, fog="dense")
    stale_60 = assess_connection(trip, 60, r1, r2, fog="dense")
    stale_180 = assess_connection(trip, 180, r1, r2, fog="dense")

    # Point risk score is invariant to staleness alone (neither pulled down nor forced up)
    assert stale_60.risk_score == pytest.approx(fresh.risk_score)
    assert stale_180.risk_score == pytest.approx(fresh.risk_score)

    # Uncertainty range widens and confidence degrades honestly
    assert fresh.risk_score_range[0] == pytest.approx(fresh.risk_score_range[1])
    w60 = stale_60.risk_score_range[1] - stale_60.risk_score_range[0]
    w180 = stale_180.risk_score_range[1] - stale_180.risk_score_range[0]
    assert w180 >= w60 > 0.0
    assert fresh.confidence == ConfidenceLevel.HIGH.value
    assert stale_60.confidence == ConfidenceLevel.LOW.value
    assert stale_180.uncertainty_level == UncertaintyLevel.HIGH.value


# ---------------------------------------------------------------------------
# Issue 4: Two-train information freshness
# ---------------------------------------------------------------------------


def test_fresh_leg1_does_not_conceal_stale_leg2_and_blocks_recovery():
    trip = Trip(gap_min=45, mct_min=20)
    # Leg 1 has a brand-new on-time report at t=120; leg 2 last reported at t=60 (60 min stale!)
    r1 = [Report(60, 35, 180), Report(120, 0, 120)]
    r2 = [Report(60, 0, 180)]
    res = assess_connection(
        trip, 120, r1, r2, fog="clear", prev_state="CRITICAL", prev_seen_leg1=60, prev_seen_leg2=60
    )
    assert res.stale_min_leg1 == 0.0
    assert res.stale_min_leg2 == 60.0
    assert res.stale_min == 60.0
    assert res.leg2.data_status == DataStatus.STALE.value
    assert res.fresh_for_recovery is False
    assert res.state == "CRITICAL"  # recovery blocked because leg 2 is stale
    assert "leg2_stale" in res.uncertainty_reasons


def test_fresh_leg2_does_not_conceal_stale_leg1_and_blocks_recovery():
    trip = Trip(gap_min=45, mct_min=20)
    r1 = [Report(60, 35, 180)]
    r2 = [Report(60, 0, 180), Report(120, 50, 120)]
    res = assess_connection(
        trip, 120, r1, r2, fog="clear", prev_state="CRITICAL", prev_seen_leg1=60, prev_seen_leg2=60
    )
    assert res.stale_min == 60.0
    assert res.fresh_for_recovery is False
    assert res.state == "CRITICAL"


def test_backdated_stale_report_cannot_trigger_recovery():
    trip = Trip(gap_min=45, mct_min=20)
    # Report arrives at now=150 but its timestamp is 90 (already 60 min old)
    r1 = [Report(60, 40, 180), Report(90, 0, 150)]
    res = assess_connection(trip, 150, r1, fog="clear", prev_state="CRITICAL", prev_seen_leg1=60)
    assert res.stale_min == 60.0
    assert res.fresh_for_recovery is False
    assert res.state == "CRITICAL"


# ---------------------------------------------------------------------------
# Issue 5: Delay recovery (negative-slope handling)
# ---------------------------------------------------------------------------


def test_negative_slope_influences_forecast_and_is_bounded():
    reps_flat = [Report(0, 20, 180), Report(30, 20, 150)]
    reps_recovering = [Report(0, 40, 180), Report(30, 20, 150)]  # slope = -0.667 min/min

    for fog in FOG_PRESETS:
        mu_flat, _, _ = estimate_train_delay(30, reps_flat, fog=fog)
        mu_rec, _, _ = estimate_train_delay(30, reps_recovering, fog=fog)
        # Improving delay must yield strictly lower projected delay than flat delay
        assert mu_rec < mu_flat, f"{fog}: expected {mu_rec} < {mu_flat}"
        # Never unrealistically projected as early (negative) for a currently delayed train
        assert mu_rec >= 0.0

    # Clear track allows stronger recovery than dense fog
    mu_clear, _, _ = estimate_train_delay(30, reps_recovering, fog="clear")
    mu_dense, _, _ = estimate_train_delay(30, reps_recovering, fog="dense")
    assert mu_clear < 20.0
    assert mu_clear < mu_dense


def test_recovery_floored_at_zero_for_long_remaining_run():
    # Even with 400 min remaining, recovering from 15 -> 10 min does not predict arriving early
    reps = [Report(0, 15, 430), Report(30, 10, 400)]
    mu, _, _ = estimate_train_delay(30, reps, fog="clear")
    assert mu == pytest.approx(0.0)


def test_both_trains_recovering_scenario():
    trip = Trip(gap_min=45, mct_min=20)
    r1 = [Report(0, 50, 210), Report(30, 30, 180)]
    r2 = [Report(0, 40, 210), Report(30, 20, 180)]
    res = assess_connection(trip, 30, r1, r2, fog="clear")
    assert res.leg1.mu < 30.0
    assert res.leg2.mu < 20.0
    assert res.leg1.mu >= 0.0
    assert res.leg2.mu >= 0.0
    assert res.risk_score is not None


# ---------------------------------------------------------------------------
# Issue 6: Hysteresis, risk-state transitions, and alert policy
# ---------------------------------------------------------------------------


def test_hysteresis_prevents_flapping_and_no_news_no_descent():
    s = next_state("SAFE", 0.51, fresh=True)
    assert s == "AT_RISK"
    assert next_state(s, 0.47, fresh=True) == "AT_RISK"
    assert next_state(s, 0.42, fresh=True) == "AT_RISK"
    assert next_state(s, 0.35, fresh=False) == "AT_RISK"
    assert next_state(s, 0.35, fresh=True) == "WATCH"


def test_next_state_disrupted_never_entered_from_score_alone():
    assert next_state("SAFE", 1.0, fresh=True, disrupted=False) == "CRITICAL"
    assert next_state("SAFE", 0.0, fresh=True, disrupted=True) == "DISRUPTED"
    # Leaving DISRUPTED requires fresh running evidence
    assert next_state("DISRUPTED", 0.05, fresh=False, disrupted=False) == "DISRUPTED"
    assert next_state("DISRUPTED", 0.05, fresh=True, disrupted=False) == "SAFE"


def test_alert_policy_rules_and_fixes():
    # R0: DISRUPTED alerts immediately even outside 180-min horizon and inside cooldown
    ok, why = should_alert(
        "SAFE", "DISRUPTED", None, None, 10, None, 0, eta_left_min=300, disruption_reason="leg1_cancelled"
    )
    assert ok and "leg1_cancelled" in why
    # Repeat DISRUPTED suppressed (no R4 blind-feed spam on cancelled train)
    ok_rep, _ = should_alert("DISRUPTED", "DISRUPTED", None, None, 100, 10, stale_min=90)
    assert not ok_rep

    # R5: Horizon gate suppresses speculative alert > 180 min out if p < 0.80
    ok, why = should_alert("SAFE", "AT_RISK", 0.60, None, 30, None, 0, eta_left_min=210)
    assert not ok and "early" in why

    # R1: Escalation fires immediately inside horizon
    ok, why = should_alert("SAFE", "AT_RISK", 0.60, None, 60, None, 0, eta_left_min=150)
    assert ok and "AT_RISK" in why

    # R3: Cooldown suppresses non-escalation repeat within 15 min
    ok, _ = should_alert("AT_RISK", "AT_RISK", 0.78, 0.60, 70, 60, 0, eta_left_min=140)
    assert not ok

    # R3: After cooldown, >= 0.15 *increase* fires
    ok, why = should_alert("AT_RISK", "AT_RISK", 0.78, 0.60, 80, 60, 0, eta_left_min=130)
    assert ok and "materially" in why and "increased" in why

    # R3: Falling risk NEVER fires a confusing high-risk alert
    ok_fall_same, _ = should_alert("AT_RISK", "AT_RISK", 0.55, 0.78, 120, 80, 0, eta_left_min=100)
    assert not ok_fall_same
    ok_fall_step, _ = should_alert("CRITICAL", "AT_RISK", 0.34, 0.99, 120, 60, 0, eta_left_min=120)
    assert not ok_fall_step

    # R4: Stale feed >= 45 min fires blind alert (max once per 60 min)
    ok, why = should_alert("AT_RISK", "AT_RISK", 0.65, 0.60, 150, 80, stale_min=50, eta_left_min=90)
    assert ok and "silent" in why
    ok2, _ = should_alert("AT_RISK", "AT_RISK", 0.65, 0.65, 170, 150, stale_min=70, eta_left_min=70)
    assert not ok2

    # R6: All clear requires fresh, non-stale, known-status evidence
    ok_stale, _ = should_alert("AT_RISK", "SAFE", 0.08, 0.65, 180, 150, stale_min=50, fresh=True)
    assert not ok_stale
    ok_not_fresh, _ = should_alert("AT_RISK", "SAFE", 0.08, 0.65, 180, 150, stale_min=0, fresh=False)
    assert not ok_not_fresh
    ok_unknown, _ = should_alert("AT_RISK", "SAFE", 0.08, 0.65, 180, 150, stale_min=0, fresh=True, status_unknown=True)
    assert not ok_unknown
    ok_clear, why = should_alert("AT_RISK", "SAFE", 0.08, 0.65, 180, 150, stale_min=0, fresh=True)
    assert ok_clear and why == "all clear"


# ---------------------------------------------------------------------------
# Extreme delays and invalid numeric inputs
# ---------------------------------------------------------------------------


def test_extreme_delays_are_finite_and_bounded():
    trip = Trip(gap_min=45, mct_min=20)
    r1 = [Report(30, 600.0, 120.0)]
    res = assess_connection(trip, 30, r1, [Report(30, 0.0, 120.0)], fog="dense")
    assert res.state == "CRITICAL"  # still running, not DISRUPTED
    assert res.risk_score == pytest.approx(1.0)
    assert res.leg1.mu == pytest.approx(600.0 + 0.08 * 120.0)

    # Already early train is not extrapolated even earlier
    r_early = [Report(0, -10.0, 150.0), Report(30, -30.0, 120.0)]
    est = estimate_train_state(30, r_early, fog="clear")
    assert est.mu == pytest.approx(-30.0)

    with pytest.raises(ValueError):
        Report(30, float("nan"), 120.0)
    with pytest.raises(ValueError):
        Report(30, float("inf"), 120.0)


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------


def test_http_provider_preserves_cancellation_without_delay_and_missing_run_left():
    payload = json.dumps({"status": "cancelled", "t_min": 55}).encode("utf-8")
    mock_resp = MagicMock()
    mock_resp.read.return_value = payload
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.__exit__.return_value = False

    prov = HttpProvider(base_url="https://example.test")
    with patch("urllib.request.urlopen", return_value=mock_resp):
        rep = prov.fetch("12424", "2026-12-17", "CNB", 60.0, {})

    assert rep is not None
    assert rep["status"] == "CANCELLED"
    assert rep["delay_min"] is None
    assert rep["run_left_min"] is None


def test_simulator_provider_drop_feed_leg2_and_status():
    prov = SimulatorProvider("both_trains_affected")
    assert prov.fetch("12418", "2026-12-17", "CNB", 60.0, {"dropFeedLeg2": True}, leg="leg2") is None
    rep = prov.fetch("12418", "2026-12-17", "CNB", 60.0, {}, leg="leg2")
    assert rep is not None
    assert rep["status"] == "RUNNING"


# ---------------------------------------------------------------------------
# Correction-pass regression tests (Priorities 1, 2, 3)
# ---------------------------------------------------------------------------


def test_leg2_short_terminated_is_disrupted_never_safe():
    trip = Trip(gap_min=45, mct_min=20, transfer_stn="CNB", dest_stn="PRYJ")
    r1 = [Report(60, 0.0, 120.0)]

    # Terminated before transfer station
    r2_before = [Report(60, status="SHORT_TERMINATED", terminated_at="ETW", terminated_before_transfer=True)]
    res = assess_connection(trip, 60, r1, r2_before, fog="clear", prev_state="WATCH", prev_seen_leg1=30)
    assert res.state == "DISRUPTED"
    assert res.disrupted is True
    assert res.disruption_reason == "leg2_short_terminated"
    assert res.risk_score is None
    assert res.conditional_on_leg2_schedule is False

    # Terminated at intermediate station (not dest_stn)
    r2_mid = [Report(60, status="SHORT_TERMINATED", terminated_at="FTP", terminated_before_transfer=False)]
    res_mid = assess_connection(trip, 60, r1, r2_mid, fog="clear")
    assert res_mid.state == "DISRUPTED"
    assert res_mid.disruption_reason == "leg2_short_terminated"

    # Terminated at passenger's exact destination -> not disrupted
    r2_dest = [Report(60, delay_min=0.0, run_left_min=120.0, status="SHORT_TERMINATED", terminated_at="PRYJ")]
    res_dest = assess_connection(trip, 60, r1, r2_dest, fog="clear")
    assert res_dest.disrupted is False
    assert res_dest.state == "SAFE"


def test_combined_disruption_reasons_and_stale_disruption_confidence():
    trip = Trip(gap_min=45, mct_min=20, transfer_stn="CNB", dest_stn="PRYJ")
    r1_c = [Report(0, status="CANCELLED")]
    r2_s = [Report(0, status="SHORT_TERMINATED", terminated_at="ETW")]
    res = assess_connection(trip, 60, r1_c, r2_s)  # 60 min stale
    assert res.state == "DISRUPTED"
    assert res.disruption_reason == "leg1_cancelled_and_leg2_short_terminated"
    assert res.uncertainty_level == UncertaintyLevel.MODERATE.value
    assert res.confidence == ConfidenceLevel.MEDIUM.value
    assert "leg1_disruption_report_stale" in res.uncertainty_reasons
    assert "leg2_disruption_report_stale" in res.uncertainty_reasons


def test_fresh_report_with_none_delay_does_not_trigger_recovery():
    trip = Trip(gap_min=45, mct_min=20)
    r1 = [Report(60, 40.0, 180.0), Report(120, 0.0, 120.0)]
    r2 = [Report(60, 40.0, 180.0), Report(120, None, 120.0, status="RUNNING")]
    res = assess_connection(trip, 120, r1, r2, fog="clear", prev_state="WATCH", prev_seen_leg1=60, prev_seen_leg2=60)
    assert res.leg2.data_status == DataStatus.MISSING.value
    assert res.fresh_for_recovery is False
    assert res.state == "WATCH"
    ok, _ = should_alert(
        "CRITICAL", res.state, res.risk_score, 0.9, 120, 60, res.stale_min,
        fresh=res.fresh_for_recovery, conditional_on_leg2_schedule=res.conditional_on_leg2_schedule,
    )
    assert not ok


def test_should_alert_unknown_advisory_and_disruption_reason_change_and_revocation():
    # R7: UNKNOWN operational status fires advisory (rate-limited to once per 60 min)
    ok, why = should_alert("UNKNOWN", "UNKNOWN", None, None, 30, None, 0, status_unknown=True)
    assert ok and "unknown" in why.lower()
    ok_repeat, _ = should_alert("UNKNOWN", "UNKNOWN", None, None, 50, 30, 0, status_unknown=True)
    assert not ok_repeat
    ok_later, _ = should_alert("UNKNOWN", "UNKNOWN", None, None, 95, 30, 0, status_unknown=True)
    assert ok_later

    # R0: DISRUPTED reason change triggers new alert
    ok_same, _ = should_alert(
        "DISRUPTED", "DISRUPTED", None, None, 60, 30, 0,
        disruption_reason="leg1_cancelled", last_disruption_reason="leg1_cancelled",
    )
    assert not ok_same
    ok_chg, why_chg = should_alert(
        "DISRUPTED", "DISRUPTED", None, None, 60, 30, 0,
        disruption_reason="both_trains_cancelled", last_disruption_reason="leg1_cancelled",
    )
    assert ok_chg and "both_trains_cancelled" in why_chg

    # R0b: disruption cleared while still delayed
    ok_clr, why_clr = should_alert("DISRUPTED", "AT_RISK", 0.65, None, 90, 60, 0, fresh=True)
    assert ok_clr and "disruption cleared" in why_clr

    # R6: never fires when conditional_on_leg2_schedule=True or stale_min is None
    assert not should_alert("AT_RISK", "SAFE", 0.05, 0.7, 90, 30, 0, fresh=True, conditional_on_leg2_schedule=True)[0]
    assert not should_alert("AT_RISK", "SAFE", 0.05, 0.7, 90, 30, None, fresh=True)[0]
    assert not should_alert("UNKNOWN", "SAFE", 0.05, None, 90, None, 0, fresh=True)[0]


def test_nodata_and_unknown_leg1_never_stay_safe():
    trip = Trip(gap_min=45, mct_min=20)
    res_nodata = assess_connection(trip, 30, [], [], prev_state="SAFE")
    assert res_nodata.state == "UNKNOWN"
    assert res_nodata.risk_score is None

    res_unk = assess_connection(trip, 60, [Report(60, status="UNKNOWN")], [], prev_state="SAFE")
    assert res_unk.state == "UNKNOWN"

    # Elevated state is preserved rather than downgraded to UNKNOWN
    res_elev = assess_connection(trip, 60, [Report(60, status="UNKNOWN")], [], prev_state="CRITICAL")
    assert res_elev.state == "CRITICAL"


def test_recovery_guards_min_dt_total_cap_silence_decay_and_status_gaps():
    # 1-min noisy tick must NOT trigger negative-slope recovery
    mu_noise, _, _ = estimate_train_delay(1, [Report(0, 40.0, 180.0), Report(1, 39.0, 179.0)], fog="clear")
    assert mu_noise == pytest.approx(39.0)

    # Long-distance leg (1000 min) capped by max_rec (30 min in clear fog), not dropped to 0
    mu_long, _, _ = estimate_train_delay(30, [Report(0, 60.0, 1030.0), Report(30, 55.0, 1000.0)], fog="clear")
    assert mu_long == pytest.approx(25.0)  # 55 - 30

    # Recovery decays to 0 during feed silence (>= 45 min)
    reps = [Report(0, 40.0, 180.0), Report(30, 20.0, 150.0)]
    mu_fresh, _, _ = estimate_train_delay(30, reps, fog="clear")
    mu_mid, _, _ = estimate_train_delay(52.5, reps, fog="clear")
    mu_stale, _, _ = estimate_train_delay(75, reps, fog="clear")
    assert mu_fresh < mu_mid < mu_stale
    assert mu_stale == pytest.approx(20.0)

    # No slope computed across an intervening CANCELLED report
    reps_gap = [Report(0, 40.0, 180.0), Report(20, status="CANCELLED"), Report(30, 20.0, 150.0)]
    mu_gap, _, _ = estimate_train_delay(30, reps_gap, fog="clear")
    assert mu_gap == pytest.approx(20.0)

    # No slope computed across a > 120-min gap
    reps_wide = [Report(0, 60.0, 300.0), Report(150, 20.0, 150.0)]
    mu_wide, _, _ = estimate_train_delay(150, reps_wide, fog="clear")
    assert mu_wide == pytest.approx(20.0)


def test_stale_sigma_capped_beyond_six_hours():
    rep = [Report(0, 10.0, 120.0)]
    _, sd_360, _ = estimate_train_delay(360, rep, fog="dense")
    _, sd_1000, _ = estimate_train_delay(1000, rep, fog="dense")
    assert sd_1000 == pytest.approx(sd_360)
    est = estimate_train_state(1000, rep, fog="dense")
    assert est.stale_uncertainty_capped is True


def test_missing_leg2_is_not_more_optimistic_than_confirmed_on_time_and_has_nonzero_range():
    trip = Trip(gap_min=45, mct_min=20)
    r1 = [Report(60, 10.0, 120.0)]
    res_missing = assess_connection(trip, 60, r1, [], fog="clear")
    res_on_time = assess_connection(trip, 60, r1, [Report(60, 0.0, 120.0)], fog="clear")
    assert res_missing.risk_score >= res_on_time.risk_score
    assert res_missing.risk_score_range[1] > res_missing.risk_score_range[0]


def test_report_t_min_validation_and_default_status():
    with pytest.raises(ValueError):
        Report(float("nan"), 10.0, 120.0)
    with pytest.raises(ValueError):
        Report(float("inf"), 10.0, 120.0)
    # Omitted status + omitted delay -> UNKNOWN (consistent with providers.py)
    assert Report(60, None, 120.0).status == "UNKNOWN"
    assert Report(60, 10.0, 120.0).status == "RUNNING"


def test_clock_skew_and_out_of_order_reports_flagged():
    trip = Trip(gap_min=45, mct_min=20)
    r1 = [Report(60, 0.0, 120.0)]
    r2 = [Report(60, 0.0, 120.0)]
    # Clock skew: now_min=40 < last.t_min=60
    res_skew = assess_connection(trip, 40, r1, r2, fog="clear", prev_state="WATCH")
    assert res_skew.stale_min == 0.0
    assert res_skew.leg1.clock_skew_detected is True
    assert "leg1_clock_skew" in res_skew.uncertainty_reasons
    assert res_skew.fresh_for_recovery is False
    assert res_skew.state == "WATCH"

    # Out-of-order reports sorted and flagged
    r1_ooo = [Report(60, 20.0, 120.0), Report(30, 10.0, 150.0)]
    est = estimate_train_state(60, r1_ooo, fog="clear")
    assert est.out_of_order_detected is True
    assert est.last_report_t == 60.0
    assert est.last_delay_min == 20.0


def test_http_provider_error_and_falsy_zero():
    prov = HttpProvider(base_url="https://example.test")
    with patch("urllib.request.urlopen", side_effect=OSError("timeout")):
        assert prov.fetch("12424", "2026-12-17", "CNB", 60.0, {}) is None

    payload = json.dumps({"status": "running", "delay_min": 0, "run_left_min": 0}).encode("utf-8")
    mock_resp = MagicMock()
    mock_resp.read.return_value = payload
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.__exit__.return_value = False
    with patch("urllib.request.urlopen", return_value=mock_resp):
        rep = prov.fetch("12424", "2026-12-17", "CNB", 60.0, {})
    assert rep is not None
    assert rep["delay_min"] == 0.0
    assert rep["run_left_min"] == 0.0


def test_next_services_wraps_past_midnight():
    from common.recommend import next_services_from_csv

    # ETA 1460 = 00:20 next day, MCT 20 -> earliest 00:40 next day
    opts = next_services_from_csv("CNB", eta_min_of_day=1460, mct_min=20, k=2)
    assert len(opts) == 2
    assert all(o["nextDay"] is True for o in opts)
    assert opts[0]["waitMin"] >= 20


# ---------------------------------------------------------------------------
# Milestone 1.2 narrow correction pass regression tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_now", [float("nan"), float("inf"), float("-inf"), None, True])
def test_now_min_rejects_non_finite_values(bad_now):
    trip = Trip(gap_min=45, mct_min=20)
    r1 = [Report(60, 0.0, 120.0)]
    r2 = [Report(60, 0.0, 120.0)]
    with pytest.raises(ValueError, match="now_min"):
        estimate_train_state(bad_now, r1, fog="clear")
    with pytest.raises(ValueError, match="now_min"):
        assess_connection(trip, bad_now, r1, r2, fog="clear")


def test_now_min_valid_zero_accepted():
    trip = Trip(gap_min=45, mct_min=20)
    res = assess_connection(trip, 0.0, [Report(0.0, 0.0, 120.0)], [Report(0.0, 0.0, 120.0)], fog="clear")
    assert res.state == "SAFE"
    assert res.stale_min == 0.0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"gap_min": float("nan")},
        {"gap_min": float("inf")},
        {"gap_min": float("-inf")},
        {"gap_min": 45, "mct_min": float("nan")},
        {"gap_min": 45, "mct_min": float("inf")},
        {"gap_min": 45, "mct_min": float("-inf")},
        {"gap_min": 45, "mct_min": -1.0},
        {"gap_min": 45, "mct_sd_frac": float("nan")},
        {"gap_min": 45, "mct_sd_frac": float("inf")},
        {"gap_min": 45, "mct_sd_frac": float("-inf")},
        {"gap_min": 45, "mct_sd_frac": -0.1},
        {"gap_min": 45, "hold_min": float("nan")},
        {"gap_min": 45, "hold_min": float("inf")},
        {"gap_min": 45, "hold_min": -5.0},
        {"gap_min": 45, "mct_min": True},
    ],
)
def test_trip_rejects_invalid_and_negative_inputs(kwargs):
    with pytest.raises(ValueError):
        Trip(**kwargs)


def test_trip_accepts_valid_zero_inputs():
    t = Trip(gap_min=0.0, mct_min=0.0, mct_sd_frac=0.0, hold_min=0.0)
    assert p_miss(t, mu_feeder=0.0, sigma_feeder=0.0, mu_conn=0.0) == pytest.approx(0.5)


@pytest.mark.parametrize(
    "raw_body",
    [
        '{"status": "running", "delay_min": NaN, "run_left_min": 60, "t_min": 30}',
        '{"status": "running", "delay_min": Infinity, "run_left_min": 60, "t_min": 30}',
        '{"status": "running", "delay_min": -Infinity, "run_left_min": 60, "t_min": 30}',
        '{"status": "running", "delay_min": "NaN", "run_left_min": 60, "t_min": 30}',
        '{"status": "running", "delay_min": "Infinity", "run_left_min": 60, "t_min": 30}',
        '{"status": "running", "delay_min": 10, "run_left_min": NaN, "t_min": 30}',
        '{"status": "running", "delay_min": 10, "run_left_min": Infinity, "t_min": 30}',
        '{"status": "running", "delay_min": 10, "run_left_min": 60, "t_min": NaN}',
        '{"status": "running", "delay_min": 10, "run_left_min": 60, "t_min": -Infinity}',
        '{"status": "running", "delay_min": true, "run_left_min": 60, "t_min": 30}',
        '["not", "a", "dict"]',
    ],
)
def test_http_provider_rejects_non_finite_json_and_degrades_to_none(raw_body):
    mock_resp = MagicMock()
    mock_resp.read.return_value = raw_body.encode("utf-8")
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.__exit__.return_value = False

    prov = HttpProvider(base_url="https://example.test")
    with patch("urllib.request.urlopen", return_value=mock_resp):
        assert prov.fetch("12424", "2026-12-17", "CNB", 30.0, {}) is None


def test_http_provider_preserves_valid_zero_for_all_numeric_fields():
    mock_resp = MagicMock()
    mock_resp.read.return_value = b'{"status": "running", "delay_min": 0, "run_left_min": 0, "t_min": 0}'
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.__exit__.return_value = False

    prov = HttpProvider(base_url="https://example.test")
    with patch("urllib.request.urlopen", return_value=mock_resp):
        rep = prov.fetch("12424", "2026-12-17", "CNB", 30.0, {})
    assert rep is not None
    assert rep["t_min"] == 0.0
    assert rep["delay_min"] == 0.0
    assert rep["run_left_min"] == 0.0


# ---------------------------------------------------------------------------
# Phase 3A regression tests (range continuity & alert ordering)
# ---------------------------------------------------------------------------


def test_missing_leg2_risk_score_range_continuous_and_monotone_across_zero_shortfall():
    trip = Trip(gap_min=45, mct_min=20)
    delays = [24.0, 24.9, 24.99, 25.0, 25.01, 25.1, 26.0]
    results = [assess_connection(trip, 60, [Report(60, d, 120)], [], fog="clear") for d in delays]

    for res in results:
        lo, hi = res.risk_score_range
        assert lo <= res.risk_score <= hi
        assert hi > lo  # never zero-width when leg 2 is missing

    # Both bounds and point score must be non-decreasing with delay
    for prev, curr in zip(results, results[1:]):
        assert curr.risk_score >= prev.risk_score
        assert curr.risk_score_range[0] >= prev.risk_score_range[0]
        assert curr.risk_score_range[1] >= prev.risk_score_range[1]

    # No jump discontinuity across shortfall = 0 (24.99 -> 25.01)
    r_below = results[2]
    r_at = results[3]
    r_above = results[4]
    assert abs(r_above.risk_score_range[0] - r_below.risk_score_range[0]) < 0.01
    assert abs(r_above.risk_score_range[1] - r_below.risk_score_range[1]) < 0.01
    assert r_at.risk_score == pytest.approx(0.5)


def test_unknown_advisory_not_suppressed_by_horizon_gate_and_resolves_once():
    # R5 still suppresses speculative AT_RISK when status is known
    ok_spec, why_spec = should_alert("UNKNOWN", "AT_RISK", 0.60, None, 30, None, 0, eta_left_min=250, status_unknown=False)
    assert not ok_spec and "early" in why_spec

    # R7 fires when status_unknown=True even outside 180-min horizon
    ok_unk, why_unk = should_alert("UNKNOWN", "AT_RISK", 0.60, None, 30, None, 0, eta_left_min=250, status_unknown=True)
    assert ok_unk and "unknown" in why_unk.lower()

    ok_unk_w, why_unk_w = should_alert("UNKNOWN", "WATCH", 0.25, None, 30, None, 0, eta_left_min=250, status_unknown=True)
    assert ok_unk_w and "unknown" in why_unk_w.lower()

    # R1 still fires CRITICAL outside horizon
    ok_crit, why_crit = should_alert("UNKNOWN", "CRITICAL", 0.85, None, 30, None, 0, eta_left_min=250, status_unknown=True)
    assert ok_crit and "CRITICAL" in why_crit

    # UNKNOWN -> SAFE without prior alert -> no notification
    ok_no_prior, _ = should_alert("UNKNOWN", "SAFE", 0.01, None, 60, None, 0, fresh=True)
    assert not ok_no_prior

    # UNKNOWN -> SAFE after prior R7 alert (last_alert_t=30) -> one-time resolution alert
    ok_res, why_res = should_alert("UNKNOWN", "SAFE", 0.01, None, 60, 30, 0, fresh=True)
    assert ok_res and "status verified" in why_res and "all clear" in why_res

    # Subsequent tick after alerted_state updated to SAFE -> no duplicate
    ok_dup, _ = should_alert("SAFE", "SAFE", 0.01, 0.01, 70, 60, 0, fresh=True)
    assert not ok_dup


def test_safe_to_unknown_fires_immediately_after_recent_all_clear_and_preserves_repeat_throttle():
    # All-clear sent at t=60 (alerted_state="SAFE"); at t=70 status turns UNKNOWN -> MUST fire immediately
    ok_imm, why_imm = should_alert("SAFE", "UNKNOWN", None, 0.01, 70, 60, 0, status_unknown=True)
    assert ok_imm and "unknown" in why_imm.lower()

    # Once alerted_state becomes UNKNOWN (last_alert_t=70), repeated UNKNOWN at t=80 is throttled
    ok_rep, _ = should_alert("UNKNOWN", "UNKNOWN", None, None, 80, 70, 0, status_unknown=True)
    assert not ok_rep

    # After 60 min (t=130), repeated UNKNOWN can fire again
    ok_again, _ = should_alert("UNKNOWN", "UNKNOWN", None, None, 130, 70, 0, status_unknown=True)
    assert ok_again

    # Subsequent escalation from UNKNOWN to WATCH/AT_RISK inside horizon fires immediately
    ok_esc, why_esc = should_alert("UNKNOWN", "AT_RISK", 0.65, None, 85, 70, 0, eta_left_min=100, status_unknown=False)
    assert ok_esc and "escalated to AT_RISK" in why_esc


# ---------------------------------------------------------------------------
# Phase 3B.1 regression tests: contradictory & oscillating delay reports
# ---------------------------------------------------------------------------


def test_normal_increasing_delay_not_flagged_and_applies_slope():
    # +0.4 min/min — steady delay buildup well below implausible-jump threshold (1.5)
    reports = [
        Report(0, 5, 200),
        Report(30, 17, 170),
        Report(60, 29, 140),
    ]
    est = estimate_train_state(60, reports, fog="moderate")
    assert est.contradictory_reports_detected is False
    assert est.oscillating_reports_detected is False
    assert est.duplicate_conflict_detected is False
    assert est.implausible_jump_detected is False
    assert est.sigma_conflict == 0.0
    assert est.drift_rate > FOG_PRESETS["moderate"]["g"]


def test_normal_decreasing_delay_recovery_not_flagged():
    # -0.33 min/min over 30-min intervals — realistic bounded recovery
    reports = [
        Report(0, 30, 200),
        Report(30, 20, 170),
        Report(60, 10, 140),
    ]
    est = estimate_train_state(60, reports, fog="clear")
    assert est.contradictory_reports_detected is False
    assert est.oscillating_reports_detected is False
    assert est.sigma_conflict == 0.0
    assert est.drift_rate < 0.0


def test_small_measurement_fluctuations_not_flagged_as_oscillation():
    # Alternating steps of 3-4 min (< OSCILLATION_MIN_STEP_MIN = 10)
    reports = [
        Report(0, 2, 200),
        Report(15, 5, 185),
        Report(30, 2, 170),
        Report(45, 6, 155),
        Report(60, 3, 140),
        Report(75, 5, 125),
    ]
    est = estimate_train_state(75, reports, fog="clear")
    assert est.oscillating_reports_detected is False
    assert est.contradictory_reports_detected is False
    assert est.sigma_conflict == 0.0


@pytest.mark.parametrize("pattern", [[10, 25, 10, 25], [25, 10, 25, 10]])
def test_oscillating_reports_flagged_suppress_slope_and_widen_uncertainty(pattern):
    # 15-min steps every 30 min -> rate 0.5 min/min (not implausible jump), 2 reversals -> oscillating
    reports = [Report(i * 30, d, 200 - i * 30) for i, d in enumerate(pattern)]
    est = estimate_train_state(90, reports, fog="moderate")
    assert est.oscillating_reports_detected is True
    assert est.implausible_jump_detected is False
    assert est.drift_rate == pytest.approx(FOG_PRESETS["moderate"]["g"])
    assert est.sigma_conflict == pytest.approx(0.5 * 15.0)

    clean = estimate_train_state(90, [Report(90, pattern[-1], 110)], fog="moderate")
    assert est.sigma_model > clean.sigma_model


def test_oscillation_blocks_recovery_and_does_not_pull_high_risk_down():
    trip = Trip(gap_min=45, mct_min=20)
    # Slow oscillation ending at delay=40 (shortfall = 40 - 0 + 20 - 45 = +15 > 0)
    osc_r1 = [Report(0, 10, 180), Report(30, 40, 150), Report(60, 10, 120), Report(90, 40, 90)]
    clean_r1 = [Report(90, 40, 90)]
    r2 = [Report(90, 0, 90)]

    res_osc = assess_connection(trip, 90, osc_r1, r2, fog="clear", prev_state="CRITICAL", prev_seen_leg1=60)
    res_clean = assess_connection(trip, 90, clean_r1, r2, fog="clear", prev_state="CRITICAL", prev_seen_leg1=60)

    assert "leg1_oscillating_reports" in res_osc.uncertainty_reasons
    assert res_osc.uncertainty_level == UncertaintyLevel.HIGH.value
    assert res_osc.confidence == ConfidenceLevel.LOW.value
    assert res_osc.fresh_for_recovery is False
    # Point risk score at shortfall > 0 must NOT be pulled down toward 0.5 by wider sigma_conflict
    assert res_osc.risk_score == pytest.approx(res_clean.risk_score)
    # Range must still be wider than clean because of sigma_conflict in stale_sd
    assert (res_osc.risk_score_range[1] - res_osc.risk_score_range[0]) > (
        res_clean.risk_score_range[1] - res_clean.risk_score_range[0]
    )


def test_implausible_jump_up_and_down_flagged():
    # Upward: +20 min in 10 min (2.0 >= 1.5, |dd| >= 15)
    est_up = estimate_train_state(10, [Report(0, 5, 120), Report(10, 25, 110)], fog="clear")
    assert est_up.implausible_jump_detected is True
    assert est_up.contradictory_reports_detected is True
    assert est_up.drift_rate == pytest.approx(FOG_PRESETS["clear"]["g"])
    assert est_up.sigma_conflict == pytest.approx(10.0)

    # Downward: -20 min in 15 min (1.33 >= 1.0, |dd| >= 15)
    est_down = estimate_train_state(15, [Report(0, 35, 120), Report(15, 15, 105)], fog="clear")
    assert est_down.implausible_jump_detected is True
    assert est_down.contradictory_reports_detected is True
    assert est_down.drift_rate == pytest.approx(FOG_PRESETS["clear"]["g"])


def test_identical_timestamp_conflicting_delays_choose_conservative_extreme():
    # leg1 (feeder) picks max delay (45); leg2 (connecting) picks min delay (5)
    r_conflict = [Report(60, 45, 100), Report(60, 5, 100)]
    est1 = estimate_train_state(60, r_conflict, fog="clear", leg="leg1")
    est2 = estimate_train_state(60, r_conflict, fog="clear", leg="leg2")

    assert est1.duplicate_conflict_detected is True
    assert est1.contradictory_reports_detected is True
    assert est1.last_delay_min == pytest.approx(45.0)
    assert est1.sigma_conflict == pytest.approx(20.0)

    assert est2.duplicate_conflict_detected is True
    assert est2.contradictory_reports_detected is True
    assert est2.last_delay_min == pytest.approx(5.0)
    assert est2.sigma_conflict == pytest.approx(20.0)

    trip = Trip(gap_min=45, mct_min=20)
    res = assess_connection(trip, 60, r_conflict, [Report(60, 0, 100)], fog="clear")
    assert "leg1_contradictory_duplicate_reports" in res.uncertainty_reasons
    assert "leg1_contradictory_reports" in res.uncertainty_reasons
    assert res.uncertainty_level == UncertaintyLevel.HIGH.value


def test_identical_timestamp_conflicting_status_prefers_disruption_or_unknown_and_flags():
    trip = Trip(gap_min=45, mct_min=20)
    r_cancel = [Report(60, 5, 100), Report(60, status=TrainStatus.CANCELLED)]
    res_c = assess_connection(trip, 60, r_cancel, [Report(60, 0, 100)], fog="clear")
    assert res_c.state == "DISRUPTED"
    assert res_c.disruption_reason == "leg1_cancelled"
    assert res_c.leg1.duplicate_conflict_detected is True
    assert "leg1_contradictory_duplicate_reports" in res_c.uncertainty_reasons

    r_unk = [Report(60, 5, 100), Report(60, status=TrainStatus.UNKNOWN)]
    est_u = estimate_train_state(60, r_unk, fog="clear", leg="leg1")
    assert est_u.operational_status == TrainStatus.UNKNOWN.value
    assert est_u.duplicate_conflict_detected is True
    assert est_u.contradictory_reports_detected is True


def test_identical_timestamp_identical_delays_not_flagged():
    reports = [Report(60, 15, 100), Report(60, 15, 100)]
    est = estimate_train_state(60, reports, fog="clear")
    assert est.duplicate_conflict_detected is False
    assert est.contradictory_reports_detected is False
    assert est.sigma_conflict == 0.0
    assert est.last_delay_min == pytest.approx(15.0)


def test_out_of_order_report_does_not_produce_optimistic_recovery_slope():
    # Out-of-order late insertion of an older report (t=30, delay=30) after (t=60, delay=20)
    reports = [Report(60, 20, 140), Report(30, 30, 170)]
    est = estimate_train_state(60, reports, fog="clear")
    assert est.out_of_order_detected is True
    # Negative recovery slope must be suppressed when out_of_order is True
    assert est.drift_rate == pytest.approx(FOG_PRESETS["clear"]["g"])

    trip = Trip(gap_min=45, mct_min=20)
    res = assess_connection(trip, 60, reports, [Report(60, 0, 140)], fog="clear")
    assert "leg1_out_of_order_reports" in res.uncertainty_reasons


def test_missing_observations_break_contiguous_tail_without_false_oscillation():
    # Gap of UNKNOWN and None delay between earlier alternating values and latest clean reports
    reports = [
        Report(0, 10, 240),
        Report(30, 30, 210),
        Report(60, status=TrainStatus.UNKNOWN),
        Report(90, 10, 150),
        Report(120, 15, 120),
    ]
    est = estimate_train_state(120, reports, fog="clear")
    assert est.oscillating_reports_detected is False
    assert est.contradictory_reports_detected is False

    reports_none = [
        Report(0, 10, 240),
        Report(30, 30, 210),
        Report(60, delay_min=None),
        Report(90, 10, 150),
        Report(120, 15, 120),
    ]
    est_n = estimate_train_state(120, reports_none, fog="clear")
    assert est_n.oscillating_reports_detected is False
    assert est_n.contradictory_reports_detected is False


def test_recovery_from_contradictory_and_oscillating_to_consistent_reporting():
    assert CONSISTENT_CLEAR_COUNT == 3

    # Duplicate conflict at t=0 clears after 3 distinct consistent timestamps (10, 20, 30)
    base_dup = [Report(0, 5, 200), Report(0, 30, 200), Report(10, 15, 190), Report(20, 16, 180)]
    assert estimate_train_state(20, base_dup, fog="clear").duplicate_conflict_detected is True
    cleared_dup = base_dup + [Report(30, 17, 170)]
    assert estimate_train_state(30, cleared_dup, fog="clear").duplicate_conflict_detected is False

    # Implausible jump 0->10 (+25) clears after 3 consistent transitions (10->20, 20->30, 30->40)
    base_jmp = [Report(0, 5, 200), Report(10, 30, 190), Report(20, 31, 180), Report(30, 32, 170)]
    assert estimate_train_state(30, base_jmp, fog="clear").implausible_jump_detected is True
    cleared_jmp = base_jmp + [Report(40, 33, 160)]
    assert estimate_train_state(40, cleared_jmp, fog="clear").implausible_jump_detected is False

    # Oscillation clears once trailing reports show 3 consistent non-reversing transitions
    osc = [Report(0, 10, 240), Report(30, 25, 210), Report(60, 10, 180), Report(90, 25, 150), Report(120, 26, 120)]
    assert estimate_train_state(120, osc, fog="clear").oscillating_reports_detected is True
    cleared_osc = osc + [Report(150, 27, 90), Report(180, 28, 60)]
    assert estimate_train_state(180, cleared_osc, fog="clear").oscillating_reports_detected is False


# ---------------------------------------------------------------------------
# Phase 3B.1.1 adversarial fix-pass regression tests
# ---------------------------------------------------------------------------


def test_short_terminated_metadata_conflict_detected_and_conservative():
    trip = Trip(gap_min=45, mct_min=20, transfer_stn="CNB", dest_stn="PRYJ")
    r_non = Report(60, 10, 120, status=TrainStatus.SHORT_TERMINATED, terminated_at="CNB")
    r_dis = Report(60, 10, 120, status=TrainStatus.SHORT_TERMINATED, terminated_at="AGC")
    r2 = [Report(60, 0, 120)]

    for pair in ([r_non, r_dis], [r_dis, r_non]):
        res = assess_connection(trip, 60, pair, r2, fog="clear")
        assert res.state == "DISRUPTED"
        assert res.disruption_reason == "leg1_short_terminated"
        assert res.leg1.duplicate_conflict_detected is True
        assert res.leg1.status_conflict_detected is True
        assert res.leg1.terminated_at == "AGC"
        assert "leg1_contradictory_duplicate_reports" in res.uncertainty_reasons
        assert "leg1_status_conflict_reports" in res.uncertainty_reasons

    # terminated_before_transfer disagreement with same delay and status
    r_ok = Report(60, 10, 120, status=TrainStatus.SHORT_TERMINATED, terminated_before_transfer=False)
    r_bad = Report(60, 10, 120, status=TrainStatus.SHORT_TERMINATED, terminated_before_transfer=True)
    res_flag = assess_connection(trip, 60, [r_ok, r_bad], r2, fog="clear")
    assert res_flag.state == "DISRUPTED"
    assert res_flag.leg1.status_conflict_detected is True


def test_oscillation_clears_only_after_three_post_reversal_transitions():
    # Reversal 1: 30->60 (-15), Reversal 2: 60->90 (+15).
    base = [Report(0, 10, 240), Report(30, 25, 210), Report(60, 10, 180), Report(90, 25, 150)]
    expected = {0: True, 1: True, 2: True, 3: False}
    for extra_n, want in expected.items():
        reps = list(base) + [Report(90 + k * 30, 25, 150 - k * 30) for k in range(1, extra_n + 1)]
        est = estimate_train_state(reps[-1].t_min, reps, fog="clear")
        assert est.oscillating_reports_detected is want, f"extra_n={extra_n}: got {est.oscillating_reports_detected}"


def test_status_only_and_null_conflicts_widen_uncertainty_range_and_preserve_distinction():
    trip = Trip(gap_min=45, mct_min=20, transfer_stn="CNB", dest_stn="PRYJ")
    r2 = [Report(60, 0, 120)]

    # 1. RUNNING(10) + non-disrupting SHORT_TERMINATED(CNB, 10)
    res_st = assess_connection(
        trip,
        60,
        [Report(60, 10, 120, status="RUNNING"), Report(60, 10, 120, status="SHORT_TERMINATED", terminated_at="CNB")],
        r2,
        fog="clear",
    )
    assert res_st.leg1.status_conflict_detected is True
    assert res_st.leg1.sigma_conflict_numeric == 0.0
    assert res_st.leg1.sigma_conflict_status == pytest.approx(STATUS_CONFLICT_MIN_SIGMA_MIN)
    assert res_st.leg1.sigma_conflict == pytest.approx(STATUS_CONFLICT_MIN_SIGMA_MIN)
    assert res_st.risk_score_range[1] > res_st.risk_score_range[0]
    assert res_st.risk_score_range[0] <= res_st.risk_score <= res_st.risk_score_range[1]
    assert "leg1_status_conflict_reports" in res_st.uncertainty_reasons
    assert res_st.state != "SAFE"

    # 2. RUNNING(10) + RUNNING(None)
    res_null = assess_connection(
        trip, 60, [Report(60, 10, 120, status="RUNNING"), Report(60, None, 120, status="RUNNING")], r2, fog="clear"
    )
    assert res_null.leg1.status_conflict_detected is True
    assert res_null.leg1.sigma_conflict_numeric == 0.0
    assert res_null.leg1.sigma_conflict == pytest.approx(STATUS_CONFLICT_MIN_SIGMA_MIN)
    assert res_null.risk_score_range[1] > res_null.risk_score_range[0]

    # 3. Past RUNNING(10) + UNKNOWN(None) followed by RUNNING(12)
    res_past = assess_connection(
        trip,
        10,
        [Report(0, 10, 130, status="RUNNING"), Report(0, None, None, status="UNKNOWN"), Report(10, 12, 120, status="RUNNING")],
        [Report(10, 0, 120)],
        fog="clear",
    )
    assert res_past.leg1.status_conflict_detected is True
    assert res_past.leg1.sigma_conflict == pytest.approx(STATUS_CONFLICT_MIN_SIGMA_MIN)
    assert res_past.risk_score_range[1] > res_past.risk_score_range[0]

    # 4. RUNNING(10) + UNKNOWN(10) stays UNKNOWN with status conflict recorded
    res_unk = assess_connection(
        trip, 60, [Report(60, 10, 120, status="RUNNING"), Report(60, 10, 120, status="UNKNOWN")], r2, fog="clear"
    )
    assert res_unk.state == "UNKNOWN"
    assert res_unk.risk_score is None
    assert res_unk.leg1.status_conflict_detected is True
    assert res_unk.leg1.sigma_conflict_status == pytest.approx(STATUS_CONFLICT_MIN_SIGMA_MIN)

    # 5. Continuity across shortfall = 0 under status-only conflict & no drop at shortfall >= 0
    delays = [24.99, 25.0, 25.01]
    pts = [
        assess_connection(
            trip,
            60,
            [Report(60, d, 0, status="RUNNING"), Report(60, d, 0, status="SHORT_TERMINATED", terminated_at="CNB")],
            [Report(60, 0, 0)],
            fog="clear",
        )
        for d in delays
    ]
    assert pts[1].risk_score == pytest.approx(0.5)
    assert pts[0].risk_score < pts[1].risk_score < pts[2].risk_score
    assert abs(pts[2].risk_score_range[0] - pts[0].risk_score_range[0]) < 0.01
    assert abs(pts[2].risk_score_range[1] - pts[0].risk_score_range[1]) < 0.01
    clean_above = assess_connection(trip, 60, [Report(60, 35.0, 0)], [Report(60, 0, 0)], fog="clear")
    st_above = assess_connection(
        trip,
        60,
        [Report(60, 35.0, 0, status="RUNNING"), Report(60, 35.0, 0, status="SHORT_TERMINATED", terminated_at="CNB")],
        [Report(60, 0, 0)],
        fog="clear",
    )
    assert st_above.risk_score == pytest.approx(clean_above.risk_score)


def test_representative_selection_is_deterministic_under_reversed_input_order():
    # leg1: equal delay, different run_left_min -> picks larger run_left_min (200) regardless of order
    a1, b1 = Report(60, 10, 10, source="a"), Report(60, 10, 200, source="b")
    e1_fwd = estimate_train_state(60, [a1, b1], fog="dense", leg="leg1")
    e1_rev = estimate_train_state(60, [b1, a1], fog="dense", leg="leg1")
    assert e1_fwd.mu == pytest.approx(e1_rev.mu)
    assert e1_fwd.run_left_min == pytest.approx(200.0)
    assert e1_fwd.run_left_min == pytest.approx(e1_rev.run_left_min)
    assert e1_fwd.source == e1_rev.source == "b"

    # leg2: equal delay, different run_left_min -> picks smaller run_left_min (10) regardless of order
    e2_fwd = estimate_train_state(60, [a1, b1], fog="dense", leg="leg2")
    e2_rev = estimate_train_state(60, [b1, a1], fog="dense", leg="leg2")
    assert e2_fwd.mu == pytest.approx(e2_rev.mu)
    assert e2_fwd.run_left_min == pytest.approx(10.0)
    assert e2_fwd.source == e2_rev.source == "a"

    # RUNNING vs non-disrupting SHORT_TERMINATED with equal delay -> always picks SHORT_TERMINATED
    r_run = Report(60, 10, 120, status="RUNNING", source="a")
    r_st = Report(60, 10, 120, status="SHORT_TERMINATED", terminated_at="CNB", source="b")
    es_fwd = estimate_train_state(60, [r_run, r_st], fog="clear", transfer_stn="CNB", leg="leg1")
    es_rev = estimate_train_state(60, [r_st, r_run], fog="clear", transfer_stn="CNB", leg="leg1")
    assert es_fwd.operational_status == es_rev.operational_status == TrainStatus.SHORT_TERMINATED.value


# ---------------------------------------------------------------------------
# Phase 3B.2–3B.5 regression tests
# ---------------------------------------------------------------------------


def test_multipoint_theil_sen_resists_single_noisy_drop_and_respects_guards():
    # 4 flat 10-min reports then 1 drop to 0 -> 6/10 pairwise slopes are 0.0 -> median = 0.0 (no optimistic recovery)
    flat_then_drop = [
        Report(0, 10, 200),
        Report(20, 10, 180),
        Report(40, 10, 160),
        Report(60, 10, 140),
        Report(80, 0, 120),
    ]
    est = estimate_train_state(80, flat_then_drop, fog="clear")
    assert est.trend_points_used == 5
    assert est.trend_method == "theil_sen_blended"
    assert est.drift_rate == pytest.approx(0.0)

    # Linear worsening across 4 points (+0.30 min/min)
    rising = [Report(0, 5, 200), Report(20, 11, 180), Report(40, 17, 160), Report(60, 23, 140)]
    est_r = estimate_train_state(60, rising, fog="clear")
    assert est_r.trend_points_used == 4
    assert est_r.drift_rate == pytest.approx(0.15)  # 0.5*0 + 0.5*0.30

    # UNKNOWN gap, None gap, and >120 min gap stop the contiguous trend window
    for gapped in (
        [Report(0, 50, 240), Report(30, status=TrainStatus.UNKNOWN), Report(60, 10, 180), Report(90, 10, 150)],
        [Report(0, 50, 240), Report(30, delay_min=None), Report(60, 10, 180), Report(90, 10, 150)],
        [Report(0, 50, 300), Report(200, 10, 100), Report(230, 10, 70)],
    ):
        eg = estimate_train_state(gapped[-1].t_min, gapped, fog="clear")
        assert eg.trend_points_used == 2
        assert eg.drift_rate == pytest.approx(0.0)

    # Duplicate conflict suppresses trend to prior
    est_dup = estimate_train_state(60, [Report(0, 5, 200), Report(60, 10, 140), Report(60, 20, 140)], fog="moderate")
    assert est_dup.trend_method == "suppressed_anomaly"
    assert est_dup.drift_rate == pytest.approx(FOG_PRESETS["moderate"]["g"])

    # Out-of-order 3-point insertion suppresses negative recovery slope
    est_ooo = estimate_train_state(60, [Report(0, 30, 200), Report(60, 20, 140), Report(30, 25, 170)], fog="clear")
    assert est_ooo.out_of_order_detected is True
    assert est_ooo.drift_rate == pytest.approx(0.0)

    # Span < MIN_RECOVERY_DT_MIN rejects negative recovery
    est_short = estimate_train_state(5, [Report(0, 20, 120), Report(5, 15, 115)], fog="clear")
    assert est_short.drift_rate == pytest.approx(0.0)


def test_correlation_boundaries_default_and_numerical_stability():
    trip = Trip(gap_min=45, mct_min=20, mct_sd_frac=0.0)
    r2 = [Report(60, 0, 120)]

    # Default rho=None equals rho=0.0 and labels source
    r_def = assess_connection(trip, 60, [Report(60, 10, 120)], r2, fog="clear")
    r_zero = assess_connection(trip, 60, [Report(60, 10, 120)], r2, fog="clear", rho=0.0)
    assert r_def.rho_used == 0.0
    assert r_def.rho_source == "default_independent_unverified"
    assert r_zero.rho_source == "caller_supplied"
    assert r_def.risk_score == pytest.approx(r_zero.risk_score)

    # rho = 1.0 with equal sigmas and mct_sd = 0 -> zero variance, no domain error
    assert p_miss(trip, 10.0, 5.0, 0.0, 5.0, rho=1.0) == 0.0   # shortfall = -15
    assert p_miss(trip, 25.0, 5.0, 0.0, 5.0, rho=1.0) == 0.5   # shortfall = 0
    assert p_miss(trip, 30.0, 5.0, 0.0, 5.0, rho=1.0) == 1.0   # shortfall = +5
    # Floating-point rounding check at rho = 1.0 with non-dyadic sigmas
    assert p_miss(trip, 25.0, 0.3, 0.0, 0.3, rho=1.0) == 0.5

    # Shortfall < 0: higher rho shrinks sd -> lower tail risk; Shortfall > 0: higher rho -> higher tail risk
    trip_m = Trip(gap_min=45, mct_min=20, mct_sd_frac=0.1)
    p_neg_m1 = p_miss(trip_m, 15.0, 8.0, 0.0, 8.0, rho=-1.0)
    p_neg_0 = p_miss(trip_m, 15.0, 8.0, 0.0, 8.0, rho=0.0)
    p_neg_p1 = p_miss(trip_m, 15.0, 8.0, 0.0, 8.0, rho=1.0)
    assert p_neg_m1 > p_neg_0 > p_neg_p1

    p_pos_m1 = p_miss(trip_m, 35.0, 8.0, 0.0, 8.0, rho=-1.0)
    p_pos_0 = p_miss(trip_m, 35.0, 8.0, 0.0, 8.0, rho=0.0)
    p_pos_p1 = p_miss(trip_m, 35.0, 8.0, 0.0, 8.0, rho=1.0)
    assert p_pos_p1 > p_pos_0 > p_pos_m1

    # Conflicting reports on both legs do NOT cancel out at rho = 1.0, and no false SAFE
    r1_c = [Report(60, 0, 0), Report(60, 10, 0)]
    r2_c = [Report(60, 0, 0), Report(60, 10, 0)]
    res_c = assess_connection(trip, 60, r1_c, r2_c, fog="clear", rho=1.0)
    assert res_c.base_sd > 0.0
    assert res_c.risk_score_range[0] <= res_c.risk_score <= res_c.risk_score_range[1]
    assert res_c.state != "SAFE"

    # Conditional leg 2 ignores caller-supplied positive rho
    res_cond = assess_connection(trip, 60, [Report(60, 10, 120)], [], fog="clear", rho=0.8)
    assert res_cond.rho_used == 0.0
    assert res_cond.rho_source == "ignored_conditional_leg2"

    # Invalid rho values rejected
    for bad in (-1.01, 1.01, float("nan"), float("inf"), float("-inf"), True, "0.5x"):
        with pytest.raises(ValueError):
            p_miss(trip, 10.0, 5.0, 0.0, 5.0, rho=bad)
        with pytest.raises(ValueError):
            assess_connection(trip, 60, [Report(60, 10, 120)], r2, rho=bad)


def test_continuous_visibility_interpolation_is_smooth_bounded_and_monotone():
    # Clamping at <= 200 m and >= 1200 m
    p_low, src_low = interpolate_fog_params(0.0, "clear")
    assert src_low == "visibility_interpolated"
    assert p_low == FOG_PRESETS["dense"]
    p_200, _ = interpolate_fog_params(200.0, "clear")
    assert p_200 == FOG_PRESETS["dense"]
    p_1200, _ = interpolate_fog_params(1200.0, "dense")
    assert p_1200 == FOG_PRESETS["clear"]
    p_hi, _ = interpolate_fog_params(10000.0, "dense")
    assert p_hi == FOG_PRESETS["clear"]

    # Midpoint interpolation
    p_350, _ = interpolate_fog_params(350.0)
    assert p_350["g"] == pytest.approx(0.5 * (FOG_PRESETS["dense"]["g"] + FOG_PRESETS["moderate"]["g"]))

    # Smoothness across old category boundaries (200, 500, 1000 m) and monotonicity
    trip = Trip(gap_min=45, mct_min=20)
    for boundary in (200.0, 500.0, 1000.0):
        pa, _ = interpolate_fog_params(boundary - 0.1)
        pb, _ = interpolate_fog_params(boundary + 0.1)
        assert abs(pa["g"] - pb["g"]) < 1e-4
        ra = assess_connection(trip, 60, [Report(60, 15, 120)], [Report(60, 0, 120)], visibility_m=boundary - 0.1)
        rb = assess_connection(trip, 60, [Report(60, 15, 120)], [Report(60, 0, 120)], visibility_m=boundary + 0.1)
        assert abs(ra.risk_score - rb.risk_score) < 1e-3

    # Missing visibility uses fallback_fog (never infers dense fog)
    p_none, src_none = interpolate_fog_params(None, fallback_fog="light")
    assert src_none == "preset_fallback"
    assert p_none == FOG_PRESETS["light"]

    # Invalid visibility values rejected
    for bad in (-1.0, float("nan"), float("inf"), True):
        with pytest.raises(ValueError):
            interpolate_fog_params(bad)
        with pytest.raises(ValueError):
            estimate_train_state(60, [], visibility_m=bad)

    # Explicit fog_leg2 with visibility_m_leg2=None does NOT inherit feeder dense visibility
    res = assess_connection(
        trip,
        60,
        [Report(60, 10, 120)],
        [Report(60, 0, 120)],
        fog="dense",
        fog_leg2="light",
        visibility_m=100.0,
        visibility_m_leg2=None,
    )
    assert res.leg1.fog_param_source == "visibility_interpolated"
    assert res.leg2.fog_param_source == "preset_fallback"
    assert res.leg2.visibility_m_used is None




