"""Unit tests for the Fog Mode two-train probabilistic risk engine and alert policy."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest
from common.fogmode_risk import (
    Report,
    Trip,
    cautious_eta_delay,
    classify_visibility_m,
    estimate_arrival_delay,
    estimate_train_delay,
    next_state,
    p_miss,
    should_alert,
)


def test_exact_buffer_no_uncertainty_is_half():
    trip = Trip(gap_min=45, mct_min=20, mct_sd_frac=0.0)
    assert p_miss(trip, mu_feeder=25.0, sigma_feeder=0.0) == pytest.approx(0.5)


def test_delay_far_below_and_above_buffer():
    trip = Trip(gap_min=45, mct_min=20)
    assert p_miss(trip, mu_feeder=2.0, sigma_feeder=5.0) < 0.05
    assert p_miss(trip, mu_feeder=55.0, sigma_feeder=5.0) > 0.95


def test_staleness_widens_uncertainty_and_raises_early_risk():
    trip = Trip(gap_min=45, mct_min=20)
    # When mu < buffer (25), wider sigma pushes tail probability above the buffer
    rep = [Report(t_min=60, delay_min=15, run_left_min=120)]
    mu_fresh, sd_fresh, stale_fresh = estimate_train_delay(60, rep, fog="dense")
    mu_stale, sd_stale, stale_stale = estimate_train_delay(120, rep, fog="dense")
    assert stale_fresh == 0.0
    assert stale_stale == 60.0
    assert sd_stale > sd_fresh
    assert p_miss(trip, 18.0, sd_stale) > p_miss(trip, 18.0, sd_fresh)


def test_two_train_connecting_delay_reduces_miss_probability():
    trip = Trip(gap_min=45, mct_min=20)
    p_fixed_leg2 = p_miss(trip, mu_feeder=35.0, sigma_feeder=8.0)
    p_delayed_leg2 = p_miss(trip, mu_feeder=35.0, sigma_feeder=8.0, mu_conn=25.0, sigma_conn=6.0)
    assert p_fixed_leg2 > 0.75
    assert p_delayed_leg2 < 0.25


def test_cautious_eta_delay():
    assert cautious_eta_delay(30.0, 10.0) == pytest.approx(38.416, rel=1e-3)


def test_visibility_classification():
    assert classify_visibility_m(1500) == "clear"
    assert classify_visibility_m(700) == "light"
    assert classify_visibility_m(300) == "moderate"
    assert classify_visibility_m(120) == "dense"
    assert classify_visibility_m(None) == "light"


def test_hysteresis_prevents_flapping_and_no_news_no_descent():
    # Climb to AT_RISK at 0.51
    s = next_state("SAFE", 0.51, fresh=True)
    assert s == "AT_RISK"
    # Oscillate just below 0.50 -> stays AT_RISK
    assert next_state(s, 0.47, fresh=True) == "AT_RISK"
    assert next_state(s, 0.42, fresh=True) == "AT_RISK"
    # Falls well below (0.35 < 0.40) WITHOUT fresh report -> stays AT_RISK
    assert next_state(s, 0.35, fresh=False) == "AT_RISK"
    # Falls below 0.40 WITH fresh report -> steps down to WATCH
    assert next_state(s, 0.35, fresh=True) == "WATCH"


def test_alert_policy_rules():
    # R5: Horizon gate suppresses speculative alert > 180 min out if p < 0.80
    ok, why = should_alert("SAFE", "AT_RISK", 0.60, None, 30, None, 0, eta_left_min=210)
    assert not ok and "early" in why

    # R1: Escalation fires immediately inside horizon
    ok, why = should_alert("SAFE", "AT_RISK", 0.60, None, 60, None, 0, eta_left_min=150)
    assert ok and "AT_RISK" in why

    # R3: Cooldown suppresses non-escalation repeat within 15 min
    ok, _ = should_alert("AT_RISK", "AT_RISK", 0.78, 0.60, 70, 60, 0, eta_left_min=140)
    assert not ok

    # R3: After cooldown, >= 0.15 shift fires
    ok, why = should_alert("AT_RISK", "AT_RISK", 0.78, 0.60, 80, 60, 0, eta_left_min=130)
    assert ok and "materially" in why

    # R4: Stale feed >= 45 min fires blind alert (max once per 60 min)
    ok, why = should_alert("AT_RISK", "AT_RISK", 0.65, 0.60, 150, 80, stale_min=50, eta_left_min=90)
    assert ok and "silent" in why
    ok2, _ = should_alert("AT_RISK", "AT_RISK", 0.65, 0.65, 170, 150, stale_min=70, eta_left_min=70)
    assert not ok2

    # R6: All clear
    ok, why = should_alert("AT_RISK", "SAFE", 0.08, 0.65, 180, 150, stale_min=0, eta_left_min=60)
    assert ok and why == "all clear"
