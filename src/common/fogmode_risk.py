"""Fog Mode — two-train connection-risk engine (pure Python, zero dependencies).

Computes an uncalibrated heuristic connection-risk score based on a Gaussian delay
approximation, alongside explicit operational status, data-quality status, and
staleness uncertainty bounds:

    score = Phi((mu_1 - mu_2 + m - G) / sqrt(sigma_model_1^2 + sigma_model_2_used^2 + sigma_m^2))

IMPORTANT — MODEL ASSUMPTIONS & CALIBRATION DISCLAIMER:
  1. `risk_score` (and `p_miss`) is an *uncalibrated heuristic risk score* in [0, 1],
     NOT an empirically calibrated probability of missing a connection. No historical
     railway delay dataset was used to fit the fog presets, drift weights, or recovery
     caps.
  2. Delay distributions for leg 1 and leg 2 are assumed independent and Gaussian.
  3. Staleness vs. inherent running uncertainty:
     - `sigma_model = sqrt(s0^2 + (a * L)^2)` captures baseline + running uncertainty
       over the full remaining scheduled run time `L = last.run_left_min` at the time of
       the last observed report. Holding `L` fixed guarantees that total uncertainty
       `sigma = sqrt(sigma_model^2 + sigma_stale^2)` is non-decreasing as information
       becomes stale (strictly increasing up to `MAX_STALE_SIGMA_HORIZON_MIN = 360` min,
       then capped so `sigma` and `cautious_eta_delay` remain bounded).
     - Expected delay `mu` multiplies drift `g` by `L` (bounded by remaining scheduled
       running time at the last report), preventing unbounded delay growth when
       `stale > L`.
     - `assess_connection` computes the point `risk_score` using `sigma_model` (excluding
       `sigma_stale`), so `risk_score` does NOT shift toward 0.5 solely from increasing
       uncertainty. Instead, staleness widens `sigma` and `risk_score_range`, and
       degrades `confidence` / raises `uncertainty_level`.
  4. Delay recovery (negative slope):
     - Only computed between the two immediately adjacent latest reports (never across
       an intervening `CANCELLED`, `UNKNOWN`, disrupting `SHORT_TERMINATED`, or
       `delay_min=None` gap, and never across `dt > MAX_SLOPE_GAP_MIN = 120` min).
     - Negative slope requires `dt >= MIN_RECOVERY_DT_MIN = 10` min to suppress
       single-tick noise amplification.
     - Bounded conservatively by fog-dependent heuristic rate `r` (min/min) AND total
       projected recovery cap `max_rec` (minutes).
     - Floored at `min(0.0, last.delay_min)` so a delayed train is never projected to
       arrive early solely from recovery extrapolation.
     - Optimistic negative-drift credit decays linearly to 0 over `stale_threshold_min`
       during feed silence, so the engine does not assume a silent train keeps recovering.
       (When `g >= 0`, `mu` and `risk_score` remain strictly invariant to staleness.)
  5. Missing second-train data & conservative `SAFE` policy:
     - Missing leg-2 reports are NEVER silently converted to confirmed zero delay
       (`mu_conn` remains `None`, `data_status = "MISSING"`).
     - When leg 2 is missing (or `UNKNOWN_STATUS`), `assess_connection` computes a
       conditional feeder-vs-schedule score against `trip.hold_min` with
       `conditional_on_leg2_schedule = True`. To avoid an artificially optimistic score
       when `shortfall < 0` (where zero leg-2 variance would look *more certain* than a
       confirmed on-time train), a fallback `conn_sigma_model` is applied from the fog
       preset; `shortfall >= 0` keeps `conn_sigma_model = 0.0` so missing leg 2 does not
       artificially pull a high-risk score down toward 0.5. `risk_score_range` is widened
       by this missing-leg uncertainty so it is never misleadingly zero-width.
     - Conservative policy: `SAFE` requires fresh, confirmed `RUNNING` status with valid
       delays on **both** trains. When either train is missing or `UNKNOWN_STATUS`, a
       low-score trip is classified as `UNKNOWN` (not `SAFE`), and recovery / `"all clear"`
       notifications are blocked.
  6. Operational disruptions:
     - `CANCELLED` (either train), leg 1 `SHORT_TERMINATED` before the transfer station,
       or leg 2 `SHORT_TERMINATED` (unless explicitly terminating at `trip.dest_stn`
       without terminating before the transfer station) transitions immediately to
       `DISRUPTED` with `risk_score = None` and `mu = None` for the affected train.
     - Conservative assumption: unspecified short-termination station/flag defaults to
       disrupting.
     - A change in `disruption_reason` while already `DISRUPTED` (e.g. `leg1_cancelled`
       -> `both_trains_cancelled`) triggers a fresh disruption alert.
  7. Clock skew & out-of-order reports:
     - `Report` validates `t_min`, `delay_min`, and `run_left_min` for finiteness.
     - `now_min < last.t_min` is flagged as `clock_skew_detected` (clamps `stale` to 0
       and blocks recovery).
     - Non-monotonic `t_min` sequences are sorted stably and flagged as
       `out_of_order_detected`.
  8. Freshness & recovery:
     - Default staleness threshold is `STALE_THRESHOLD_MIN = 45.0` min.
     - Combined staleness across two tracked trains is `max(stale_leg1, stale_leg2)`.
     - Recovery requires at least one newly seen report with a valid numeric `delay_min`,
       both trains in `CONFIRMED_ON_TIME` or `CONFIRMED_DELAYED`, no clock skew, and no
       `UNKNOWN` operational status.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from math import erf, isfinite, sqrt
from typing import List, Optional, Sequence, Tuple

# Uncalibrated heuristic presets (not derived from historical railway data).
FOG_PRESETS = {
    #             drift g  base s0  running-a  stale-b  max-rec-rate r  max-rec-total (min)
    "clear":    {"g": 0.00, "s0": 3.0, "a": 0.03,  "b": 0.10, "r": 0.15, "max_rec": 30.0},
    "light":    {"g": 0.03, "s0": 4.0, "a": 0.04,  "b": 0.20, "r": 0.10, "max_rec": 20.0},
    "moderate": {"g": 0.05, "s0": 4.0, "a": 0.045, "b": 0.25, "r": 0.05, "max_rec": 10.0},
    "dense":    {"g": 0.08, "s0": 4.0, "a": 0.05,  "b": 0.30, "r": 0.02, "max_rec": 5.0},
}

MAX_POSITIVE_SLOPE = 0.30
MIN_RECOVERY_DT_MIN = 10.0
MAX_SLOPE_GAP_MIN = 120.0
STALE_THRESHOLD_MIN = 45.0
MAX_STALE_SIGMA_HORIZON_MIN = 360.0  # 6-hour cap on staleness sigma & cautious ETA growth

PROFILE_MULTIPLIERS = {
    "easy": 0.75,
    "normal": 1.00,
    "slow": 1.50,
}

STATES = ["UNKNOWN", "SAFE", "WATCH", "AT_RISK", "CRITICAL", "DISRUPTED"]
RISK_STATES = ["SAFE", "WATCH", "AT_RISK", "CRITICAL"]
_STATE_RANK = {
    "UNKNOWN": 0,
    "SAFE": 0,
    "WATCH": 1,
    "AT_RISK": 2,
    "CRITICAL": 3,
    "DISRUPTED": 4,
}
ENTER = {"WATCH": 0.20, "AT_RISK": 0.50, "CRITICAL": 0.80}
HYST = 0.10  # must fall this far below the entry threshold + have fresh evidence to step down


class TrainStatus(str, Enum):
    """Explicit operational status of a train."""

    RUNNING = "RUNNING"
    CANCELLED = "CANCELLED"
    SHORT_TERMINATED = "SHORT_TERMINATED"
    UNKNOWN = "UNKNOWN"


class DataStatus(str, Enum):
    """Data-quality and freshness classification for a single train."""

    CONFIRMED_ON_TIME = "CONFIRMED_ON_TIME"
    CONFIRMED_DELAYED = "CONFIRMED_DELAYED"
    STALE = "STALE"
    MISSING = "MISSING"
    UNKNOWN_STATUS = "UNKNOWN_STATUS"
    DISRUPTED = "DISRUPTED"


class UncertaintyLevel(str, Enum):
    """Qualitative uncertainty level for a connection assessment."""

    LOW = "LOW"
    MODERATE = "MODERATE"
    HIGH = "HIGH"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"


class ConfidenceLevel(str, Enum):
    """Qualitative confidence in the reported risk score or state."""

    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    UNAVAILABLE = "UNAVAILABLE"


_STATUS_ALIASES = {
    "running": TrainStatus.RUNNING.value,
    "on_time": TrainStatus.RUNNING.value,
    "ontime": TrainStatus.RUNNING.value,
    "delayed": TrainStatus.RUNNING.value,
    "late": TrainStatus.RUNNING.value,
    "early": TrainStatus.RUNNING.value,
    "right_time": TrainStatus.RUNNING.value,
    "cancelled": TrainStatus.CANCELLED.value,
    "canceled": TrainStatus.CANCELLED.value,
    "short_terminated": TrainStatus.SHORT_TERMINATED.value,
    "short-terminated": TrainStatus.SHORT_TERMINATED.value,
    "shortterminated": TrainStatus.SHORT_TERMINATED.value,
    "partially_cancelled": TrainStatus.SHORT_TERMINATED.value,
    "unknown": TrainStatus.UNKNOWN.value,
}


def normalize_train_status(raw: Optional[str], has_delay: bool = False) -> str:
    """Normalize an operational status string into a canonical `TrainStatus` value.

    If `raw` is omitted (`None` or blank), returns `RUNNING` only when an explicit
    delay reading is present; otherwise returns `UNKNOWN`. Unrecognized non-empty
    status strings always map to `UNKNOWN`.
    """
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return TrainStatus.RUNNING.value if has_delay else TrainStatus.UNKNOWN.value
    if isinstance(raw, TrainStatus):
        return raw.value
    key = str(raw).strip().lower().replace(" ", "_")
    return _STATUS_ALIASES.get(key, TrainStatus.UNKNOWN.value)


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
    gap_min: float                      # sched dep (leg 2) - sched arr (leg 1) at interchange, minutes
    mct_min: float = 20.0               # nominal platform-change time, minutes
    mct_sd_frac: float = 0.25           # transfer-time uncertainty as a fraction of mct_min
    hold_min: float = 0.0               # fallback connecting-train hold when leg-2 reports are absent
    transfer_stn: Optional[str] = None  # optional interchange station code (for short-termination check)
    dest_stn: Optional[str] = None      # optional leg-2 destination station code (for leg-2 short-termination)

    def __post_init__(self) -> None:
        for name, val in (
            ("gap_min", self.gap_min),
            ("mct_min", self.mct_min),
            ("mct_sd_frac", self.mct_sd_frac),
            ("hold_min", self.hold_min),
        ):
            if val is None or isinstance(val, bool) or not isfinite(float(val)):
                raise ValueError(f"{name} must be a finite number")
        if float(self.mct_min) < 0.0:
            raise ValueError("mct_min must be non-negative")
        if float(self.mct_sd_frac) < 0.0:
            raise ValueError("mct_sd_frac must be non-negative")
        if float(self.hold_min) < 0.0:
            raise ValueError("hold_min must be non-negative")


@dataclass
class Report:
    t_min: float                                       # clock time of report (minutes since journey origin)
    delay_min: Optional[float] = None                  # reported delay (minutes; negative = early; None if unavailable)
    run_left_min: Optional[float] = None               # scheduled running minutes still left to the interchange
    source: str = "simulator"                          # e.g. simulator, open-meteo, railradar
    kind: str = "simulated"                            # observed | estimated | forecast | simulated
    status: Optional[str] = None                       # RUNNING | CANCELLED | SHORT_TERMINATED | UNKNOWN (None -> inferred)
    terminated_at: Optional[str] = None                # optional station code if short-terminated
    terminated_before_transfer: Optional[bool] = None  # explicit flag if short-terminated before transfer station

    def __post_init__(self) -> None:
        if not isfinite(self.t_min):
            raise ValueError("t_min must be a finite number")
        if self.delay_min is not None and not isfinite(self.delay_min):
            raise ValueError("delay_min must be a finite number or None")
        if self.run_left_min is not None and not isfinite(self.run_left_min):
            raise ValueError("run_left_min must be a finite number or None")
        self.status = normalize_train_status(self.status, has_delay=self.delay_min is not None)
        if self.terminated_at is not None:
            self.terminated_at = str(self.terminated_at).strip().upper() or None


@dataclass
class TrainEstimate:
    """Structured delay, operational status, and freshness estimate for one train."""

    operational_status: str
    data_status: str
    mu: Optional[float]
    sigma: Optional[float]
    sigma_model: Optional[float]
    sigma_stale: Optional[float]
    stale_min: Optional[float]
    run_left_min: Optional[float]
    drift_rate: Optional[float]
    is_stale: bool
    stale_exceeds_run_left: bool
    run_left_missing: bool = False
    base_run_left_min: Optional[float] = None
    stale_uncertainty_capped: bool = False
    clock_skew_detected: bool = False
    out_of_order_detected: bool = False
    recovery_decayed: bool = False
    terminated_at: Optional[str] = None
    terminated_before_transfer: Optional[bool] = None
    last_report_t: Optional[float] = None
    last_delay_min: Optional[float] = None


@dataclass
class RiskAssessment:
    """Complete connection-risk evaluation with explicit uncertainty and status metadata."""

    state: str
    risk_score: Optional[float]
    risk_score_range: Optional[Tuple[float, float]]
    uncertainty_level: str
    confidence: str
    uncertainty_reasons: Tuple[str, ...]
    data_sufficient: bool
    conditional_on_leg2_schedule: bool
    disrupted: bool
    disruption_reason: Optional[str]
    stale_min: Optional[float]
    stale_min_leg1: Optional[float]
    stale_min_leg2: Optional[float]
    fresh_for_recovery: bool
    leg1: TrainEstimate
    leg2: TrainEstimate
    eta_left_min: float
    base_sd: Optional[float] = None
    stale_sd: Optional[float] = None
    shortfall_min: Optional[float] = None
    conn_sigma_model_used: Optional[float] = None
    mct_sd: float = 0.0
    is_calibrated_probability: bool = False
    risk_score_kind: str = "uncalibrated_heuristic_score"


def is_short_terminated_before_transfer(report: Report, transfer_stn: Optional[str] = None) -> bool:
    """Return True if a leg-1 `SHORT_TERMINATED` report means the train will not reach `transfer_stn`.

    Conservative assumption: when `terminated_before_transfer` is not explicitly specified
    and `terminated_at` does not match `transfer_stn`, returns True.
    """
    if report.status != TrainStatus.SHORT_TERMINATED.value:
        return False
    if report.terminated_before_transfer is not None:
        return bool(report.terminated_before_transfer)
    if transfer_stn and report.terminated_at and report.terminated_at.upper() == transfer_stn.strip().upper():
        return False
    return True


def is_leg2_short_terminated_disrupting(report: Report, dest_stn: Optional[str] = None) -> bool:
    """Return True if a leg-2 `SHORT_TERMINATED` report disrupts the passenger's onward journey.

    Conservative assumption:
      - If `terminated_before_transfer` is explicitly True, leg 2 does not reach the
        transfer station -> True.
      - If `dest_stn` and `terminated_at` are both present and match -> False (reaches
        the passenger's destination).
      - Otherwise -> True (cannot confirm leg 2 will reach the passenger's destination).
    """
    if report.status != TrainStatus.SHORT_TERMINATED.value:
        return False
    if report.terminated_before_transfer is True:
        return True
    if dest_stn and report.terminated_at and report.terminated_at.upper() == dest_stn.strip().upper():
        return False
    return True


def estimate_train_state(
    now_min: float,
    reports: Sequence[Report],
    fog: str = "dense",
    stale_threshold_min: float = STALE_THRESHOLD_MIN,
    transfer_stn: Optional[str] = None,
    dest_stn: Optional[str] = None,
    leg: str = "leg1",
    out_of_order: bool = False,
) -> TrainEstimate:
    """Estimate a single train's operational status, data quality, delay, and uncertainty."""
    if now_min is None or isinstance(now_min, bool) or not isfinite(float(now_min)):
        raise ValueError("now_min must be a finite number")
    if not reports:
        return TrainEstimate(
            operational_status=TrainStatus.UNKNOWN.value,
            data_status=DataStatus.MISSING.value,
            mu=None,
            sigma=None,
            sigma_model=None,
            sigma_stale=None,
            stale_min=None,
            run_left_min=None,
            drift_rate=None,
            is_stale=False,
            stale_exceeds_run_left=False,
            out_of_order_detected=bool(out_of_order),
        )

    out_of_order = bool(out_of_order) or any(
        float(reports[i].t_min) > float(reports[i + 1].t_min) for i in range(len(reports) - 1)
    )
    ordered = sorted(reports, key=lambda r: r.t_min)
    last = ordered[-1]
    raw_stale = float(now_min) - float(last.t_min)
    clock_skew = raw_stale < 0.0
    stale = max(0.0, raw_stale)
    is_stale = stale >= stale_threshold_min

    def _is_disrupting_short(rep: Report) -> bool:
        if leg == "leg2":
            return is_leg2_short_terminated_disrupting(rep, dest_stn=dest_stn)
        return is_short_terminated_before_transfer(rep, transfer_stn=transfer_stn)

    # Operational disruptions — never treated as ordinary delayed trains.
    if last.status == TrainStatus.CANCELLED.value:
        return TrainEstimate(
            operational_status=TrainStatus.CANCELLED.value,
            data_status=DataStatus.DISRUPTED.value,
            mu=None,
            sigma=None,
            sigma_model=None,
            sigma_stale=None,
            stale_min=stale,
            run_left_min=None,
            drift_rate=None,
            is_stale=is_stale,
            stale_exceeds_run_left=False,
            clock_skew_detected=clock_skew,
            out_of_order_detected=out_of_order,
            last_report_t=float(last.t_min),
            last_delay_min=None,
        )

    if last.status == TrainStatus.SHORT_TERMINATED.value and _is_disrupting_short(last):
        return TrainEstimate(
            operational_status=TrainStatus.SHORT_TERMINATED.value,
            data_status=DataStatus.DISRUPTED.value,
            mu=None,
            sigma=None,
            sigma_model=None,
            sigma_stale=None,
            stale_min=stale,
            run_left_min=None,
            drift_rate=None,
            is_stale=is_stale,
            stale_exceeds_run_left=False,
            clock_skew_detected=clock_skew,
            out_of_order_detected=out_of_order,
            terminated_at=last.terminated_at,
            terminated_before_transfer=True if (leg == "leg1" or last.terminated_before_transfer is True) else False,
            last_report_t=float(last.t_min),
            last_delay_min=None,
        )

    if last.status == TrainStatus.UNKNOWN.value:
        return TrainEstimate(
            operational_status=TrainStatus.UNKNOWN.value,
            data_status=DataStatus.UNKNOWN_STATUS.value,
            mu=None,
            sigma=None,
            sigma_model=None,
            sigma_stale=None,
            stale_min=stale,
            run_left_min=None,
            drift_rate=None,
            is_stale=is_stale,
            stale_exceeds_run_left=False,
            clock_skew_detected=clock_skew,
            out_of_order_detected=out_of_order,
            last_report_t=float(last.t_min),
            last_delay_min=last.delay_min,
        )

    # Train is RUNNING (or short-terminated at/after the required station).
    if last.delay_min is None:
        return TrainEstimate(
            operational_status=last.status,
            data_status=DataStatus.MISSING.value,
            mu=None,
            sigma=None,
            sigma_model=None,
            sigma_stale=None,
            stale_min=stale,
            run_left_min=None,
            drift_rate=None,
            is_stale=is_stale,
            stale_exceeds_run_left=False,
            clock_skew_detected=clock_skew,
            out_of_order_detected=out_of_order,
            terminated_at=last.terminated_at,
            terminated_before_transfer=last.terminated_before_transfer,
            last_report_t=float(last.t_min),
            last_delay_min=None,
        )

    p = FOG_PRESETS.get(fog, FOG_PRESETS["dense"])
    run_left_missing = last.run_left_min is None
    base_run_left = max(0.0, float(last.run_left_min)) if last.run_left_min is not None else 0.0
    run_left = max(0.0, base_run_left - stale) if not run_left_missing else None
    stale_exceeds_run_left = (not run_left_missing) and (stale > base_run_left)

    # Compute slope ONLY from the two immediately adjacent latest reports (never across
    # cancellation, unknown-status, missing-delay, or long gaps).
    g = p["g"]
    if len(ordered) >= 2:
        prev = ordered[-2]
        prev_valid = (
            prev.delay_min is not None
            and prev.status in (TrainStatus.RUNNING.value, TrainStatus.SHORT_TERMINATED.value)
            and not _is_disrupting_short(prev)
        )
        if prev_valid:
            dt = float(last.t_min) - float(prev.t_min)
            if 0.0 < dt <= MAX_SLOPE_GAP_MIN:
                slope = (float(last.delay_min) - float(prev.delay_min)) / dt
                if slope >= 0.0:
                    clamped_slope = min(slope, MAX_POSITIVE_SLOPE)
                    g = 0.5 * g + 0.5 * clamped_slope
                elif dt >= MIN_RECOVERY_DT_MIN:
                    # Bounded recovery only when observed over a sufficient interval.
                    clamped_slope = max(slope, -p["r"])
                    g = 0.5 * g + 0.5 * clamped_slope

    # Bound drift horizon by remaining scheduled running time at the last report.
    # For negative drift (recovery), also cap total recovery and decay during feed silence.
    recovery_decayed = False
    if g < 0.0:
        raw_recovery = g * base_run_left  # negative
        capped_recovery = max(-p["max_rec"], raw_recovery)
        if stale > 0.0:
            decay_factor = max(0.0, 1.0 - stale / stale_threshold_min) if stale_threshold_min > 0 else 0.0
            capped_recovery *= decay_factor
            recovery_decayed = True
        min_mu = min(0.0, float(last.delay_min))
        mu = max(min_mu, float(last.delay_min) + capped_recovery)
    else:
        mu = float(last.delay_min) + g * base_run_left

    # Separate inherent running uncertainty (fixed at L) from capped additive staleness uncertainty.
    sigma_model = sqrt(p["s0"] ** 2 + (p["a"] * base_run_left) ** 2)
    stale_uncertainty_capped = stale > MAX_STALE_SIGMA_HORIZON_MIN
    effective_stale = min(stale, MAX_STALE_SIGMA_HORIZON_MIN)
    sigma_stale = p["b"] * effective_stale
    sigma_total = sqrt(sigma_model ** 2 + sigma_stale ** 2)

    if is_stale:
        data_status = DataStatus.STALE.value
    elif float(last.delay_min) <= 0.0:
        data_status = DataStatus.CONFIRMED_ON_TIME.value
    else:
        data_status = DataStatus.CONFIRMED_DELAYED.value

    return TrainEstimate(
        operational_status=last.status,
        data_status=data_status,
        mu=mu,
        sigma=sigma_total,
        sigma_model=sigma_model,
        sigma_stale=sigma_stale,
        stale_min=stale,
        run_left_min=run_left,
        drift_rate=g,
        is_stale=is_stale,
        stale_exceeds_run_left=stale_exceeds_run_left,
        run_left_missing=run_left_missing,
        base_run_left_min=base_run_left if not run_left_missing else None,
        stale_uncertainty_capped=stale_uncertainty_capped,
        clock_skew_detected=clock_skew,
        out_of_order_detected=out_of_order,
        recovery_decayed=recovery_decayed,
        terminated_at=last.terminated_at,
        terminated_before_transfer=False if last.status == TrainStatus.SHORT_TERMINATED.value else None,
        last_report_t=float(last.t_min),
        last_delay_min=float(last.delay_min),
    )


def estimate_train_delay(
    now_min: float,
    reports: Sequence[Report],
    fog: str = "dense",
) -> Tuple[float, float, float]:
    """Return `(mu, sigma, stale_min)` of a running train's delay at the interchange station.

    Raises `ValueError` if `reports` is empty, the train is cancelled/short-terminated
    before the interchange, its status is unknown, or its delay value is missing.
    For full structured handling of those cases, use `estimate_train_state`.
    """
    if not reports:
        raise ValueError("reports must contain at least one Report")
    est = estimate_train_state(now_min, reports, fog=fog)
    if est.mu is None or est.sigma is None or est.stale_min is None:
        raise ValueError(
            f"Cannot estimate delay for train with operational_status={est.operational_status}, "
            f"data_status={est.data_status}"
        )
    return est.mu, est.sigma, est.stale_min


def estimate_arrival_delay(
    now_min: float,
    reports: Sequence[Report],
    fog: str = "dense",
) -> Tuple[float, float]:
    """Backward-compatible wrapper returning `(mu, sigma)` for the feeder train."""
    mu, sigma, _ = estimate_train_delay(now_min, reports, fog)
    return mu, sigma


def _normal_tail(shortfall: float, sd: float) -> float:
    if sd == 0.0:
        if shortfall > 0.0:
            return 1.0
        if shortfall < 0.0:
            return 0.0
        return 0.5
    return phi(shortfall / sd)


def p_miss(
    trip: Trip,
    mu_feeder: float,
    sigma_feeder: float,
    mu_conn: Optional[float] = None,
    sigma_conn: float = 0.0,
) -> float:
    """Compute the uncalibrated Gaussian tail risk score for a connection.

    Note:
      - This is an uncalibrated heuristic score, NOT an empirically calibrated probability.
      - When `mu_conn is None`, the score is evaluated conditionally against `trip.hold_min`
        (scheduled departure baseline). Callers must not interpret that as confirmed zero
        delay; use `assess_connection` for full missing-data and uncertainty tracking.
      - To avoid shifting the score toward 0.5 solely from feed staleness, pass
        `sigma_model` (excluding staleness) rather than staleness-inflated `sigma`.
    """
    m_sd = trip.mct_sd_frac * trip.mct_min
    conn_delay = trip.hold_min if mu_conn is None else mu_conn
    total_sd = sqrt(sigma_feeder ** 2 + sigma_conn ** 2 + m_sd ** 2)
    shortfall = (mu_feeder - conn_delay) + trip.mct_min - trip.gap_min
    return _normal_tail(shortfall, total_sd)


def cautious_eta_delay(mu_feeder: float, sigma_feeder: float, z: float = 0.8416) -> float:
    """80th-percentile (approx.) arrival delay for conservative alternative-train lookup."""
    return mu_feeder + z * sigma_feeder


def next_state(
    prev: str,
    p: Optional[float],
    fresh: bool = True,
    disrupted: bool = False,
    status_unknown: bool = False,
    allow_safe: bool = True,
) -> str:
    """Hysteresis state machine: climbs immediately, descends only with margin + fresh evidence.

    - `disrupted=True` always transitions immediately to `DISRUPTED`.
    - `DISRUPTED` is never entered purely from `p` (even `p == 1.0`).
    - If `p is None` (insufficient data): preserves elevated/disrupted states;
      downgrades `SAFE` to `UNKNOWN` so missing data is never presented as confirmed `SAFE`.
    - `allow_safe=False` (e.g. leg 2 missing or unknown) prevents entering `SAFE`;
      low-score trips become `UNKNOWN` (or stay at elevated state without recovering).
    - If `status_unknown=True` or `fresh=False`, recovery (stepping down) is blocked.
    """
    if disrupted:
        return "DISRUPTED"

    prev_norm = prev if prev in STATES else "UNKNOWN"
    prev_rank = _STATE_RANK[prev_norm]

    if p is None:
        if prev_norm in ("SAFE", "UNKNOWN"):
            return "UNKNOWN"
        return prev_norm

    level = 0
    for i, s in enumerate(RISK_STATES[1:], start=1):
        if p >= ENTER[s]:
            level = i
    target = RISK_STATES[level]

    if target == "SAFE" and not allow_safe:
        # Cannot confirm SAFE without sufficient two-train data.
        if prev_norm in ("SAFE", "UNKNOWN"):
            return "UNKNOWN"
        return prev_norm

    if prev_norm == "DISRUPTED":
        if not fresh or status_unknown:
            return "DISRUPTED"
        return target

    if prev_norm == "UNKNOWN":
        return target

    if level >= prev_rank:
        return target

    if not fresh or status_unknown:
        return prev_norm

    if p < ENTER[prev_norm] - HYST:
        stepped = RISK_STATES[max(level, prev_rank - 1)]
        if stepped == "SAFE" and not allow_safe:
            return prev_norm
        return stepped
    return prev_norm


def _combine_disruption_reason(
    leg1_cancelled: bool,
    leg1_short: bool,
    leg2_cancelled: bool,
    leg2_short: bool,
) -> Optional[str]:
    l1 = "cancelled" if leg1_cancelled else ("short_terminated" if leg1_short else None)
    l2 = "cancelled" if leg2_cancelled else ("short_terminated" if leg2_short else None)
    if l1 == "cancelled" and l2 == "cancelled":
        return "both_trains_cancelled"
    if l1 == "short_terminated" and l2 == "short_terminated":
        return "both_trains_short_terminated"
    if l1 and l2:
        return f"leg1_{l1}_and_leg2_{l2}"
    if l1:
        return f"leg1_{l1}"
    if l2:
        return f"leg2_{l2}"
    return None


def assess_connection(
    trip: Trip,
    now_min: float,
    leg1_reports: Sequence[Report],
    leg2_reports: Sequence[Report] = (),
    fog: str = "dense",
    prev_state: str = "UNKNOWN",
    prev_seen_leg1: Optional[float] = None,
    prev_seen_leg2: Optional[float] = None,
    stale_threshold_min: float = STALE_THRESHOLD_MIN,
    transfer_stn: Optional[str] = None,
    dest_stn: Optional[str] = None,
    leg1_out_of_order: bool = False,
    leg2_out_of_order: bool = False,
) -> RiskAssessment:
    """Evaluate two-train connection risk with explicit operational status and uncertainty.

    Conservative policy: `SAFE` and recovery require fresh, confirmed `RUNNING` status
    with valid numeric delays on **both** trains. When leg 2 is missing or unknown,
    low-score trips are returned as `UNKNOWN` (not `SAFE`) and recovery is blocked.
    """
    if now_min is None or isinstance(now_min, bool) or not isfinite(float(now_min)):
        raise ValueError("now_min must be a finite number")
    stn = transfer_stn or trip.transfer_stn
    dest = dest_stn or trip.dest_stn
    leg1 = estimate_train_state(
        now_min,
        leg1_reports,
        fog=fog,
        stale_threshold_min=stale_threshold_min,
        transfer_stn=stn,
        leg="leg1",
        out_of_order=leg1_out_of_order,
    )
    leg2 = estimate_train_state(
        now_min,
        leg2_reports,
        fog=fog,
        stale_threshold_min=stale_threshold_min,
        dest_stn=dest,
        leg="leg2",
        out_of_order=leg2_out_of_order,
    )

    # Combined staleness: a fresh first-train update must never conceal a stale second train.
    stale1 = leg1.stale_min
    stale2 = leg2.stale_min
    if stale1 is not None and stale2 is not None:
        stale_min: Optional[float] = max(stale1, stale2)
    elif stale1 is not None:
        stale_min = stale1
    else:
        stale_min = stale2

    confirmed_states = (DataStatus.CONFIRMED_ON_TIME.value, DataStatus.CONFIRMED_DELAYED.value)
    leg1_confirmed = leg1.data_status in confirmed_states
    leg2_confirmed = leg2.data_status in confirmed_states

    # Only newly seen reports with a valid numeric delay count as new recovery evidence.
    leg1_new_valid = (
        leg1_confirmed
        and leg1.last_report_t is not None
        and (prev_seen_leg1 is None or leg1.last_report_t > prev_seen_leg1)
    )
    leg2_new_valid = (
        leg2_confirmed
        and leg2.last_report_t is not None
        and (prev_seen_leg2 is None or leg2.last_report_t > prev_seen_leg2)
    )
    has_new_valid_report = leg1_new_valid or leg2_new_valid
    status_unknown = (
        leg1.data_status == DataStatus.UNKNOWN_STATUS.value
        or leg2.data_status == DataStatus.UNKNOWN_STATUS.value
    )
    any_clock_skew = leg1.clock_skew_detected or leg2.clock_skew_detected
    both_verified = leg1_confirmed and leg2_confirmed and not status_unknown and not any_clock_skew
    fresh_for_recovery = has_new_valid_report and both_verified

    eta_left = leg1.run_left_min if leg1.run_left_min is not None else 0.0
    m_sd = trip.mct_sd_frac * trip.mct_min

    # Check deterministic operational disruptions on BOTH trains first.
    leg1_cancelled = leg1.operational_status == TrainStatus.CANCELLED.value
    leg2_cancelled = leg2.operational_status == TrainStatus.CANCELLED.value
    leg1_short = (
        leg1.operational_status == TrainStatus.SHORT_TERMINATED.value
        and leg1.data_status == DataStatus.DISRUPTED.value
    )
    leg2_short = (
        leg2.operational_status == TrainStatus.SHORT_TERMINATED.value
        and leg2.data_status == DataStatus.DISRUPTED.value
    )
    disruption_reason = _combine_disruption_reason(
        leg1_cancelled, leg1_short, leg2_cancelled, leg2_short
    )

    if disruption_reason is not None:
        reasons: List[str] = []
        if (leg1_cancelled or leg1_short) and leg1.is_stale:
            reasons.append("leg1_disruption_report_stale")
        if (leg2_cancelled or leg2_short) and leg2.is_stale:
            reasons.append("leg2_disruption_report_stale")
        if leg1.clock_skew_detected:
            reasons.append("leg1_clock_skew")
        if leg2.clock_skew_detected:
            reasons.append("leg2_clock_skew")
        if leg1.out_of_order_detected:
            reasons.append("leg1_out_of_order_reports")
        if leg2.out_of_order_detected:
            reasons.append("leg2_out_of_order_reports")
        return RiskAssessment(
            state="DISRUPTED",
            risk_score=None,
            risk_score_range=None,
            uncertainty_level=UncertaintyLevel.MODERATE.value if reasons else UncertaintyLevel.LOW.value,
            confidence=ConfidenceLevel.MEDIUM.value if reasons else ConfidenceLevel.HIGH.value,
            uncertainty_reasons=tuple(reasons),
            data_sufficient=False,
            conditional_on_leg2_schedule=False,
            disrupted=True,
            disruption_reason=disruption_reason,
            stale_min=stale_min,
            stale_min_leg1=stale1,
            stale_min_leg2=stale2,
            fresh_for_recovery=False,
            leg1=leg1,
            leg2=leg2,
            eta_left_min=eta_left,
            mct_sd=m_sd,
        )

    # Collect uncertainty reasons.
    reasons = []
    for prefix, est, past_label in (
        ("leg1", leg1, "leg1_stale_past_scheduled_arrival"),
        ("leg2", leg2, "leg2_stale_past_scheduled_departure"),
    ):
        if est.data_status == DataStatus.MISSING.value:
            reasons.append(f"{prefix}_data_missing")
        elif est.data_status == DataStatus.UNKNOWN_STATUS.value:
            reasons.append(f"{prefix}_status_unknown")
        elif est.is_stale:
            reasons.append(f"{prefix}_stale")
        if est.stale_exceeds_run_left:
            reasons.append(past_label)
        if est.run_left_missing:
            reasons.append(f"{prefix}_run_left_missing")
        if est.stale_uncertainty_capped:
            reasons.append(f"{prefix}_stale_uncertainty_capped")
        if est.clock_skew_detected:
            reasons.append(f"{prefix}_clock_skew")
        if est.out_of_order_detected:
            reasons.append(f"{prefix}_out_of_order_reports")
        if est.recovery_decayed:
            reasons.append(f"{prefix}_recovery_decayed_by_staleness")

    # Cannot compute a connection score without a leg-1 delay estimate.
    if leg1.mu is None or leg1.sigma_model is None or leg1.sigma_stale is None:
        state = next_state(
            prev_state,
            None,
            fresh=False,
            disrupted=False,
            status_unknown=status_unknown,
            allow_safe=False,
        )
        return RiskAssessment(
            state=state,
            risk_score=None,
            risk_score_range=None,
            uncertainty_level=UncertaintyLevel.INSUFFICIENT_DATA.value,
            confidence=ConfidenceLevel.UNAVAILABLE.value,
            uncertainty_reasons=tuple(reasons),
            data_sufficient=False,
            conditional_on_leg2_schedule=False,
            disrupted=False,
            disruption_reason=None,
            stale_min=stale_min,
            stale_min_leg1=stale1,
            stale_min_leg2=stale2,
            fresh_for_recovery=False,
            leg1=leg1,
            leg2=leg2,
            eta_left_min=eta_left,
            mct_sd=m_sd,
        )

    conditional_on_leg2 = leg2.mu is None
    conn_mu = trip.hold_min if conditional_on_leg2 else leg2.mu
    shortfall = (leg1.mu - conn_mu) + trip.mct_min - trip.gap_min

    p_fog = FOG_PRESETS.get(fog, FOG_PRESETS["dense"])
    if conditional_on_leg2:
        # Fallback uncertainty using only known fog preset + leg1 horizon (no invented history).
        l1_horizon = leg1.base_run_left_min if leg1.base_run_left_min is not None else 0.0
        fallback_conn_sd = sqrt(
            p_fog["s0"] ** 2 + (p_fog["a"] * (l1_horizon + max(0.0, float(trip.gap_min)))) ** 2
        )
        # Apply fallback when shortfall < 0 so missing leg 2 is never more optimistic than
        # confirmed on-time leg 2; keep 0.0 when shortfall >= 0 to avoid pulling high risk down.
        conn_sigma_model_used = fallback_conn_sd if shortfall < 0.0 else 0.0
        # Always include fallback uncertainty in the range band so missing leg 2 is never zero-width.
        conn_sigma_range = fallback_conn_sd
    else:
        conn_sigma_model_used = 0.0 if leg2.sigma_model is None else leg2.sigma_model
        conn_sigma_range = 0.0 if leg2.sigma_stale is None else leg2.sigma_stale

    base_sd = sqrt(leg1.sigma_model ** 2 + conn_sigma_model_used ** 2 + m_sd ** 2)
    stale_sd = sqrt(leg1.sigma_stale ** 2 + conn_sigma_range ** 2)

    score = _normal_tail(shortfall, base_sd)
    if stale_sd == 0.0:
        score_range: Tuple[float, float] = (score, score)
    else:
        score_range = (
            _normal_tail(shortfall - stale_sd, base_sd),
            _normal_tail(shortfall + stale_sd, base_sd),
        )

    state = next_state(
        prev_state,
        score,
        fresh=fresh_for_recovery,
        disrupted=False,
        status_unknown=status_unknown,
        allow_safe=both_verified,
    )

    high_uncertainty = (
        leg1.is_stale
        or leg2.is_stale
        or leg2.data_status == DataStatus.UNKNOWN_STATUS.value
        or leg1.stale_exceeds_run_left
        or leg2.stale_exceeds_run_left
        or any_clock_skew
    )
    if high_uncertainty:
        uncertainty_level = UncertaintyLevel.HIGH.value
        confidence = ConfidenceLevel.LOW.value
    elif reasons or (stale_min is not None and stale_min >= stale_threshold_min * 0.5):
        uncertainty_level = UncertaintyLevel.MODERATE.value
        confidence = ConfidenceLevel.MEDIUM.value
    else:
        uncertainty_level = UncertaintyLevel.LOW.value
        confidence = ConfidenceLevel.HIGH.value

    data_sufficient = both_verified and not leg1.run_left_missing and not leg2.run_left_missing

    return RiskAssessment(
        state=state,
        risk_score=score,
        risk_score_range=score_range,
        uncertainty_level=uncertainty_level,
        confidence=confidence,
        uncertainty_reasons=tuple(reasons),
        data_sufficient=data_sufficient,
        conditional_on_leg2_schedule=conditional_on_leg2,
        disrupted=False,
        disruption_reason=None,
        stale_min=stale_min,
        stale_min_leg1=stale1,
        stale_min_leg2=stale2,
        fresh_for_recovery=fresh_for_recovery,
        leg1=leg1,
        leg2=leg2,
        eta_left_min=eta_left,
        base_sd=base_sd,
        stale_sd=stale_sd,
        shortfall_min=shortfall,
        conn_sigma_model_used=conn_sigma_model_used,
        mct_sd=m_sd,
    )


def should_alert(
    alerted_state: str,
    new_state: str,
    p: Optional[float],
    last_alert_p: Optional[float],
    now_min: float,
    last_alert_t: Optional[float],
    stale_min: Optional[float],
    eta_left_min: float = 0.0,
    horizon: float = 180.0,
    cooldown: float = 15.0,
    delta: float = 0.15,
    fresh: bool = True,
    stale_threshold_min: float = STALE_THRESHOLD_MIN,
    status_unknown: bool = False,
    disruption_reason: Optional[str] = None,
    last_disruption_reason: Optional[str] = None,
    conditional_on_leg2_schedule: bool = False,
) -> Tuple[bool, str]:
    """Decide whether to notify the passenger now.

    `alerted_state` is the last state the passenger was notified about.
    """
    alerted_rank = _STATE_RANK.get(alerted_state, 0)
    new_rank = _STATE_RANK.get(new_state, 0)
    since_last = now_min - last_alert_t if last_alert_t is not None else 1e9

    # R0: immediate disruption alert (never blocked by horizon gate or cooldown).
    # Also fires when the disruption reason changes (e.g. leg1_cancelled -> both_trains_cancelled).
    if new_state == "DISRUPTED":
        if alerted_state != "DISRUPTED":
            reason = f"disrupted: {disruption_reason}" if disruption_reason else "escalated to DISRUPTED"
            return True, reason
        if disruption_reason and last_disruption_reason and disruption_reason != last_disruption_reason:
            return True, f"disrupted: {disruption_reason}"
        return False, ""

    # R0b: disruption cleared on fresh evidence while train is still delayed (not yet SAFE)
    if (
        alerted_state == "DISRUPTED"
        and new_state in ("WATCH", "AT_RISK", "CRITICAL")
        and fresh
        and not status_unknown
    ):
        return True, f"disruption cleared - now {new_state}"

    # R5: suppress first speculative alert > 3 h out unless CRITICAL (>= 0.80)
    if (
        p is not None
        and eta_left_min > horizon
        and p < ENTER["CRITICAL"]
        and new_state in ("WATCH", "AT_RISK")
        and alerted_state in ("SAFE", "UNKNOWN")
    ):
        return False, "too early to alert"

    # R1: immediate escalation (never blocked by cooldown)
    if new_rank > alerted_rank and new_state in ("WATCH", "AT_RISK", "CRITICAL"):
        return True, f"escalated to {new_state}"

    # R3: material *increase* in risk while at or above the alerted high-risk state.
    # Never fires on falling risk or while stepping down from a higher alerted state.
    if (
        new_state in ("AT_RISK", "CRITICAL")
        and new_rank >= alerted_rank
        and p is not None
        and last_alert_p is not None
        and last_alert_t is not None
    ):
        if (p - last_alert_p) >= delta and (now_min - last_alert_t) >= cooldown:
            return True, "risk increased materially"

    # R7: advisory when either train's operational status is explicitly UNKNOWN (max once per 60 min)
    if status_unknown and since_last >= 60.0:
        return True, "train operational status unknown - verify live"

    # R4: stale-data / running-blind warning (accounts for combined two-train staleness)
    if new_state in ("WATCH", "AT_RISK", "CRITICAL") and stale_min is not None and stale_min >= stale_threshold_min:
        if since_last >= 60.0:
            return True, "feed silent - running blind"

    # R6: meaningful all-clear after prior warning (requires fresh, verified two-train evidence)
    if (
        alerted_state in ("WATCH", "AT_RISK", "CRITICAL", "DISRUPTED")
        and new_state == "SAFE"
        and fresh
        and not status_unknown
        and not conditional_on_leg2_schedule
        and p is not None
        and stale_min is not None
        and stale_min < stale_threshold_min
    ):
        return True, "all clear"

    return False, ""
