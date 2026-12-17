"""Fog Mode — two-train connection-risk engine (pure Python, zero dependencies).

Models the probability that a passenger misses a connecting train at an interchange:

    P(miss) = P(feeder_delay - connecting_delay + transfer_time > scheduled_gap)
            = Phi((mu_1 - mu_2 + m - G) / sqrt(sigma_1^2 + sigma_2^2 + sigma_m^2))

where:
  - (mu_1, sigma_1) is the feeder train's estimated arrival delay distribution at the interchange
  - (mu_2, sigma_2) is the connecting train's estimated departure delay distribution (defaults to hold_min, 0)
  - (m, sigma_m)    is the platform-change (minimum connection) time distribution
  - G               is scheduled departure of leg 2 minus scheduled arrival of leg 1 (minutes)
"""
from __future__ import annotations

from dataclasses import dataclass
from math import erf, sqrt
from typing import Optional, Sequence, Tuple

FOG_PRESETS = {
    #             drift g  base s0  running-sigma a  stale-sigma b
    "clear":    {"g": 0.00, "s0": 3.0, "a": 0.03, "b": 0.10},
    "light":    {"g": 0.03, "s0": 4.0, "a": 0.04, "b": 0.20},
    "moderate": {"g": 0.05, "s0": 4.0, "a": 0.045, "b": 0.25},
    "dense":    {"g": 0.08, "s0": 4.0, "a": 0.05, "b": 0.30},
}

PROFILE_MULTIPLIERS = {
    "easy": 0.75,
    "normal": 1.00,
    "slow": 1.50,
}

STATES = ["SAFE", "WATCH", "AT_RISK", "CRITICAL"]
ENTER = {"WATCH": 0.20, "AT_RISK": 0.50, "CRITICAL": 0.80}
HYST = 0.10  # must fall this far below the entry threshold + have a fresh report to step down


def phi(z: float) -> float:
    """Standard normal cumulative distribution function."""
    return 0.5 * (1.0 + erf(z / sqrt(2.0)))


def classify_visibility_m(visibility_m: Optional[float]) -> str:
    """Map meteorological visibility (meters) to an initial fog category."""
    if visibility_m is None:
        return "light"
    if visibility_m > 1000:
        return "clear"
    if visibility_m >= 500:
        return "light"
    if visibility_m >= 200:
        return "moderate"
    return "dense"


@dataclass
class Trip:
    gap_min: float             # sched dep (leg 2) - sched arr (leg 1) at interchange, minutes
    mct_min: float = 20.0      # nominal platform-change time, minutes
    mct_sd_frac: float = 0.25  # transfer-time uncertainty as a fraction of mct_min
    hold_min: float = 0.0      # fallback connecting-train hold when leg-2 reports are absent


@dataclass
class Report:
    t_min: float               # clock time of report (minutes since journey origin)
    delay_min: float           # reported delay (minutes; negative = early)
    run_left_min: float        # scheduled running minutes still left to the interchange
    source: str = "simulator"  # e.g. simulator, open-meteo, railradar
    kind: str = "simulated"    # observed | estimated | forecast | simulated


def estimate_train_delay(
    now_min: float,
    reports: Sequence[Report],
    fog: str = "dense",
) -> Tuple[float, float, float]:
    """Return (mu, sigma, stale_min) of a train's delay at the interchange station."""
    if not reports:
        raise ValueError("reports must contain at least one Report")

    p = FOG_PRESETS.get(fog, FOG_PRESETS["dense"])
    last = reports[-1]
    stale = max(0.0, now_min - last.t_min)
    run_left = max(0.0, last.run_left_min - stale)

    g = p["g"]
    if len(reports) >= 2:
        prev = reports[-2]
        dt = last.t_min - prev.t_min
        if dt > 0:
            slope = (last.delay_min - prev.delay_min) / dt
            g = 0.5 * g + 0.5 * min(max(slope, 0.0), 0.30)

    mu = last.delay_min + g * (run_left + stale)
    sigma = sqrt(p["s0"] ** 2 + (p["a"] * run_left) ** 2 + (p["b"] * stale) ** 2)
    return mu, sigma, stale


def estimate_arrival_delay(
    now_min: float,
    reports: Sequence[Report],
    fog: str = "dense",
) -> Tuple[float, float]:
    """Backward-compatible wrapper returning (mu, sigma) for the feeder train."""
    mu, sigma, _ = estimate_train_delay(now_min, reports, fog)
    return mu, sigma


def p_miss(
    trip: Trip,
    mu_feeder: float,
    sigma_feeder: float,
    mu_conn: Optional[float] = None,
    sigma_conn: float = 0.0,
) -> float:
    """Compute P(miss) supporting both single-train and independent two-train tracking."""
    m_sd = trip.mct_sd_frac * trip.mct_min
    conn_delay = trip.hold_min if mu_conn is None else mu_conn
    total_sd = sqrt(sigma_feeder ** 2 + sigma_conn ** 2 + m_sd ** 2)
    shortfall = (mu_feeder - conn_delay) + trip.mct_min - trip.gap_min
    if total_sd == 0.0:
        if shortfall > 0:
            return 1.0
        if shortfall < 0:
            return 0.0
        return 0.5
    return phi(shortfall / total_sd)


def cautious_eta_delay(mu_feeder: float, sigma_feeder: float, z: float = 0.8416) -> float:
    """80th-percentile (approx.) arrival delay for conservative alternative-train lookup."""
    return mu_feeder + z * sigma_feeder


def next_state(prev: str, p: float, fresh: bool = True) -> str:
    """Hysteresis state machine: climbs immediately, descends only with margin + fresh report."""
    level = 0
    for i, s in enumerate(STATES[1:], start=1):
        if p >= ENTER[s]:
            level = i
    prev_i = STATES.index(prev)
    if level >= prev_i:
        return STATES[level]
    if not fresh:
        return prev
    if p < ENTER[prev] - HYST:
        return STATES[max(level, prev_i - 1)]
    return prev


def should_alert(
    alerted_state: str,
    new_state: str,
    p: float,
    last_alert_p: Optional[float],
    now_min: float,
    last_alert_t: Optional[float],
    stale_min: float,
    eta_left_min: float = 0.0,
    horizon: float = 180.0,
    cooldown: float = 15.0,
    delta: float = 0.15,
) -> Tuple[bool, str]:
    """Decide whether to notify the passenger now.

    `alerted_state` is the last state the passenger was notified about.
    """
    # R5: suppress first speculative alert > 3 h out unless CRITICAL (>= 0.80)
    if eta_left_min > horizon and p < 0.80 and new_state != "SAFE" and alerted_state == "SAFE":
        return False, "too early to alert"

    # R1: immediate escalation (never blocked by cooldown)
    if STATES.index(new_state) > STATES.index(alerted_state) and new_state != "SAFE":
        return True, f"escalated to {new_state}"

    # R3: material probability shift while AT_RISK / CRITICAL
    if new_state in ("AT_RISK", "CRITICAL") and last_alert_p is not None and last_alert_t is not None:
        if abs(p - last_alert_p) >= delta and (now_min - last_alert_t) >= cooldown:
            return True, "risk changed materially"

    # R4: stale-data / running-blind warning
    if new_state != "SAFE" and stale_min >= 45.0:
        since_last = now_min - last_alert_t if last_alert_t is not None else 1e9
        if since_last >= 60.0:
            return True, "feed silent - running blind"

    # R6: all-clear after prior warning
    if alerted_state != "SAFE" and new_state == "SAFE":
        return True, "all clear"

    return False, ""
