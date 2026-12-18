"""Fog Mode — two-train connection-risk engine (pure Python, zero dependencies).

Computes an uncalibrated heuristic connection-risk score based on a Gaussian delay
approximation, alongside explicit operational status, data-quality status, and
staleness uncertainty bounds:

    score = Phi((mu_1 - mu_2 + m - G) / sqrt(sigma_model_1^2 + sigma_model_2_used^2 + sigma_m^2))

IMPORTANT — MODEL ASSUMPTIONS & CALIBRATION DISCLAIMER:
  1. `risk_score` (and `p_miss`) is an *uncalibrated heuristic risk score* in [0, 1],
     NOT an empirically calibrated probability of missing a connection. An optional
     variance-weighted Empirical-Bayes historical prior blend (`blend_historical_prior`,
     capped at `MAX_HISTORICAL_PRIOR_WEIGHT = 0.30` and fit strictly on the `train` split
     of `pjay-in/indian-railways-delays`, `2026-10-10_`, CC BY 4.0) may adjust `mu` and
     widen `sigma` when a live leg is stale or far out; the fog presets, drift weights,
     and recovery caps remain uncalibrated heuristics.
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

from dataclasses import dataclass, replace
from enum import Enum
from math import erf, isfinite, sqrt
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

# Semantic version of the risk-engine logic (metadata only; recorded on every prospective snapshot).
MODEL_VERSION = "fogmode-risk-3.6.0"

# Maximum Empirical-Bayes blend weight for historical arrival-delay priors (selected on val split).
MAX_HISTORICAL_PRIOR_WEIGHT = 0.30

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
TREND_WINDOW_REPORTS = 5  # recent contiguous valid distinct-timestamp reports for Theil-Sen slope
STALE_THRESHOLD_MIN = 45.0
MAX_STALE_SIGMA_HORIZON_MIN = 360.0  # 6-hour cap on staleness sigma & cautious ETA growth

# Uncalibrated piecewise-linear visibility anchor knots (meters -> FOG_PRESETS key).
# Visibility <= 200 m clamps to dense; >= 1200 m clamps to clear.
VISIBILITY_KNOTS: Tuple[Tuple[float, str], ...] = (
    (200.0, "dense"),
    (500.0, "moderate"),
    (1000.0, "light"),
    (1200.0, "clear"),
)

# Uncalibrated heuristic thresholds for contradictory / oscillating report detection.
DUPLICATE_CONFLICT_TOL_MIN = 0.0   # differing delay (> tol) or status at identical t_min
IMPLAUSIBLE_JUMP_RATE_UP = 1.5     # min added delay per elapsed min
IMPLAUSIBLE_JUMP_RATE_DOWN = 1.0   # min recovered delay per elapsed min
IMPLAUSIBLE_JUMP_ABS_MIN = 15.0    # minimum |delta_delay| to flag an implausible jump
OSCILLATION_MIN_STEP_MIN = 10.0    # ignore small fluctuations below this amplitude
OSCILLATION_MIN_REVERSALS = 2      # require >= 2 direction reversals (e.g. up-down-up)
OSCILLATION_WINDOW_REPORTS = 6     # trailing contiguous valid reports inspected
CONSISTENT_CLEAR_COUNT = 3         # consecutive post-anomaly consistent transitions/reports needed to clear flags
STATUS_CONFLICT_MIN_SIGMA_MIN = 5.0  # uncalibrated heuristic sigma floor (min) when a status/null conflict has zero numeric spread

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


def interpolate_fog_params(
    visibility_m: Optional[float],
    fallback_fog: str = "dense",
) -> Tuple[Dict[str, float], str]:
    """Return `(params, source)` using continuous piecewise-linear visibility interpolation.

    - When `visibility_m is None`, returns the configured `FOG_PRESETS[fallback_fog]`
      with `source="preset_fallback"` (never infers dense fog from missing weather).
    - Rejects booleans, non-finite values (`NaN`/`Infinity`), and negative visibilities.
    - Clamps `<= 200 m` to `dense` and `>= 1200 m` to `clear`.
    - All parameters (`g, s0, a, b, r, max_rec`) are uncalibrated heuristics and remain
      continuous and monotone across visibility boundaries.
    """
    if visibility_m is None:
        base = FOG_PRESETS.get(fallback_fog, FOG_PRESETS["dense"])
        return dict(base), "preset_fallback"
    if isinstance(visibility_m, bool):
        raise ValueError("visibility_m must be a finite non-negative number or None")
    try:
        v = float(visibility_m)
    except (TypeError, ValueError) as exc:
        raise ValueError("visibility_m must be a finite non-negative number or None") from exc
    if not isfinite(v) or v < 0.0:
        raise ValueError("visibility_m must be a finite non-negative number or None")

    first_v, first_k = VISIBILITY_KNOTS[0]
    if v <= first_v:
        return dict(FOG_PRESETS[first_k]), "visibility_interpolated"
    last_v, last_k = VISIBILITY_KNOTS[-1]
    if v >= last_v:
        return dict(FOG_PRESETS[last_k]), "visibility_interpolated"

    for (v0, k0), (v1, k1) in zip(VISIBILITY_KNOTS, VISIBILITY_KNOTS[1:]):
        if v0 <= v <= v1:
            w = (v - v0) / (v1 - v0)
            p0, p1 = FOG_PRESETS[k0], FOG_PRESETS[k1]
            return {key: p0[key] + w * (p1[key] - p0[key]) for key in p0}, "visibility_interpolated"
    return dict(FOG_PRESETS[last_k]), "visibility_interpolated"


def _validate_rho(rho: Optional[float]) -> Optional[float]:
    """Validate feeder/connecting delay correlation `rho` is `None` or finite in `[-1, 1]`."""
    if rho is None:
        return None
    if isinstance(rho, bool):
        raise ValueError("rho must be a finite number in [-1, 1]")
    try:
        val = float(rho)
    except (TypeError, ValueError) as exc:
        raise ValueError("rho must be a finite number in [-1, 1]") from exc
    if not isfinite(val) or val < -1.0 or val > 1.0:
        raise ValueError("rho must be a finite number in [-1, 1]")
    return val


def _diff_sd(sigma1: float, sigma2: float, rho_val: float, m_sd: float) -> float:
    """Return `sqrt(max(0, sigma1^2 + sigma2^2 - 2*rho*sigma1*sigma2) + m_sd^2)`.

    Uses `max(0.0, ...)` so floating-point rounding at `rho = 1, sigma1 == sigma2`
    cannot yield negative variance.
    """
    diff_var = max(0.0, sigma1 * sigma1 + sigma2 * sigma2 - 2.0 * rho_val * sigma1 * sigma2)
    return sqrt(diff_var + m_sd * m_sd)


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
    contradictory_reports_detected: bool = False
    oscillating_reports_detected: bool = False
    duplicate_conflict_detected: bool = False
    status_conflict_detected: bool = False
    implausible_jump_detected: bool = False
    sigma_conflict: float = 0.0
    sigma_conflict_numeric: float = 0.0
    sigma_conflict_status: float = 0.0
    source: Optional[str] = None
    kind: Optional[str] = None
    trend_points_used: int = 0
    trend_method: str = "prior_only"
    fog_param_source: str = "preset_fallback"
    visibility_m_used: Optional[float] = None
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
    rho_used: float = 0.0
    rho_source: str = "default_independent_unverified"
    is_calibrated_probability: bool = False
    risk_score_kind: str = "uncalibrated_heuristic_score"
    leg1_prior_weight: float = 0.0
    leg1_live_mu: Optional[float] = None
    leg1_prior_mu: Optional[float] = None
    leg2_prior_weight: float = 0.0
    leg2_live_mu: Optional[float] = None
    leg2_prior_mu: Optional[float] = None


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


def _rep_tie_key(rep: Report, leg: str) -> Tuple[Any, ...]:
    """Deterministic conservative tie-break key (higher tuple wins via `max`).

    Documented conservative rules (arrival-order independent):
      - For `leg1` (feeder): larger delay is worse; on equal delay, larger `run_left_min`
        is worse (more horizon for positive drift and larger `sigma_model`).
      - For `leg2` (connecting): smaller delay is worse (less cushion); on equal delay,
        smaller `run_left_min` is worse.
      - Prefer `SHORT_TERMINATED` over `RUNNING` to preserve termination metadata visibility.
      - Final deterministic tie-breakers: `terminated_before_transfer is True`,
        `terminated_at`, `source`, `kind`.
    """
    is_short = rep.status == TrainStatus.SHORT_TERMINATED.value
    term_before = rep.terminated_before_transfer is True
    term_at = rep.terminated_at or ""
    if leg == "leg1":
        delay_key = float(rep.delay_min) if rep.delay_min is not None else float("-inf")
        run_key = float(rep.run_left_min) if rep.run_left_min is not None else -1.0
    else:
        delay_key = -float(rep.delay_min) if rep.delay_min is not None else float("-inf")
        run_key = -float(rep.run_left_min) if rep.run_left_min is not None else float("-inf")
    return (delay_key, run_key, is_short, term_before, term_at, rep.source, rep.kind)


def _dedupe_reports_conservatively(
    ordered: Sequence[Report],
    leg: str,
    is_disrupting_short_fn,
    tol_min: float = DUPLICATE_CONFLICT_TOL_MIN,
) -> Tuple[List[Report], List[Tuple[float, float, bool]]]:
    """Collapse reports sharing the exact same `t_min` deterministically without trusting the last one.

    Returns `(deduped_ordered, conflicts)` where each conflict is
    `(t_min, delay_spread, has_status_conflict)`.
    Identical duplicates are collapsed cleanly with no conflict. Conflicting statuses
    prioritize disruption (`CANCELLED` > disrupting `SHORT_TERMINATED`) over `UNKNOWN`
    over `RUNNING` / non-disrupting `SHORT_TERMINATED`. Disagreement on `SHORT_TERMINATED`
    metadata (`terminated_at`, `terminated_before_transfer`, or `is_disrupting_short_fn`)
    and mixed numeric/`None` delays are flagged as status conflicts. Ties within a tier
    are resolved deterministically via `_rep_tie_key`.
    """
    groups: List[Tuple[float, List[Report]]] = []
    for rep in ordered:
        t = float(rep.t_min)
        if groups and groups[-1][0] == t:
            groups[-1][1].append(rep)
        else:
            groups.append((t, [rep]))

    deduped: List[Report] = []
    conflicts: List[Tuple[float, float, bool]] = []
    for t, grp in groups:
        if len(grp) == 1:
            deduped.append(grp[0])
            continue
        statuses = {r.status for r in grp}
        delays = [float(r.delay_min) for r in grp if r.delay_min is not None]
        delay_spread = (max(delays) - min(delays)) if len(delays) >= 2 else 0.0
        short_reps = [r for r in grp if r.status == TrainStatus.SHORT_TERMINATED.value]
        short_conflict = (
            len({bool(is_disrupting_short_fn(r)) for r in short_reps}) > 1
            or len({(r.terminated_at or "", r.terminated_before_transfer) for r in short_reps}) > 1
        )
        has_status_conflict = (len(statuses) > 1) or short_conflict or (0 < len(delays) < len(grp))
        has_conflict = has_status_conflict or (delay_spread > tol_min)
        if has_conflict:
            conflicts.append((t, delay_spread, has_status_conflict))

        # Pick deterministic conservative representative.
        cancelled = [r for r in grp if r.status == TrainStatus.CANCELLED.value]
        short_dis = [r for r in grp if r.status == TrainStatus.SHORT_TERMINATED.value and is_disrupting_short_fn(r)]
        unknown = [r for r in grp if r.status == TrainStatus.UNKNOWN.value]
        running_with_delay = [
            r for r in grp
            if r.delay_min is not None and r not in cancelled and r not in short_dis and r not in unknown
        ]
        key_fn = lambda r: _rep_tie_key(r, leg)
        if cancelled:
            deduped.append(max(cancelled, key=key_fn))
        elif short_dis:
            deduped.append(max(short_dis, key=key_fn))
        elif unknown:
            deduped.append(max(unknown, key=key_fn))
        elif running_with_delay:
            deduped.append(max(running_with_delay, key=key_fn))
        else:
            deduped.append(max(grp, key=key_fn))
    return deduped, conflicts


def _detect_report_anomalies(
    deduped: Sequence[Report],
    conflicts: Sequence[Tuple[float, float, bool]],
    is_disrupting_short_fn,
) -> Tuple[bool, bool, bool, bool, float]:
    """Return `(duplicate_conflict, status_conflict, implausible_jump, oscillating, extra_spread)`.

    Flags clear automatically once `CONSISTENT_CLEAR_COUNT` genuinely post-anomaly
    consistent transitions/timestamps follow an anomaly.
    """
    # 1. Duplicate-timestamp conflict within the latest CONSISTENT_CLEAR_COUNT distinct timestamps.
    recent_times = {float(r.t_min) for r in deduped[-CONSISTENT_CLEAR_COUNT:]}
    active_conflicts = [(t, sp, sc) for t, sp, sc in conflicts if t in recent_times]
    dup_conflict = len(active_conflicts) > 0
    status_conflict = any(sc for _, _, sc in active_conflicts)
    conflict_spread = max((sp for _, sp, _ in active_conflicts), default=0.0)

    # Extract trailing contiguous valid RUNNING (non-disrupting, numeric delay) tail.
    tail: List[Report] = []
    for r in reversed(deduped):
        if (
            r.delay_min is not None
            and r.status in (TrainStatus.RUNNING.value, TrainStatus.SHORT_TERMINATED.value)
            and not is_disrupting_short_fn(r)
        ):
            tail.append(r)
            if len(tail) >= OSCILLATION_WINDOW_REPORTS:
                break
        else:
            break
    tail.reverse()

    if len(tail) < 2:
        return dup_conflict, status_conflict, False, False, conflict_spread

    # 2. Implausible jumps within the last CONSISTENT_CLEAR_COUNT transitions.
    implausible_jump = False
    jump_spread = 0.0
    jump_tail = tail[-(CONSISTENT_CLEAR_COUNT + 1):]
    for prev, curr in zip(jump_tail, jump_tail[1:]):
        dt = float(curr.t_min) - float(prev.t_min)
        dd = float(curr.delay_min) - float(prev.delay_min)
        if dt > 0.0 and abs(dd) >= IMPLAUSIBLE_JUMP_ABS_MIN:
            if (dd > 0.0 and dd / dt >= IMPLAUSIBLE_JUMP_RATE_UP) or (
                dd < 0.0 and abs(dd) / dt >= IMPLAUSIBLE_JUMP_RATE_DOWN
            ):
                implausible_jump = True
                jump_spread = max(jump_spread, abs(dd))

    # 3. Oscillation: >= OSCILLATION_MIN_REVERSALS sign flips among steps >= OSCILLATION_MIN_STEP_MIN.
    #    Clears only after CONSISTENT_CLEAR_COUNT genuinely post-reversal transitions (i.e. strictly
    #    after the transition `last_rev_idx` that completed the latest significant reversal).
    deltas = [float(b.delay_min) - float(a.delay_min) for a, b in zip(tail, tail[1:])]
    sig_entries = [(i, 1 if d > 0.0 else -1) for i, d in enumerate(deltas) if abs(d) >= OSCILLATION_MIN_STEP_MIN]
    reversals = 0
    last_rev_idx = -1
    for (_, s1), (i2, s2) in zip(sig_entries, sig_entries[1:]):
        if s1 != s2:
            reversals += 1
            last_rev_idx = i2
    oscillating = False
    osc_spread = 0.0
    if reversals >= OSCILLATION_MIN_REVERSALS:
        post_rev_transitions = (len(deltas) - 1) - last_rev_idx
        oscillating = post_rev_transitions < CONSISTENT_CLEAR_COUNT
        if oscillating:
            d_vals = [float(r.delay_min) for r in tail]
            osc_spread = max(d_vals) - min(d_vals)

    extra_spread = max(conflict_spread, jump_spread, osc_spread)
    return dup_conflict, status_conflict, implausible_jump, oscillating, extra_spread


def _estimate_robust_slope(
    deduped: Sequence[Report],
    is_disrupting_short_fn,
    max_points: int = TREND_WINDOW_REPORTS,
) -> Tuple[Optional[float], float, int]:
    """Compute a robust multi-point Theil-Sen median pairwise slope (min/min).

    Walks backward from `deduped[-1]` over up to `max_points` contiguous valid
    `RUNNING` (or non-disrupting `SHORT_TERMINATED`) numeric-delay reports, stopping at
    any status disruption, `UNKNOWN`, `delay_min=None`, or gap `> MAX_SLOPE_GAP_MIN`.
    Reduces identically to the 2-point slope when only 2 contiguous points exist.
    Returns `(median_slope, total_span_min, n_points)`. Uncalibrated heuristic.
    """
    pts: List[Report] = []
    for rep in reversed(deduped):
        valid = (
            rep.delay_min is not None
            and rep.status in (TrainStatus.RUNNING.value, TrainStatus.SHORT_TERMINATED.value)
            and not is_disrupting_short_fn(rep)
        )
        if not valid:
            break
        if pts:
            dt_adj = float(pts[-1].t_min) - float(rep.t_min)
            if dt_adj <= 0.0 or dt_adj > MAX_SLOPE_GAP_MIN:
                break
        pts.append(rep)
        if len(pts) >= max_points:
            break
    pts.reverse()
    if len(pts) < 2:
        return None, 0.0, len(pts)

    pairwise: List[float] = []
    n = len(pts)
    for i in range(n):
        ti = float(pts[i].t_min)
        di = float(pts[i].delay_min)
        for j in range(i + 1, n):
            dt = float(pts[j].t_min) - ti
            if dt > 0.0:
                s = (float(pts[j].delay_min) - di) / dt
                if isfinite(s):
                    pairwise.append(s)
    if not pairwise:
        return None, 0.0, n

    pairwise.sort()
    k = len(pairwise)
    median_slope = pairwise[k // 2] if (k % 2 == 1) else 0.5 * (pairwise[k // 2 - 1] + pairwise[k // 2])
    total_span = float(pts[-1].t_min) - float(pts[0].t_min)
    return median_slope, total_span, n


def estimate_train_state(
    now_min: float,
    reports: Sequence[Report],
    fog: str = "dense",
    stale_threshold_min: float = STALE_THRESHOLD_MIN,
    transfer_stn: Optional[str] = None,
    dest_stn: Optional[str] = None,
    leg: str = "leg1",
    out_of_order: bool = False,
    visibility_m: Optional[float] = None,
) -> TrainEstimate:
    """Estimate a single train's operational status, data quality, delay, and uncertainty."""
    if now_min is None or isinstance(now_min, bool) or not isfinite(float(now_min)):
        raise ValueError("now_min must be a finite number")
    if visibility_m is not None:
        interpolate_fog_params(visibility_m, fallback_fog=fog)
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

    def _is_disrupting_short(rep: Report) -> bool:
        if leg == "leg2":
            return is_leg2_short_terminated_disrupting(rep, dest_stn=dest_stn)
        return is_short_terminated_before_transfer(rep, transfer_stn=transfer_stn)

    out_of_order = bool(out_of_order) or any(
        float(reports[i].t_min) > float(reports[i + 1].t_min) for i in range(len(reports) - 1)
    )
    ordered = sorted(reports, key=lambda r: r.t_min)
    deduped, dup_conflicts = _dedupe_reports_conservatively(ordered, leg, _is_disrupting_short)
    dup_conflict, status_conflict, implausible_jump, oscillating, extra_spread = _detect_report_anomalies(
        deduped, dup_conflicts, _is_disrupting_short
    )
    contradictory = dup_conflict or implausible_jump
    sigma_conflict_numeric = 0.5 * extra_spread if (contradictory or oscillating) else 0.0
    sigma_conflict_status = STATUS_CONFLICT_MIN_SIGMA_MIN if status_conflict else 0.0
    sigma_conflict = max(sigma_conflict_numeric, sigma_conflict_status)

    last = deduped[-1]
    raw_stale = float(now_min) - float(last.t_min)
    clock_skew = raw_stale < 0.0
    stale = max(0.0, raw_stale)
    is_stale = stale >= stale_threshold_min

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
            contradictory_reports_detected=dup_conflict,
            duplicate_conflict_detected=dup_conflict,
            status_conflict_detected=status_conflict,
            sigma_conflict=sigma_conflict,
            sigma_conflict_numeric=sigma_conflict_numeric,
            sigma_conflict_status=sigma_conflict_status,
            source=last.source,
            kind=last.kind,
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
            contradictory_reports_detected=dup_conflict,
            duplicate_conflict_detected=dup_conflict,
            status_conflict_detected=status_conflict,
            sigma_conflict=sigma_conflict,
            sigma_conflict_numeric=sigma_conflict_numeric,
            sigma_conflict_status=sigma_conflict_status,
            source=last.source,
            kind=last.kind,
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
            contradictory_reports_detected=dup_conflict,
            duplicate_conflict_detected=dup_conflict,
            status_conflict_detected=status_conflict,
            sigma_conflict=sigma_conflict,
            sigma_conflict_numeric=sigma_conflict_numeric,
            sigma_conflict_status=sigma_conflict_status,
            source=last.source,
            kind=last.kind,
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
            contradictory_reports_detected=dup_conflict,
            duplicate_conflict_detected=dup_conflict,
            status_conflict_detected=status_conflict,
            sigma_conflict=sigma_conflict,
            sigma_conflict_numeric=sigma_conflict_numeric,
            sigma_conflict_status=sigma_conflict_status,
            source=last.source,
            kind=last.kind,
            terminated_at=last.terminated_at,
            terminated_before_transfer=last.terminated_before_transfer,
            last_report_t=float(last.t_min),
            last_delay_min=None,
        )

    p, fog_param_source = interpolate_fog_params(visibility_m, fallback_fog=fog)
    vis_used = float(visibility_m) if visibility_m is not None else None
    run_left_missing = last.run_left_min is None
    base_run_left = max(0.0, float(last.run_left_min)) if last.run_left_min is not None else 0.0
    run_left = max(0.0, base_run_left - stale) if not run_left_missing else None
    stale_exceeds_run_left = (not run_left_missing) and (stale > base_run_left)

    # Compute robust multi-point Theil-Sen slope over up to TREND_WINDOW_REPORTS recent
    # contiguous valid distinct-timestamp reports (never across disruptions, unknowns,
    # missing delays, or gaps > MAX_SLOPE_GAP_MIN). Suppress when contradictory/oscillating.
    g = p["g"]
    unreliable_trend = contradictory or oscillating
    trend_points_used = 0
    trend_method = "suppressed_anomaly" if unreliable_trend else "prior_only"
    if not unreliable_trend and len(deduped) >= 2:
        slope, total_span, trend_points_used = _estimate_robust_slope(deduped, _is_disrupting_short)
        if slope is not None:
            if slope >= 0.0:
                clamped_slope = min(slope, MAX_POSITIVE_SLOPE)
                g = 0.5 * g + 0.5 * clamped_slope
                trend_method = "theil_sen_blended"
            elif total_span >= MIN_RECOVERY_DT_MIN and not out_of_order:
                # Bounded recovery only over a sufficient span and not from a late out-of-order insertion.
                clamped_slope = max(slope, -p["r"])
                g = 0.5 * g + 0.5 * clamped_slope
                trend_method = "theil_sen_blended"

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

    # Separate inherent running uncertainty (fixed at L) from capped additive staleness uncertainty
    # and contradiction/oscillation spread.
    sigma_model = sqrt(p["s0"] ** 2 + (p["a"] * base_run_left) ** 2 + sigma_conflict ** 2)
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
        contradictory_reports_detected=contradictory,
        oscillating_reports_detected=oscillating,
        duplicate_conflict_detected=dup_conflict,
        status_conflict_detected=status_conflict,
        implausible_jump_detected=implausible_jump,
        sigma_conflict=sigma_conflict,
        sigma_conflict_numeric=sigma_conflict_numeric,
        sigma_conflict_status=sigma_conflict_status,
        source=last.source,
        kind=last.kind,
        trend_points_used=trend_points_used,
        trend_method=trend_method,
        fog_param_source=fog_param_source,
        visibility_m_used=vis_used,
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
    rho: Optional[float] = None,
) -> float:
    """Compute the uncalibrated Gaussian tail risk score for a connection.

    Uses `Var(D1 - D2) = max(0, sigma1^2 + sigma2^2 - 2*rho*sigma1*sigma2)` where `rho`
    defaults to `0.0` (unverified independence) when `None`. Never assumes positive
    correlation without caller-supplied evidence.
    """
    for name, val in (("sigma_feeder", sigma_feeder), ("sigma_conn", sigma_conn)):
        if val is None or isinstance(val, bool) or not isfinite(float(val)) or float(val) < 0.0:
            raise ValueError(f"{name} must be a finite non-negative number")
    rho_val = _validate_rho(rho)
    rho_used = 0.0 if rho_val is None else rho_val
    m_sd = trip.mct_sd_frac * trip.mct_min
    conn_delay = trip.hold_min if mu_conn is None else mu_conn
    total_sd = _diff_sd(float(sigma_feeder), float(sigma_conn), rho_used, m_sd)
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


