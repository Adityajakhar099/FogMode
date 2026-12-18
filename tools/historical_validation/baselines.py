"""Leakage-safe, descriptive historical delay baselines (offline only).

Computes empirical delay distributions from `pjay-in/indian-railways-delays`
(`2026-10-10_`, CC BY 4.0) strictly from training-split / pre-cutoff rows.

IMPORTANT:
- This module is strictly offline and is NOT imported by Lambda handlers or
  used to alter `fogmode_risk.py` risk formulas or thresholds.
- Because `2026-10-10_` is a post-run crawl lacking prediction-time observation
  timestamps, intermediate live ETAs, weather/visibility, and platform numbers,
  these baselines are **descriptive and uncalibrated** (`isCalibrated=False`).
- Every stop of a multi-day train run `(train_number, start_date)` is assigned
  to the exact same chronological split using `start_date` to prevent leakage.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from math import isfinite
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from tools.historical_validation import (
    ARRIVAL_EXTREME_EARLY_MIN,
    DATASET_ATTRIBUTION,
    DATASET_CONFIG,
    DATASET_ID,
    DISRUPTED_STATUSES,
    NOT_STARTED_STATUS,
)
from tools.historical_validation.metrics import _percentile
from tools.historical_validation.outcomes import assign_chronological_splits

ON_TIME_THRESHOLD_MIN = 15.0

MISSING_PREDICTION_TIME_FEATURES: Tuple[str, ...] = (
    "Observation/publication timestamp of each live train-status update (needed for staleness).",
    "Intermediate in-transit ETA and delay snapshots captured at decision lead times (e.g. T-4h, T-2h, T-1h).",
    "Concurrent station/corridor visibility and weather forecast observations at prediction time.",
    "Live vs. scheduled platform numbers and platform-change timestamps.",
    "Historical prediction-time operational advisories (cancellation/short-termination announcement time).",
)


def sample_confidence(n: int) -> str:
    """Map observation count to an explicit sample-size confidence tier."""
    if n >= 30:
        return "HIGH"
    if n >= 10:
        return "MEDIUM"
    if n >= 3:
        return "LOW"
    return "INSUFFICIENT"


def time_of_day_bucket(dt_val: Any) -> str:
    """Map an IST datetime/ISO string to a 6-hour time-of-day bucket."""
    dt: Optional[datetime] = None
    if isinstance(dt_val, datetime):
        dt = dt_val
    elif isinstance(dt_val, str) and dt_val.strip():
        try:
            dt = datetime.fromisoformat(dt_val.strip().replace("Z", "+00:00"))
        except ValueError:
            dt = None
    if dt is None:
        return "unknown"
    h = dt.hour
    if 0 <= h < 6:
        return "night_00_05"
    if 6 <= h < 12:
        return "morning_06_11"
    if 12 <= h < 18:
        return "afternoon_12_17"
    return "evening_18_23"


def _parse_date(val: Any) -> Optional[date]:
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    if isinstance(val, str) and val.strip():
        try:
            return date.fromisoformat(val.strip()[:10])
        except ValueError:
            return None
    return None


def _summarize_bucket(values: Sequence[float]) -> Dict[str, Any]:
    clean = sorted(float(v) for v in values if v is not None and not isinstance(v, bool) and isfinite(float(v)))
    n = len(clean)
    if n == 0:
        return {
            "count": 0,
            "confidence": "INSUFFICIENT",
            "meanMin": None,
            "medianMin": None,
            "p75Min": None,
            "p90Min": None,
            "onTimeRate": None,
        }
    on_time = sum(1 for v in clean if v <= ON_TIME_THRESHOLD_MIN)
    return {
        "count": n,
        "confidence": sample_confidence(n),
        "meanMin": round(sum(clean) / n, 2),
        "medianMin": round(float(_percentile(clean, 50.0) or 0.0), 2),
        "p75Min": round(float(_percentile(clean, 75.0) or 0.0), 2),
        "p90Min": round(float(_percentile(clean, 90.0) or 0.0), 2),
        "onTimeRate": round(on_time / n, 4),
    }


def assign_run_level_chronological_splits(
    rows: Sequence[Mapping[str, Any]],
    *,
    train_frac: float = 0.50,
    val_frac: float = 0.20,
    embargo_days: int = 2,
    right_censor_days: int = 3,
    max_dataset_date: Optional[date] = None,
) -> Dict[str, Any]:
    """Assign splits strictly by train run `(train_number, start_date)`.

    Guarantees that all stops belonging to the same multi-day train run receive
    the exact same split label, eliminating cross-split run leakage.
    """
    return assign_chronological_splits(
        rows,
        date_key="start_date",
        train_frac=train_frac,
        val_frac=val_frac,
        embargo_days=embargo_days,
        right_censor_days=right_censor_days,
        max_dataset_date=max_dataset_date,
    )


def verify_no_run_leakage(rows: Sequence[Mapping[str, Any]], assignments: Sequence[str]) -> Tuple[bool, List[str]]:
    """Verify no `(train_number, start_date)` appears in more than one active split."""
    if len(rows) != len(assignments):
        raise ValueError("rows and assignments must have identical length")
    seen: Dict[Tuple[str, str], str] = {}
    conflicts: List[str] = []
    active = {"train", "val", "test"}
    for row, label in zip(rows, assignments):
        if label not in active:
            continue
        tno = str(row.get("train_number") or "").strip()
        sd = _parse_date(row.get("start_date"))
        if not tno or sd is None:
            continue
        key = (tno, sd.isoformat())
        prev = seen.get(key)
        if prev is not None and prev != label:
            conflicts.append(f"{tno}@{sd.isoformat()}: {prev} vs {label}")
        else:
            seen[key] = label
    return len(conflicts) == 0, conflicts


def compute_historical_baselines(
    rows: Iterable[Mapping[str, Any]],
    *,
    cutoff_date: Optional[date] = None,
    min_count_for_key: int = 1,
    connection_outcomes: Optional[Iterable[Mapping[str, Any]]] = None,
) -> Dict[str, Any]:
    """Compute descriptive arrival-delay baselines from reported, non-anomalous rows.

    - Strictly excludes any row with `start_date >= cutoff_date` when `cutoff_date` is set
      (prevents future leakage).
    - Excludes `not_started`, disrupted (`cancelled`/`partially_cancelled`/`diverted`/`incomplete`),
      unreported arrivals, null/non-finite delays, and suspected extreme-early anomalies
      (`< ARRIVAL_EXTREME_EARLY_MIN`).
    """
    by_train: Dict[str, List[float]] = defaultdict(list)
    by_station: Dict[str, List[float]] = defaultdict(list)
    by_route_stop: Dict[str, List[float]] = defaultdict(list)
    by_tod: Dict[str, List[float]] = defaultdict(list)
    all_delays: List[float] = []

    excluded: Dict[str, int] = defaultdict(int)
    rows_seen = 0
    rows_used = 0
    min_used_date: Optional[date] = None
    max_used_date: Optional[date] = None

    for row in rows:
        rows_seen += 1
        sd = _parse_date(row.get("start_date"))
        if cutoff_date is not None and sd is not None and sd >= cutoff_date:
            excluded["at_or_after_cutoff"] += 1
            continue
        status = str(row.get("status") or "").strip().lower()
        if status == NOT_STARTED_STATUS:
            excluded["not_started"] += 1
            continue
        if status in DISRUPTED_STATUSES:
            excluded["disrupted_status"] += 1
            continue
        if not bool(row.get("arrival_reported")):
            excluded["unreported_arrival"] += 1
            continue
        raw_delay = row.get("arrival_delay_min")
        if raw_delay is None or isinstance(raw_delay, bool):
            excluded["missing_delay"] += 1
            continue
        try:
            delay = float(raw_delay)
        except (TypeError, ValueError):
            excluded["invalid_delay"] += 1
            continue
        if not isfinite(delay):
            excluded["non_finite_delay"] += 1
            continue
        if delay < ARRIVAL_EXTREME_EARLY_MIN:
            excluded["extreme_early_anomaly"] += 1
            continue

        tno = str(row.get("train_number") or "").strip()
        stn = str(row.get("station_code") or "").strip().upper()
        tod = time_of_day_bucket(row.get("scheduled_arrival") or row.get("scheduled_departure"))

        rows_used += 1
        all_delays.append(delay)
        if tno:
            by_train[tno].append(delay)
        if stn:
            by_station[stn].append(delay)
        if tno and stn:
            by_route_stop[f"{tno}@{stn}"].append(delay)
        by_tod[tod].append(delay)

        if sd is not None:
            if min_used_date is None or sd < min_used_date:
                min_used_date = sd
            if max_used_date is None or sd > max_used_date:
                max_used_date = sd

    conn_summary: Dict[str, Any] = {}
    if connection_outcomes is not None:
        buckets: Dict[str, Tuple[int, int]] = {}
        for out in connection_outcomes:
            if not out.get("evaluated"):
                continue
            stn = str(out.get("station") or out.get("interchange_station") or "").strip().upper()
            margin = out.get("planned_margin_min")
            if margin is None:
                continue
            try:
                mf = float(margin)
            except (TypeError, ValueError):
                continue
            if mf < 20:
                mb = "lt_20m"
            elif mf < 45:
                mb = "20_44m"
            elif mf < 90:
                mb = "45_89m"
            else:
                mb = "ge_90m"
            key = f"{stn}:{mb}" if stn else mb
            tot, missed = buckets.get(key, (0, 0))
            buckets[key] = (tot + 1, missed + (1 if out.get("missed") else 0))
        for k, (tot, missed) in sorted(buckets.items()):
            if tot >= min_count_for_key:
                conn_summary[k] = {
                    "count": tot,
                    "missed": missed,
                    "succeeded": tot - missed,
                    "successRate": round((tot - missed) / tot, 4),
                    "confidence": sample_confidence(tot),
                }

    def _pack(mapping: Dict[str, List[float]]) -> Dict[str, Dict[str, Any]]:
        return {k: _summarize_bucket(v) for k, v in sorted(mapping.items()) if len(v) >= min_count_for_key}

    return {
        "source": f"{DATASET_ID} ({DATASET_CONFIG})",
        "attribution": DATASET_ATTRIBUTION,
        "dataKind": "HISTORICAL",
        "isCalibrated": False,
        "canCalibrateLiveRiskModel": False,
        "missingPredictionTimeFeatures": list(MISSING_PREDICTION_TIME_FEATURES),
        "cutoffDate": cutoff_date.isoformat() if cutoff_date else None,
        "usedDateRange": (
            {"min": min_used_date.isoformat(), "max": max_used_date.isoformat()}
            if min_used_date and max_used_date
            else None
        ),
        "onTimeThresholdMin": ON_TIME_THRESHOLD_MIN,
        "rowsSeen": rows_seen,
        "rowsUsed": rows_used,
        "excludedCounts": dict(sorted(excluded.items())),
        "overall": _summarize_bucket(all_delays),
        "byTrain": _pack(by_train),
        "byStation": _pack(by_station),
        "byRouteStop": _pack(by_route_stop),
        "byTimeOfDay": _pack(by_tod),
        "connectionSuccessByStationMargin": conn_summary,
    }