def _historical_prior_sigma(prior: Mapping[str, Any]) -> float:
    """Estimate prior spread (minutes) from p90 - median, clamped to [15, 120] min."""
    med = prior.get("medianMin")
    p90 = prior.get("p90Min")
    if med is None or p90 is None or isinstance(med, bool) or isinstance(p90, bool):
        return 45.0
    try:
        med_f = float(med)
        p90_f = float(p90)
    except (TypeError, ValueError):
        return 45.0
    if not (isfinite(med_f) and isfinite(p90_f)):
        return 45.0
    return max(15.0, min(120.0, (p90_f - med_f) / 1.2816))


def blend_historical_prior(
    mu_live: float,
    sigma_live: float,
    prior: Optional[Mapping[str, Any]],
    *,
    stale_min: Optional[float] = None,
    run_left_min: Optional[float] = None,
    max_weight: float = MAX_HISTORICAL_PRIOR_WEIGHT,
) -> Tuple[float, float, float, Optional[float]]:
    """Variance-weighted Empirical-Bayes blend of a live delay estimate with a historical prior.

    Returns `(mu_blend, sigma_blend, weight, prior_mu)`.
    Properties:
      - Returns `(mu_live, sigma_live, 0.0, None)` when `prior` is unavailable, lacks
        `HIGH`/`MEDIUM` confidence, or falls back past `route_stop`/`train`/`station`.
      - `weight == 0.0` when `stale_min <= 15` and `run_left_min <= 45` (fresh & imminent).
      - Uses the law-of-total-variance mixture floor `sqrt(sigma_live^2 + w*(1-w)*(mu_live-mu_h)^2)`,
        so blending never shrinks uncertainty below `sigma_live` and widens when live and
        historical prior disagree.
      - Rejects non-finite inputs gracefully without raising.
    """
    if not prior or not isinstance(prior, Mapping) or not prior.get("available"):
        return mu_live, sigma_live, 0.0, None
    if str(prior.get("matchLevel") or "") not in ("route_stop", "train", "station"):
        return mu_live, sigma_live, 0.0, None
    conf = str(prior.get("confidence") or "")
    conf_factor = 1.0 if conf == "HIGH" else (0.5 if conf == "MEDIUM" else 0.0)
    if conf_factor <= 0.0 or not isfinite(float(max_weight)) or float(max_weight) <= 0.0:
        return mu_live, sigma_live, 0.0, None

    raw_mu = prior.get("shrunkExpectedDelayMin")
    if raw_mu is None:
        raw_mu = prior.get("meanMin")
    if raw_mu is None or isinstance(raw_mu, bool):
        return mu_live, sigma_live, 0.0, None
    try:
        mu_h = float(raw_mu)
    except (TypeError, ValueError):
        return mu_live, sigma_live, 0.0, None
    if not isfinite(mu_h):
        return mu_live, sigma_live, 0.0, None

    stale_term = 0.0
    if stale_min is not None and not isinstance(stale_min, bool) and isfinite(float(stale_min)):
        stale_term = max(0.0, (float(stale_min) - 15.0) / 60.0)
    run_term = 0.0
    if run_left_min is not None and not isinstance(run_left_min, bool) and isfinite(float(run_left_min)):
        run_term = max(0.0, (float(run_left_min) - 45.0) / 180.0)
    horizon_factor = min(1.0, max(stale_term, run_term))
    if horizon_factor <= 0.0:
        return mu_live, sigma_live, 0.0, mu_h

    sig_h = _historical_prior_sigma(prior)
    p_live = 1.0 / (max(5.0, float(sigma_live)) ** 2)
    p_prior = (1.0 / (sig_h ** 2)) * horizon_factor * conf_factor
    w = min(min(1.0, float(max_weight)), p_prior / (p_live + p_prior))
    if w <= 0.0:
        return mu_live, sigma_live, 0.0, mu_h
    mu_b = (1.0 - w) * float(mu_live) + w * mu_h
    sig_b = sqrt(float(sigma_live) ** 2 + w * (1.0 - w) * ((float(mu_live) - mu_h) ** 2))
    return mu_b, sig_b, w, mu_h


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
    fog_leg2: Optional[str] = None,
    visibility_m: Optional[float] = None,
    visibility_m_leg2: Optional[float] = None,
    rho: Optional[float] = None,
    leg1_prior: Optional[Mapping[str, Any]] = None,
    leg2_prior: Optional[Mapping[str, Any]] = None,
) -> RiskAssessment:
    """Evaluate two-train connection risk with explicit operational status and uncertainty.

    Conservative policy: `SAFE` and recovery require fresh, confirmed `RUNNING` status
    with valid numeric delays on **both** trains. When leg 2 is missing or unknown,
    low-score trips are returned as `UNKNOWN` (not `SAFE`) and recovery is blocked.
    Correlation `rho` defaults to `0.0` (unverified independence) when `None`; positive
    correlation is never assumed without caller-supplied evidence.
    """
    if now_min is None or isinstance(now_min, bool) or not isfinite(float(now_min)):
        raise ValueError("now_min must be a finite number")
    rho_validated = _validate_rho(rho)
    rho_used = 0.0 if rho_validated is None else rho_validated
    rho_source = "caller_supplied" if rho_validated is not None else "default_independent_unverified"
    stn = transfer_stn or trip.transfer_stn
    dest = dest_stn or trip.dest_stn
    fog2 = fog if fog_leg2 is None else fog_leg2
    # Inherit feeder visibility only when caller omitted both leg-2 weather inputs (legacy calls).
    # When fog_leg2 is supplied explicitly with visibility_m_leg2=None (e.g. leg-2 live weather
    # unavailable), keep vis2=None so leg 2 uses its own fallback preset instead of feeder fog.
    vis2 = visibility_m_leg2 if (visibility_m_leg2 is not None or fog_leg2 is not None) else visibility_m
    # Validate visibility inputs even when a leg has empty reports.
    if visibility_m is not None:
        interpolate_fog_params(visibility_m, fallback_fog=fog)
    p_fog_leg2, _ = interpolate_fog_params(vis2, fallback_fog=fog2)
    leg1 = estimate_train_state(
        now_min,
        leg1_reports,
        fog=fog,
        stale_threshold_min=stale_threshold_min,
        transfer_stn=stn,
        leg="leg1",
        out_of_order=leg1_out_of_order,
        visibility_m=visibility_m,
    )
    leg2 = estimate_train_state(
        now_min,
        leg2_reports,
        fog=fog2,
        stale_threshold_min=stale_threshold_min,
        dest_stn=dest,
        leg="leg2",
        out_of_order=leg2_out_of_order,
        visibility_m=vis2,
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
    any_contradictory = leg1.contradictory_reports_detected or leg2.contradictory_reports_detected
    any_oscillating = leg1.oscillating_reports_detected or leg2.oscillating_reports_detected
    both_verified = (
        leg1_confirmed
        and leg2_confirmed
        and not status_unknown
        and not any_clock_skew
        and not any_contradictory
        and not any_oscillating
    )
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
        if leg1.duplicate_conflict_detected:
            reasons.append("leg1_contradictory_duplicate_reports")
            if leg1.status_conflict_detected:
                reasons.append("leg1_status_conflict_reports")
            reasons.append("leg1_contradictory_reports")
        if leg2.duplicate_conflict_detected:
            reasons.append("leg2_contradictory_duplicate_reports")
            if leg2.status_conflict_detected:
                reasons.append("leg2_status_conflict_reports")
            reasons.append("leg2_contradictory_reports")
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
        if est.duplicate_conflict_detected:
            reasons.append(f"{prefix}_contradictory_duplicate_reports")
        if est.status_conflict_detected:
            reasons.append(f"{prefix}_status_conflict_reports")
        if est.implausible_jump_detected:
            reasons.append(f"{prefix}_implausible_delay_jump")
        if est.contradictory_reports_detected:
            reasons.append(f"{prefix}_contradictory_reports")
        if est.oscillating_reports_detected:
            reasons.append(f"{prefix}_oscillating_reports")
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

    # Optional Empirical-Bayes historical prior blend (strictly non-shrinking sigma).
    # Applied only when a caller supplies a qualified prior and the leg is stale or far out;
    # keeps `leg1.mu`/`leg1.sigma_model` consistent with `shortfall`, `base_sd`, and `score`.
    leg1_live_mu_orig = leg1.mu
    leg1_prior_w = 0.0
    leg1_prior_mu: Optional[float] = None
    if leg1_prior is not None:
        mu1_b, sd1_b, leg1_prior_w, leg1_prior_mu = blend_historical_prior(
            leg1.mu,
            leg1.sigma_model,
            leg1_prior,
            stale_min=leg1.stale_min,
            run_left_min=leg1.run_left_min,
        )
        if leg1_prior_w > 0.0:
            leg1 = replace(
                leg1,
                mu=mu1_b,
                sigma_model=sd1_b,
                sigma=sqrt(sd1_b ** 2 + leg1.sigma_stale ** 2),
            )

    leg2_live_mu_orig = leg2.mu
    leg2_prior_w = 0.0
    leg2_prior_mu: Optional[float] = None
    if leg2_prior is not None and leg2.mu is not None and leg2.sigma_model is not None:
        mu2_b, sd2_b, leg2_prior_w, leg2_prior_mu = blend_historical_prior(
            leg2.mu,
            leg2.sigma_model,
            leg2_prior,
            stale_min=leg2.stale_min,
            run_left_min=leg2.run_left_min,
        )
        if leg2_prior_w > 0.0:
            l2_stale_sd = 0.0 if leg2.sigma_stale is None else leg2.sigma_stale
            leg2 = replace(
                leg2,
                mu=mu2_b,
                sigma_model=sd2_b,
                sigma=sqrt(sd2_b ** 2 + l2_stale_sd ** 2),
            )

    conditional_on_leg2 = leg2.mu is None
    conn_mu = trip.hold_min if conditional_on_leg2 else leg2.mu
    shortfall = (leg1.mu - conn_mu) + trip.mct_min - trip.gap_min

    if conditional_on_leg2:
        # Fallback uncertainty using only leg-2 fog params + leg1 horizon (no invented history).
        l1_horizon = leg1.base_run_left_min if leg1.base_run_left_min is not None else 0.0
        fallback_conn_sd = sqrt(
            p_fog_leg2["s0"] ** 2 + (p_fog_leg2["a"] * (l1_horizon + max(0.0, float(trip.gap_min)))) ** 2
        )
        # Apply fallback when shortfall < 0 so missing leg 2 is never more optimistic than
        # confirmed on-time leg 2; keep 0.0 when shortfall >= 0 to avoid pulling high risk down.
        conn_sigma_model_used = fallback_conn_sd if shortfall < 0.0 else 0.0
        # Always include fallback uncertainty in the range band so missing leg 2 is never zero-width.
        conn_sigma_range = fallback_conn_sd
    else:
        conn_sigma_model_used = 0.0 if leg2.sigma_model is None else leg2.sigma_model
        conn_sigma_range = 0.0 if leg2.sigma_stale is None else leg2.sigma_stale

    leg1_sd_clean = sqrt(max(0.0, leg1.sigma_model ** 2 - leg1.sigma_conflict ** 2))
    leg2_sd_clean = (
        0.0
        if (conditional_on_leg2 or leg2.sigma_model is None)
        else sqrt(max(0.0, leg2.sigma_model ** 2 - leg2.sigma_conflict ** 2))
    )
    # Do not apply correlation to missing-leg-2 fallback uncertainty (conservative) or to
    # independent feed-conflict spreads (conflicting reports on two legs do not cancel out).
    rho_eff = 0.0 if conditional_on_leg2 else rho_used
    conflict_var = leg1.sigma_conflict ** 2 + (0.0 if conditional_on_leg2 else leg2.sigma_conflict ** 2)
    leg2_sd_clean_used = conn_sigma_model_used if conditional_on_leg2 else leg2_sd_clean
    base_sd_clean = _diff_sd(leg1_sd_clean, leg2_sd_clean_used, rho_eff, m_sd)
    base_sd_wide = sqrt(base_sd_clean ** 2 + conflict_var)
    # Use wider sigma (including sigma_conflict) when shortfall < 0 so contradictions
    # never understate risk, and clean sigma when shortfall >= 0 so widening cannot pull
    # an already high-risk score artificially down toward 0.5.
    base_sd = base_sd_wide if shortfall < 0.0 else base_sd_clean
    if conditional_on_leg2:
        range_base_sd = sqrt(leg1.sigma_model ** 2 + fallback_conn_sd ** 2 + m_sd ** 2)
    else:
        range_base_sd = base_sd_wide
    stale_sd = sqrt(leg1.sigma_stale ** 2 + conn_sigma_range ** 2 + conflict_var)

    score = _normal_tail(shortfall, base_sd)
    if stale_sd == 0.0:
        score_range: Tuple[float, float] = (score, score)
    else:
        lo = _normal_tail(shortfall - stale_sd, range_base_sd)
        hi = _normal_tail(shortfall + stale_sd, range_base_sd)
        # Preserve score containment continuously when base_sd < range_base_sd (shortfall > 0).
        score_range = (min(lo, score), max(hi, score))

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
        or any_contradictory
        or any_oscillating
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
        rho_used=rho_eff,
        rho_source="ignored_conditional_leg2" if (rho_validated is not None and conditional_on_leg2) else rho_source,
        leg1_prior_weight=round(leg1_prior_w, 4),
        leg1_live_mu=round(leg1_live_mu_orig, 2) if (leg1_prior_w > 0.0 and leg1_live_mu_orig is not None) else None,
        leg1_prior_mu=round(leg1_prior_mu, 2) if (leg1_prior_w > 0.0 and leg1_prior_mu is not None) else None,
        leg2_prior_weight=round(leg2_prior_w, 4),
        leg2_live_mu=round(leg2_live_mu_orig, 2) if (leg2_prior_w > 0.0 and leg2_live_mu_orig is not None) else None,
        leg2_prior_mu=round(leg2_prior_mu, 2) if (leg2_prior_w > 0.0 and leg2_prior_mu is not None) else None,
    )


_PLATFORM_PLACEHOLDERS = {"", "-", "--", "N/A", "NA", "TBD", "TBA", "UNKNOWN", "NONE", "NULL", "0"}


def normalize_platform(val: Any) -> Optional[str]:
    """Normalize a platform identifier (e.g. 'PF-04' -> '4', 'Platform #4A' -> '4A').

    Returns None for missing values, booleans, placeholders ('-', 'TBD', '0', 'N/A'),
    or malformed/overlong identifiers.
    """
    if val is None or isinstance(val, bool):
        return None
    import re as _re

    s = str(val).strip().upper()
    if not s:
        return None
    s = _re.sub(r"^(?:PLATFORM|PLAT|PF)[\s.:#-]*", "", s)
    s = s.lstrip("#").strip()
    if s.startswith("0") and len(s) > 1 and s[1].isdigit():
        s = s.lstrip("0") or "0"
    if s in _PLATFORM_PLACEHOLDERS:
        return None
    if not _re.fullmatch(r"[A-Z0-9][A-Z0-9/-]{0,9}", s):
        return None
    return s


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
    platform_changes: Optional[List[Dict[str, Any]]] = None,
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

    # R5: suppress first speculative WATCH/AT_RISK escalation > 3 h out unless CRITICAL (>= 0.80).
    # Evaluated as a gate on R1/R4 so it does NOT suppress R7 (UNKNOWN operational status advisory).
    too_early_speculative = (
        p is not None
        and eta_left_min > horizon
        and p < ENTER["CRITICAL"]
        and new_state in ("WATCH", "AT_RISK")
        and alerted_state in ("SAFE", "UNKNOWN")
    )

    # R1: immediate escalation (never blocked by cooldown)
    if not too_early_speculative and new_rank > alerted_rank and new_state in ("WATCH", "AT_RISK", "CRITICAL"):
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

    # R7: advisory when either train's operational status is explicitly UNKNOWN.
    # Never suppressed by R5 horizon gate. Fires immediately if previously alerted SAFE
    # (so a new UNKNOWN status is not hidden behind a recent all-clear); otherwise throttled to 60 min.
    if status_unknown and (alerted_state == "SAFE" or since_last >= 60.0):
        return True, "train operational status unknown - verify live"

    # R4: stale-data / running-blind warning (accounts for combined two-train staleness)
    if (
        not too_early_speculative
        and new_state in ("WATCH", "AT_RISK", "CRITICAL")
        and stale_min is not None
        and stale_min >= stale_threshold_min
    ):
        if since_last >= 60.0:
            return True, "feed silent - running blind"

    # R8: platform-change alert (fires within 4 h of arrival; does not overwrite alertedState).
    # Evaluated before R5 early-return so genuine platform changes 3–4 h out are not dropped.
    if platform_changes and eta_left_min <= 240.0:
        parts = [f"{pc.get('train', '?')} PF {pc.get('from', '?')}->{pc.get('to', '?')}" for pc in platform_changes]
        return True, f"platform changed: {', '.join(parts)}"

    if too_early_speculative:
        return False, "too early to alert"

    # R6: meaningful all-clear after prior warning (requires fresh, verified two-train evidence).
    # Also sends a one-time resolution alert when a previously notified UNKNOWN advisory
    # (alerted_state == "UNKNOWN" and last_alert_t is not None) resolves to SAFE.
    safe_verified = (
        new_state == "SAFE"
        and fresh
        and not status_unknown
        and not conditional_on_leg2_schedule
        and p is not None
        and stale_min is not None
        and stale_min < stale_threshold_min
    )
    if safe_verified and alerted_state in ("WATCH", "AT_RISK", "CRITICAL", "DISRUPTED"):
        return True, "all clear"
    if safe_verified and alerted_state == "UNKNOWN" and last_alert_t is not None:
        return True, "status verified - all clear"

    return False, ""
