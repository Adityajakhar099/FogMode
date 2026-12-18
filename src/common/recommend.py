"""Next-services recommender for alternative connecting trains.

Provides destination-aware, rollover-safe, status-aware, and confidence-ranked backup
train recommendations from DynamoDB or the curated demo CSV timetable.

IMPORTANT — DATA & HEURISTIC ASSUMPTIONS:
  1. `timetable_demo.csv` is a small curated demo timetable covering only a subset of
     stations (CNB, LKO, PRYJ). It is NOT comprehensive; missing stations are reported
     explicitly as `coverageStatus = "MISSING_STATION"`.
  2. When live operational status is not provided for a candidate backup train, its
     status is marked `UNKNOWN` (`statusVerified = False`, `isConfirmedService = False`,
     `estimatedDelayMin = None`). A backup train is NEVER assumed to be on time.
  3. `DEFAULT_SAFETY_MARGIN_MIN = 15.0` is an uncalibrated heuristic extra buffer above
     minimum connection time (`mct_min`). Connections with `waitMin >= mct + safety`
     are labeled `"COMFORTABLE"`; `mct <= waitMin < mct + safety` are labeled `"TIGHT"`;
     `waitMin < mct` are excluded as `"INSUFFICIENT"`.
  4. Composite ranking score (ascending; uncalibrated heuristic equivalent-minute
     penalties in `DEFAULT_RANK_WEIGHTS`, configurable via `rank_weights`):
       wait_min + delay_min*0.5 + penalties(margin, destination_match, confidence, demo, clock_skew)
     Tie-breaker: (round(rank_score, 4), effective_dep_min, wait_min, train).
  5. No new live railway API is called and no train services or operational statuses are
     invented.
"""
from __future__ import annotations

import csv
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from math import ceil, isfinite
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple, Union

_IST = timezone(timedelta(hours=5, minutes=30))


def clamp_eta_to_now_ist(
    eta_min_of_day: float,
    base_date: Optional[str],
    *,
    now_epoch: Optional[float] = None,
) -> float:
    """Ensure a live feeder ETA is never in the past relative to current IST wall-clock time.

    Applies only when `base_date` is within `[today_ist - 2d, today_ist]` (an active journey,
    including multi-day/cross-midnight delays up to 48h) so historical replay dates or far-future
    trips are never distorted. Prevents recommending backup trains that already departed when
    the feeder's last projected ETA has elapsed.
    """
    if not base_date or not isfinite(float(eta_min_of_day)):
        return float(eta_min_of_day)
    try:
        bd = date.fromisoformat(str(base_date).strip()[:10])
    except ValueError:
        return float(eta_min_of_day)
    now_utc = datetime.fromtimestamp(float(now_epoch), tz=timezone.utc) if now_epoch is not None else datetime.now(timezone.utc)
    now_ist = now_utc.astimezone(_IST)
    day_diff = (now_ist.date() - bd).days
    if 0 <= day_diff <= 2:
        now_min_since_base = float(day_diff * 1440 + now_ist.hour * 60 + now_ist.minute)
        if now_min_since_base > float(eta_min_of_day):
            return now_min_since_base
    return float(eta_min_of_day)

from common.fogmode_risk import STALE_THRESHOLD_MIN, TrainStatus, normalize_train_status
from common.observability import emit_dynamodb_error, emit_metrics

TIMETABLE_CSV = Path(__file__).resolve().parents[1] / "data" / "timetable_demo.csv"
DEFAULT_SAFETY_MARGIN_MIN = 15.0
MAX_DDB_PAGES = 50

# Uncalibrated heuristic ranking weights (equivalent-minute penalties; lower score is better).
DEFAULT_RANK_WEIGHTS: Dict[str, float] = {
    "wait_min": 1.0,
    "delay_min": 0.5,
    "duration_min": 0.25,
    "tight_margin": 30.0,
    "intermediate_stop": 25.0,
    "unspecified_dest": 50.0,
    "medium_confidence": 30.0,
    "low_confidence": 90.0,
    "demo_data": 15.0,
    "clock_skew": 60.0,
}

StatusLookup = Union[
    Dict[str, Dict[str, Any]],
    Callable[[str, Optional[str], str], Optional[Dict[str, Any]]],
]


def _fmt_time(min_of_day: int, day_offset: int = 0) -> str:
    m = int(min_of_day) % 1440
    base = f"{m // 60:02d}:{m % 60:02d}"
    if day_offset > 0:
        return f"{base} (+{day_offset}d)"
    return base


def _norm_stn(code: Optional[str]) -> Optional[str]:
    if code is None:
        return None
    s = str(code).strip().upper()
    return s or None


def _parse_stops(raw: Any) -> List[str]:
    if not raw:
        return []
    if isinstance(raw, str):
        return [s.strip().upper() for s in raw.replace(";", ",").split(",") if s.strip()]
    if isinstance(raw, Iterable):
        return [str(s).strip().upper() for s in raw if str(s).strip()]
    return []


_WEEKDAY_MAP = {
    "mon": 0, "monday": 0,
    "tue": 1, "tues": 1, "tuesday": 1,
    "wed": 2, "wednesday": 2,
    "thu": 3, "thur": 3, "thurs": 3, "thursday": 3,
    "fri": 4, "friday": 4,
    "sat": 5, "saturday": 5,
    "sun": 6, "sunday": 6,
}


def _parse_running_days(raw: Any) -> Optional[Tuple[bool, ...]]:
    """Parse optional operating-day schedule into a 7-tuple (Mon=0..Sun=6), or None if absent/unknown."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, str):
        s = raw.strip()
        if len(s) == 7 and set(s.upper()) <= {"0", "1", "Y", "N", "T", "F"}:
            return tuple(ch.upper() in ("1", "Y", "T") for ch in s)
        tokens = [t.strip().lower() for t in s.replace(",", " ").split() if t.strip()]
        if tokens and all(t in _WEEKDAY_MAP for t in tokens):
            mask = [False] * 7
            for t in tokens:
                mask[_WEEKDAY_MAP[t]] = True
            return tuple(mask)
        return None
    if isinstance(raw, dict):
        mask = [False] * 7
        matched = False
        for k, v in raw.items():
            idx = _WEEKDAY_MAP.get(str(k).strip().lower())
            if idx is not None:
                matched = True
                mask[idx] = bool(v)
        return tuple(mask) if matched else None
    if isinstance(raw, (list, tuple)):
        if len(raw) == 7 and all(isinstance(x, (bool, int)) for x in raw):
            return tuple(bool(x) for x in raw)
        mask = [False] * 7
        matched = False
        for x in raw:
            idx = _WEEKDAY_MAP.get(str(x).strip().lower())
            if idx is not None:
                matched = True
                mask[idx] = True
        return tuple(mask) if matched else None
    return None


def _build_why_recommended(
    dest_match: str,
    destination: Optional[str],
    wait_min: int,
    margin_status: str,
    margin_over_rec: float,
    status_verified: bool,
    is_demo: bool,
    duration_min: Optional[float] = None,
    same_day: Optional[bool] = None,
) -> str:
    parts: List[str] = []
    if dest_match == "EXACT" and destination:
        parts.append(f"Direct to {destination}")
    elif dest_match == "INTERMEDIATE_STOP" and destination:
        parts.append(f"Stops at {destination}")
    if same_day is True:
        parts.append("same-day")
    elif same_day is False:
        parts.append("next-day")
    parts.append(f"~{wait_min}m wait")
    if duration_min is not None and isfinite(duration_min) and duration_min > 0:
        parts.append(f"~{round(duration_min / 60.0, 1)}h journey")
    ms = str(margin_status or "").upper()
    if ms == "COMFORTABLE":
        parts.append(f"comfortable margin (+{round(margin_over_rec)}m above recommended)")
    elif ms == "TIGHT":
        parts.append("tight margin over MCT")
    parts.append("live status verified" if status_verified else "scheduled only (status unverified)")
    if is_demo:
        parts.append("demo timetable")
    return " · ".join(parts)


def _match_destination(row_dest: Optional[str], stops: Sequence[str], target_dest: Optional[str]) -> Optional[str]:
    """Return destination match kind or None if the train does not serve `target_dest`."""
    if target_dest is None:
        return "UNSPECIFIED"
    if row_dest and row_dest == target_dest:
        return "EXACT"
    if target_dest in stops:
        return "INTERMEDIATE_STOP"
    return None


def _lookup_backup_status(
    status_lookup: Optional[StatusLookup],
    train: str,
    dep_date: Optional[str],
    station: str,
) -> Optional[Dict[str, Any]]:
    if status_lookup is None:
        return None
    try:
        if callable(status_lookup):
            return status_lookup(train, dep_date, station)
        return status_lookup.get(train)
    except Exception:
        return None


def _normalize_timetable_row(raw: Any, station: str) -> Optional[Dict[str, Any]]:
    """Validate and normalize a single timetable record; return None if malformed."""
    if not isinstance(raw, dict):
        return None
    raw_train = raw.get("train")
    if raw_train is None or isinstance(raw_train, bool):
        return None
    train = str(raw_train).strip()
    if not train:
        return None

    raw_name = raw.get("name")
    if raw_name is None or isinstance(raw_name, bool):
        return None
    name = str(raw_name).strip()
    if not name:
        return None

    raw_dep = raw.get("depMin")
    if raw_dep is None or isinstance(raw_dep, bool):
        return None
    try:
        dep_f = float(raw_dep)
    except (TypeError, ValueError):
        return None
    if not isfinite(dep_f) or dep_f != int(dep_f):
        return None
    dep_int = int(dep_f)
    if dep_int < 0 or dep_int >= 1440:
        return None

    out_row: Dict[str, Any] = {
        "station": station,
        "depMin": dep_int,
        "train": train,
        "name": name,
        "destination": _norm_stn(raw.get("destination")) or "",
        "stops": _parse_stops(raw.get("stops")),
        "isDemo": bool(raw.get("isDemo", False)),
    }
    raw_dur = raw.get("durationMin")
    if raw_dur is not None and not isinstance(raw_dur, bool):
        try:
            df = float(raw_dur)
            if isfinite(df) and df >= 0.0:
                out_row["durationMin"] = int(df) if df == int(df) else round(df, 1)
        except (TypeError, ValueError):
            pass
    raw_arr = str(raw.get("arrLabel") or "").strip()
    if raw_arr:
        out_row["arrLabel"] = raw_arr
    run_days = _parse_running_days(raw.get("runningDays") if "runningDays" in raw else raw.get("runDays"))
    if run_days is not None:
        out_row["runningDays"] = run_days
    return out_row


def _load_csv_rows(station: str, csv_path: Optional[Path] = None) -> Tuple[List[Dict[str, Any]], int, bool]:
    """Return `(valid_rows, malformed_count, file_exists)` from a CSV timetable."""
    path = csv_path or TIMETABLE_CSV
    if not path.exists():
        return [], 0, False
    rows: List[Dict[str, Any]] = []
    malformed = 0
    with path.open("r", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if _norm_stn(row.get("station")) != station:
                continue
            norm = _normalize_timetable_row(row, station)
            if norm is None:
                malformed += 1
            else:
                rows.append(norm)
    return rows, malformed, True


def _query_ddb_station_rows(table: Any, station: str) -> Tuple[List[Dict[str, Any]], int, Optional[str]]:
    """Query all timetable rows for a station from DynamoDB with pagination and loop guard.

    Returns `(valid_rows, malformed_count, error_msg)`. Malformed individual items are
    skipped rather than discarding valid records.
    """
    if table is None:
        return [], 0, "timetable_table_unavailable"
    rows: List[Dict[str, Any]] = []
    malformed = 0
    try:
        from boto3.dynamodb.conditions import Key

        last_key: Any = None
        seen_keys: set = set()
        pages = 0
        while pages < MAX_DDB_PAGES:
            pages += 1
            kwargs: Dict[str, Any] = {
                "KeyConditionExpression": Key("station").eq(station) & Key("depKey").gte("0000"),
                "Limit": 100,
            }
            if last_key is not None:
                kwargs["ExclusiveStartKey"] = last_key
            resp = table.query(**kwargs)
            for r in resp.get("Items", []):
                norm = _normalize_timetable_row(r, station)
                if norm is None:
                    malformed += 1
                else:
                    rows.append(norm)
            next_key = resp.get("LastEvaluatedKey")
            if not next_key:
                return rows, malformed, None
            key_sig = repr(sorted(next_key.items())) if isinstance(next_key, dict) else repr(next_key)
            if key_sig in seen_keys:
                emit_metrics({"RecommendationFailure": 1}, dimensions={"Service": "fogmode-common"})
                return rows, malformed, "dynamodb_pagination_loop_detected"
            seen_keys.add(key_sig)
            last_key = next_key
        emit_metrics({"RecommendationFailure": 1}, dimensions={"Service": "fogmode-common"})
        return rows, malformed, "dynamodb_pagination_limit_reached"
    except Exception as exc:
        emit_dynamodb_error("TimetableTable", "timetable_query", exc, service="fogmode-common")
        emit_metrics({"RecommendationFailure": 1}, dimensions={"Service": "fogmode-common"})
        return rows, malformed, f"dynamodb_query_failed: {type(exc).__name__}"


@dataclass
class RecommendationResult:
    """Structured recommendation output with coverage, exclusions, warnings, and explanation."""

    options: List[Dict[str, Any]] = field(default_factory=list)
    station: str = ""
    destination: Optional[str] = None
    coverageStatus: str = "MISSING_STATION"
    source: str = "none"
    isDemoTimetable: bool = False
    timetableFallbackUsed: bool = False
    timetableError: Optional[str] = None
    timetableStale: bool = False
    candidatesEvaluated: int = 0
    excludedCounts: Dict[str, int] = field(default_factory=dict)
    emptyReason: Optional[str] = None
    explanation: str = ""
    warnings: List[str] = field(default_factory=list)
    fetchedAt: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    bookabilityVerified: bool = False
    seatAvailabilityVerified: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _validate_rank_weights(rank_weights: Optional[Dict[str, float]]) -> Dict[str, float]:
    """Return merged ranking weights after verifying every override is finite and non-negative."""
    weights = dict(DEFAULT_RANK_WEIGHTS)
    if rank_weights is None:
        return weights
    if not isinstance(rank_weights, dict):
        raise ValueError("rank_weights must be a dict or None")
    for key, val in rank_weights.items():
        if key not in DEFAULT_RANK_WEIGHTS:
            raise ValueError(f"Unknown rank_weights key: {key!r}")
        if val is None or isinstance(val, bool):
            raise ValueError(f"rank_weights[{key!r}] must be a finite, non-negative number")
        try:
            f = float(val)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"rank_weights[{key!r}] must be a finite, non-negative number") from exc
        if not isfinite(f) or f < 0.0:
            raise ValueError(f"rank_weights[{key!r}] must be a finite, non-negative number")
        weights[key] = f
    return weights


def _evaluate_candidates(
    rows: Sequence[Dict[str, Any]],
    station: str,
    eta_min_of_day: float,
    mct_min: float,
    destination: Optional[str] = None,
    exclude_train: Optional[str] = None,
    k: int = 3,
    safety_margin_min: float = DEFAULT_SAFETY_MARGIN_MIN,
    status_lookup: Optional[StatusLookup] = None,
    now_min: Optional[float] = None,
    base_date: Optional[str] = None,
    source: str = "curated-demo-csv",
    is_demo_timetable: bool = True,
    timetable_stale: bool = False,
    timetable_fallback_used: bool = False,
    timetable_error: Optional[str] = None,
    feeder_eta_uncertain: bool = False,
    stale_threshold_min: float = STALE_THRESHOLD_MIN,
    max_rollover_days: int = 2,
    pre_malformed_count: int = 0,
    rank_weights: Optional[Dict[str, float]] = None,
    suppress_next_day_if_same_day: bool = False,
) -> RecommendationResult:
    if (
        safety_margin_min is None
        or isinstance(safety_margin_min, bool)
        or not isfinite(float(safety_margin_min))
        or float(safety_margin_min) < 0.0
    ):
        raise ValueError("safety_margin_min must be a finite, non-negative number")
    safety = float(safety_margin_min)
    weights = _validate_rank_weights(rank_weights)

    stn = _norm_stn(station) or ""
    target_dest = _norm_stn(destination)
    excl_train = str(exclude_train).strip() if exclude_train else None
    k = max(0, int(k))

    if not isfinite(float(eta_min_of_day)) or not isfinite(float(mct_min)) or mct_min < 0:
        return RecommendationResult(
            station=stn,
            destination=target_dest,
            coverageStatus="MISSING_STATION" if not rows else ("COVERED_DEMO" if is_demo_timetable else "COVERED"),
            source=source,
            isDemoTimetable=is_demo_timetable,
            timetableFallbackUsed=timetable_fallback_used,
            timetableError=timetable_error,
            timetableStale=timetable_stale,
            emptyReason="invalid_eta_or_mct",
            explanation="Backup train recommendations could not be calculated because arrival ETA or transfer time is invalid.",
            warnings=["Invalid arrival ETA or minimum connection time."],
        )

    warnings: List[str] = []
    if timetable_fallback_used:
        warnings.append("Primary timetable lookup returned no data; fell back to the curated demo timetable.")
    if timetable_error:
        warnings.append("Primary timetable query encountered an error; results may be incomplete.")
    if is_demo_timetable:
        warnings.append("Demo timetable only — covers a small curated subset of stations and trains, not live schedules.")
    if timetable_stale:
        warnings.append("Timetable data is marked stale — verify departures on official railway channels.")
    if feeder_eta_uncertain:
        warnings.append("Feeder arrival estimate is uncertain; allow extra transfer margin.")

    excluded: Dict[str, int] = {
        "excluded_train": 0,
        "wrong_destination": 0,
        "duplicate": 0,
        "malformed_row": max(0, int(pre_malformed_count)),
        "cancelled": 0,
        "short_terminated": 0,
        "insufficient_margin": 0,
        "not_operating_on_date": 0,
        "next_day_suppressed": 0,
    }

    valid_rows: List[Dict[str, Any]] = []
    for raw in rows:
        norm = _normalize_timetable_row(raw, stn)
        if norm is None:
            excluded["malformed_row"] += 1
        else:
            valid_rows.append(norm)

    if excluded["malformed_row"] > 0:
        warnings.append(f"Excluded {excluded['malformed_row']} malformed timetable record(s).")

    if not valid_rows:
        if excluded["malformed_row"] > 0:
            reason = "all_records_malformed"
            explanation = (
                f"All timetable records for station {stn} were malformed and excluded. "
                "Check official railway channels for onward trains."
            )
        else:
            reason = "missing_station_coverage"
            explanation = (
                f"No timetable coverage is available for interchange station {stn} in the current "
                f"{'demo timetable' if is_demo_timetable else 'timetable source'}. "
                "Check official railway channels for onward trains."
            )
            warnings.append(f"Station {stn} is not covered by the available timetable.")
        return RecommendationResult(
            station=stn,
            destination=target_dest,
            coverageStatus="MISSING_STATION",
            source=source,
            isDemoTimetable=is_demo_timetable,
            timetableFallbackUsed=timetable_fallback_used,
            timetableError=timetable_error,
            timetableStale=timetable_stale,
            candidatesEvaluated=len(rows) + max(0, int(pre_malformed_count)),
            excludedCounts={k_: v for k_, v in excluded.items() if v > 0},
            emptyReason=reason,
            explanation=explanation,
            warnings=warnings,
        )

    base_date_obj: Optional[date] = None
    if base_date:
        try:
            base_date_obj = date.fromisoformat(str(base_date))
        except ValueError:
            base_date_obj = None

    eta_int = int(eta_min_of_day)
    earliest = max(0, ceil(float(eta_min_of_day) + float(mct_min)))
    base_day_offset = earliest // 1440

    # Deduplicate raw schedule rows by (train, scheduled depMin % 1440) first.
    unique_rows: List[Dict[str, Any]] = []
    seen_schedule: set = set()
    dest_matched_count = 0
    for r in valid_rows:
        train = r["train"]
        dep = r["depMin"] % 1440
        sched_key = (train, dep)
        if sched_key in seen_schedule:
            excluded["duplicate"] += 1
            continue
        seen_schedule.add(sched_key)

        if excl_train and train == excl_train:
            excluded["excluded_train"] += 1
            continue

        row_dest = _norm_stn(r.get("destination")) or ""
        stops = _parse_stops(r.get("stops"))
        match_kind = _match_destination(row_dest, stops, target_dest)
        if match_kind is None:
            excluded["wrong_destination"] += 1
            continue
        dest_matched_count += 1
        unique_rows.append({**r, "train": train, "depMin": dep, "destination": row_dest, "stops": stops, "_match": match_kind})

    if target_dest is not None and dest_matched_count == 0:
        explanation = (
            f"No trains in the {'demo timetable' if is_demo_timetable else 'timetable'} "
            f"from {stn} reach {target_dest}. "
            "Timetable coverage may be incomplete — verify onward trains on official railway channels."
        )
        return RecommendationResult(
            station=stn,
            destination=target_dest,
            coverageStatus="NO_DESTINATION_MATCH",
            source=source,
            isDemoTimetable=is_demo_timetable,
            timetableFallbackUsed=timetable_fallback_used,
            timetableError=timetable_error,
            timetableStale=timetable_stale,
            candidatesEvaluated=len(rows),
            excludedCounts={k_: v for k_, v in excluded.items() if v > 0},
            emptyReason="no_matching_destination",
            explanation=explanation,
            warnings=warnings,
        )

    candidates: List[Tuple[tuple, Dict[str, Any]]] = []
    seen_option_keys: set = set()
    offsets = range(base_day_offset, base_day_offset + max(1, max_rollover_days))

    for r in unique_rows:
        train = r["train"]
        dep = r["depMin"]
        row_is_demo = is_demo_timetable or bool(r.get("isDemo")) or "(demo)" in r["name"].lower()
        found_for_row = False
        saw_cancelled = False
        saw_short = False
        saw_insufficient = False
        saw_not_operating = False
        row_run_days = _parse_running_days(r.get("runningDays"))

        for offset in offsets:
            sched_eff_dep = dep + offset * 1440
            dep_date_obj = (base_date_obj + timedelta(days=offset)) if base_date_obj else None
            dep_date_str = dep_date_obj.isoformat() if dep_date_obj else None
            if dep_date_obj is not None and row_run_days is not None:
                if not row_run_days[dep_date_obj.weekday()]:
                    saw_not_operating = True
                    continue

            raw_status = _lookup_backup_status(status_lookup, train, dep_date_str, stn)
            op_status = TrainStatus.UNKNOWN.value
            est_delay: Optional[float] = None
            status_stale = False
            status_clock_skew = False
            status_verified = False
            status_source = "none"

            if isinstance(raw_status, dict):
                raw_delay = raw_status.get("delay_min")
                if raw_delay is not None and not isinstance(raw_delay, bool):
                    try:
                        d_val = float(raw_delay)
                        if isfinite(d_val):
                            est_delay = d_val
                    except (TypeError, ValueError):
                        est_delay = None
                op_status = normalize_train_status(raw_status.get("status"), has_delay=est_delay is not None)
                status_source = str(raw_status.get("source", "status-provider"))

                if now_min is not None and raw_status.get("t_min") is not None:
                    try:
                        rep_t = float(raw_status["t_min"])
                        now_f = float(now_min)
                        if not isfinite(rep_t) or not isfinite(now_f):
                            status_stale = True
                        elif rep_t > now_f:
                            status_clock_skew = True
                        else:
                            status_stale = (now_f - rep_t) >= stale_threshold_min
                    except (TypeError, ValueError):
                        status_stale = True
                elif raw_status.get("stale_min") is not None:
                    raw_sm = raw_status["stale_min"]
                    if isinstance(raw_sm, bool):
                        status_stale = True
                    else:
                        try:
                            s_val = float(raw_sm)
                            if not isfinite(s_val):
                                status_stale = True
                            elif s_val < 0.0:
                                status_clock_skew = True
                            else:
                                status_stale = s_val >= stale_threshold_min
                        except (TypeError, ValueError):
                            status_stale = True

                if op_status == TrainStatus.CANCELLED.value:
                    saw_cancelled = True
                    continue

                if op_status == TrainStatus.SHORT_TERMINATED.value:
                    term_at = _norm_stn(raw_status.get("terminated_at"))
                    term_before = raw_status.get("terminated_before_transfer")
                    reaches_dest = (term_before is not True) and (target_dest is not None and term_at == target_dest)
                    if not reaches_dest:
                        saw_short = True
                        continue

                if op_status == TrainStatus.RUNNING.value and est_delay is not None and not status_stale and not status_clock_skew:
                    status_verified = True

            # Only shift departure later when a fresh, positive delay is confirmed (never assume early departure).
            delay_shift = est_delay if (status_verified and est_delay is not None and est_delay > 0.0) else 0.0
            eff_dep = sched_eff_dep + delay_shift
            if eff_dep < earliest:
                saw_insufficient = True
                continue

            opt_key = (offset, train, dep)
            if opt_key in seen_option_keys:
                continue
            seen_option_keys.add(opt_key)

            eff_dep_int = int(round(eff_dep))
            eff_day_offset = eff_dep_int // 1440
            eff_dep_mod = eff_dep_int % 1440
            eff_dep_date = (base_date_obj + timedelta(days=eff_day_offset)).isoformat() if base_date_obj else None

            wait_min = max(0, eff_dep_int - eta_int)
            margin_over_mct = round(wait_min - float(mct_min), 1)
            margin_over_rec = round(wait_min - (float(mct_min) + safety), 1)
            if margin_over_rec >= 0.0:
                margin_status = "COMFORTABLE"
            else:
                margin_status = "TIGHT"

            uncertainty_labels: List[str] = []
            if row_is_demo:
                uncertainty_labels.append("demo_timetable_only")
            if timetable_fallback_used:
                uncertainty_labels.append("dynamodb_fallback_to_demo_csv")
            if timetable_stale:
                uncertainty_labels.append("timetable_data_stale")
            if status_clock_skew:
                uncertainty_labels.append("backup_status_clock_skew")
            elif status_stale:
                uncertainty_labels.append("backup_status_stale")
            elif not status_verified:
                uncertainty_labels.append("backup_status_unverified")
            if margin_status == "TIGHT":
                uncertainty_labels.append("tight_connection_margin")
            if feeder_eta_uncertain:
                uncertainty_labels.append("feeder_eta_uncertain")
            if r["_match"] == "UNSPECIFIED":
                uncertainty_labels.append("destination_not_specified")

            if status_verified and not row_is_demo and not timetable_stale and not feeder_eta_uncertain:
                confidence = "HIGH"
            elif status_verified and not status_stale and not timetable_stale:
                confidence = "MEDIUM"
            else:
                confidence = "LOW"

            is_confirmed = bool(status_verified and not row_is_demo and not timetable_stale and not status_stale)

            if is_confirmed:
                advisory = "Live running status verified — still confirm seat availability officially."
            elif status_clock_skew:
                advisory = "Backup train status timestamp is in the future (clock skew) — verify live departure officially."
            elif status_stale:
                advisory = "Backup train status is stale — verify live departure on official channels."
            elif row_is_demo:
                advisory = "Unverified demo timetable entry — confirm live running status officially."
            else:
                advisory = "Scheduled timetable only; live status unverified — confirm officially."

            pos_delay = est_delay if (est_delay is not None and est_delay > 0.0) else 0.0
            row_dur = r.get("durationMin")
            dur_penalty = float(row_dur) * weights["duration_min"] if (row_dur is not None and float(row_dur) > 0.0) else 0.0
            rank_score = wait_min * weights["wait_min"] + pos_delay * weights["delay_min"] + dur_penalty
            if margin_status == "TIGHT":
                rank_score += weights["tight_margin"]
            if r["_match"] == "INTERMEDIATE_STOP":
                rank_score += weights["intermediate_stop"]
            elif r["_match"] == "UNSPECIFIED":
                rank_score += weights["unspecified_dest"]
            if confidence == "MEDIUM":
                rank_score += weights["medium_confidence"]
            elif confidence == "LOW":
                rank_score += weights["low_confidence"]
            if row_is_demo:
                rank_score += weights["demo_data"]
            if status_clock_skew:
                rank_score += weights["clock_skew"]

            is_same_day = eff_day_offset == base_day_offset
            option: Dict[str, Any] = {
                "station": stn,
                "train": train,
                "name": r["name"],
                "destination": r["destination"],
                "destinationMatch": r["_match"],
                "depMin": dep,
                "depLabel": _fmt_time(dep, offset),
                "scheduledDepLabel": _fmt_time(dep, offset),
                "estimatedDepMin": eff_dep_mod if status_verified else None,
                "estimatedDepLabel": _fmt_time(eff_dep_mod, eff_day_offset) if status_verified else None,
                "effectiveDepMin": eff_dep_int,
                "dayOffset": offset,
                "estimatedDayOffset": eff_day_offset,
                "nextDay": offset > 0,
                "sameDay": is_same_day,
                "departureDate": dep_date_str,
                "estimatedDepartureDate": eff_dep_date if status_verified else None,
                "waitMin": wait_min,
                "mctMin": round(float(mct_min), 1),
                "recommendedSafetyMarginMin": round(safety, 1),
                "marginOverMctMin": margin_over_mct,
                "marginOverRecommendedMin": margin_over_rec,
                "marginStatus": margin_status,
                "operationalStatus": op_status,
                "estimatedDelayMin": round(est_delay, 1) if est_delay is not None else None,
                "statusVerified": status_verified,
                "statusStale": status_stale,
                "statusClockSkew": status_clock_skew,
                "statusSource": status_source,
                "isDemoData": row_is_demo,
                "isConfirmedService": is_confirmed,
                "dataConfidence": confidence,
                "rankScore": round(rank_score, 1),
                "uncertaintyLabels": uncertainty_labels,
                "advisory": advisory,
                "source": source,
                "kind": "demo-timetable" if row_is_demo else "timetable",
                "whyRecommended": _build_why_recommended(
                    r["_match"], r["destination"], wait_min, margin_status, margin_over_rec, status_verified, row_is_demo, row_dur, same_day=is_same_day
                ),
                "durationMin": row_dur,
                "arrLabel": r.get("arrLabel"),
                "bookabilityVerified": False,
                "seatAvailabilityVerified": False,
            }

            sort_key = (
                round(rank_score, 4),
                eff_dep_int,
                wait_min,
                train,
            )
            candidates.append((sort_key, option))
            found_for_row = True
            # Only keep the earliest catchable occurrence of a given (train, dep)
            break

        if not found_for_row:
            if saw_cancelled:
                excluded["cancelled"] += 1
            elif saw_short:
                excluded["short_terminated"] += 1
            elif saw_insufficient:
                excluded["insufficient_margin"] += 1
            elif saw_not_operating:
                excluded["not_operating_on_date"] += 1

    candidates.sort(key=lambda pair: (0 if pair[1].get("sameDay") else 1, pair[0]))
    same_day_cands = [pair for pair in candidates if pair[1].get("sameDay")]
    later_day_cands = [pair for pair in candidates if not pair[1].get("sameDay")]
    if suppress_next_day_if_same_day and same_day_cands and later_day_cands:
        excluded["next_day_suppressed"] = len(later_day_cands)
        selected_cands = same_day_cands[:k]
    else:
        selected_cands = candidates[:k]
        if not same_day_cands and later_day_cands:
            warnings.append("No suitable same-day backup trains remain; showing next-day alternatives.")
    top_options: List[Dict[str, Any]] = []
    for idx, (_, opt) in enumerate(selected_cands, start=1):
        opt["rank"] = idx
        top_options.append(opt)

    if any(not o["statusVerified"] for o in top_options):
        warnings.append("Live operational status is unverified for one or more backup trains — do not assume they are on time.")

    coverage = "COVERED_DEMO" if is_demo_timetable else "COVERED"
    nonzero_excluded = {k_: v for k_, v in excluded.items() if v > 0}

    if not top_options:
        if excluded["cancelled"] + excluded["short_terminated"] > 0 and dest_matched_count > 0:
            empty_reason = "all_candidates_cancelled_or_disrupted"
            explanation = (
                f"All matching backup trains from {stn}"
                + (f" to {target_dest}" if target_dest else "")
                + " were excluded because they are cancelled or short-terminated."
            )
        elif excluded["insufficient_margin"] > 0:
            empty_reason = "insufficient_connection_margin"
            explanation = (
                f"No matching backup trains from {stn}"
                + (f" to {target_dest}" if target_dest else "")
                + f" meet the minimum connection time of {round(float(mct_min))} min."
            )
        else:
            empty_reason = "no_suitable_backup"
            explanation = (
                f"No suitable backup trains were found from {stn}"
                + (f" to {target_dest}" if target_dest else "")
                + " in the available timetable."
            )
    else:
        unverified_note = " (unverified schedule — confirm live status)" if any(not o["statusVerified"] for o in top_options) else ""
        explanation = (
            f"Found {len(top_options)} candidate backup train(s) from {stn}"
            + (f" to {target_dest}" if target_dest else "")
            + f" ranked by destination match, transfer margin, confidence, and departure time{unverified_note}."
        )
        empty_reason = None

    return RecommendationResult(
        options=top_options,
        station=stn,
        destination=target_dest,
        coverageStatus=coverage,
        source=source,
        isDemoTimetable=is_demo_timetable,
        timetableFallbackUsed=timetable_fallback_used,
        timetableError=timetable_error,
        timetableStale=timetable_stale,
        candidatesEvaluated=len(rows),
        excludedCounts=nonzero_excluded,
        emptyReason=empty_reason,
        explanation=explanation,
        warnings=warnings,
    )


def normalize_and_recommend_rows(
    raw_rows: Sequence[Any],
    station: str,
    eta_min_of_day: float,
    mct_min: float,
    destination: Optional[str] = None,
    exclude_train: Optional[str] = None,
    k: int = 3,
    safety_margin_min: float = DEFAULT_SAFETY_MARGIN_MIN,
    status_lookup: Optional[StatusLookup] = None,
    now_min: Optional[float] = None,
    base_date: Optional[str] = None,
    source: str = "external-timetable",
    is_demo_timetable: bool = False,
    timetable_stale: bool = False,
    feeder_eta_uncertain: bool = False,
    pre_malformed_count: int = 0,
    rank_weights: Optional[Dict[str, float]] = None,
    suppress_next_day_if_same_day: bool = False,
    coverage_status_override: Optional[str] = None,
    kind_override: Optional[str] = None,
    include_legacy_flags: bool = False,
    extra_warnings: Optional[Sequence[str]] = None,
) -> RecommendationResult:
    """Validate, normalize, deduplicate, and rank arbitrary schedule rows through `_evaluate_candidates`.

    Preserves optional display metadata (`arrLabel`, `durationMin`) keyed by `(train, depMin)`
    and attaches legacy `isDemo`/`verified` booleans only when `include_legacy_flags=True`.
    """
    _validate_rank_weights(rank_weights)
    stn = _norm_stn(station) or ""
    rows: List[Dict[str, Any]] = []
    malformed = max(0, int(pre_malformed_count))
    extras_by_key: Dict[Tuple[str, int], Dict[str, Any]] = {}
    for raw in raw_rows or ():
        norm = _normalize_timetable_row(raw, stn)
        if norm is None:
            malformed += 1
            continue
        rows.append(norm)
        key = (norm["train"], norm["depMin"])
        if key not in extras_by_key and isinstance(raw, dict):
            extra: Dict[str, Any] = {}
            if raw.get("arrLabel") is not None:
                extra["arrLabel"] = str(raw["arrLabel"])
            if raw.get("durationMin") is not None and not isinstance(raw.get("durationMin"), bool):
                try:
                    dur = float(raw["durationMin"])
                    if isfinite(dur) and dur >= 0:
                        extra["durationMin"] = int(dur) if dur == int(dur) else round(dur, 1)
                except (TypeError, ValueError):
                    pass
            if extra:
                extras_by_key[key] = extra

    res = _evaluate_candidates(
        rows=rows,
        station=stn,
        eta_min_of_day=eta_min_of_day,
        mct_min=mct_min,
        destination=destination,
        exclude_train=exclude_train,
        k=k,
        safety_margin_min=safety_margin_min,
        status_lookup=status_lookup,
        now_min=now_min,
        base_date=base_date,
        source=source,
        is_demo_timetable=is_demo_timetable,
        timetable_stale=timetable_stale,
        feeder_eta_uncertain=feeder_eta_uncertain,
        pre_malformed_count=malformed,
        rank_weights=rank_weights,
        suppress_next_day_if_same_day=suppress_next_day_if_same_day,
    )

    for opt in res.options:
        key = (str(opt.get("train", "")), int(opt.get("depMin", -1)))
        if key in extras_by_key:
            opt.update(extras_by_key[key])
        arr_lbl = str(opt.get("arrLabel") or "").strip()
        if not opt.get("estimatedArrLabel") and opt.get("durationMin") is not None:
            try:
                tot = int(opt.get("effectiveDepMin", opt.get("depMin", 0))) + int(round(float(opt["durationMin"])))
                opt["estimatedArrLabel"] = _fmt_time(tot % 1440, tot // 1440)
            except (TypeError, ValueError):
                pass
        elif arr_lbl and ":" in arr_lbl and opt.get("statusVerified") and opt.get("estimatedDelayMin") is not None:
            try:
                ah, am = arr_lbl.split(":")[:2]
                arr_mod = int(ah) * 60 + int(am)
                dep_mod = int(opt.get("depMin", 0))
                day_off = int(opt.get("dayOffset", 0)) + (1 if arr_mod < dep_mod else 0)
                est_arr_min = day_off * 1440 + arr_mod + int(round(float(opt["estimatedDelayMin"])))
                opt["estimatedArrLabel"] = _fmt_time(est_arr_min % 1440, est_arr_min // 1440)
            except (TypeError, ValueError):
                pass
        if kind_override:
            opt["kind"] = kind_override
        if include_legacy_flags:
            opt["isDemo"] = bool(opt.get("isDemoData", False))
            opt["verified"] = bool(opt.get("statusVerified", False))

    if coverage_status_override and res.options:
        res.coverageStatus = coverage_status_override
    if extra_warnings:
        for w in extra_warnings:
            if w and w not in res.warnings:
                res.warnings.append(w)
    return res


def recommend_services_from_csv(
    station: str,
    eta_min_of_day: float,
    mct_min: float,
    destination: Optional[str] = None,
    exclude_train: Optional[str] = None,
    k: int = 3,
    safety_margin_min: float = DEFAULT_SAFETY_MARGIN_MIN,
    status_lookup: Optional[StatusLookup] = None,
    now_min: Optional[float] = None,
    base_date: Optional[str] = None,
    timetable_stale: bool = False,
    feeder_eta_uncertain: bool = False,
    csv_path: Optional[Path] = None,
    rank_weights: Optional[Dict[str, float]] = None,
    suppress_next_day_if_same_day: bool = False,
) -> RecommendationResult:
    """Return a structured `RecommendationResult` using the local curated demo CSV."""
    _validate_rank_weights(rank_weights)
    stn = _norm_stn(station) or ""
    rows, malformed, _ = _load_csv_rows(stn, csv_path=csv_path)
    return _evaluate_candidates(
        rows=rows,
        station=stn,
        eta_min_of_day=eta_min_of_day,
        mct_min=mct_min,
        destination=destination,
        exclude_train=exclude_train,
        k=k,
        safety_margin_min=safety_margin_min,
        status_lookup=status_lookup,
        now_min=now_min,
        base_date=base_date,
        source="curated-demo-csv",
        is_demo_timetable=True,
        timetable_stale=timetable_stale,
        feeder_eta_uncertain=feeder_eta_uncertain,
        pre_malformed_count=malformed,
        rank_weights=rank_weights,
        suppress_next_day_if_same_day=suppress_next_day_if_same_day,
    )


def recommend_services(
    table: Any,
    station: str,
    eta_min_of_day: float,
    mct_min: float,
    destination: Optional[str] = None,
    exclude_train: Optional[str] = None,
    k: int = 3,
    safety_margin_min: float = DEFAULT_SAFETY_MARGIN_MIN,
    status_lookup: Optional[StatusLookup] = None,
    now_min: Optional[float] = None,
    base_date: Optional[str] = None,
    timetable_stale: bool = False,
    feeder_eta_uncertain: bool = False,
    csv_path: Optional[Path] = None,
    rank_weights: Optional[Dict[str, float]] = None,
    allow_demo_fallback: bool = True,
    suppress_next_day_if_same_day: bool = False,
) -> RecommendationResult:
    """Query DynamoDB timetable (falling back to curated demo CSV if empty) and return `RecommendationResult`."""
    _validate_rank_weights(rank_weights)
    stn = _norm_stn(station) or ""
    ddb_rows, ddb_malformed, err = _query_ddb_station_rows(table, stn)
    if ddb_rows or ddb_malformed > 0:
        return _evaluate_candidates(
            rows=ddb_rows,
            station=stn,
            eta_min_of_day=eta_min_of_day,
            mct_min=mct_min,
            destination=destination,
            exclude_train=exclude_train,
            k=k,
            safety_margin_min=safety_margin_min,
            status_lookup=status_lookup,
            now_min=now_min,
            base_date=base_date,
            source="dynamodb-timetable",
            is_demo_timetable=False,
            timetable_stale=timetable_stale,
            timetable_error=err,
            feeder_eta_uncertain=feeder_eta_uncertain,
            pre_malformed_count=ddb_malformed,
            rank_weights=rank_weights,
            suppress_next_day_if_same_day=suppress_next_day_if_same_day,
        )

    if not allow_demo_fallback:
        return RecommendationResult(
            station=stn,
            destination=_norm_stn(destination),
            coverageStatus="UNAVAILABLE",
            source="dynamodb-timetable",
            isDemoTimetable=False,
            timetableFallbackUsed=False,
            timetableError=err,
            emptyReason="no_verified_timetable",
            explanation=(
                f"No verified backup timetable is currently available from {stn}. "
                "Please check official IRCTC/NTES schedules."
            ),
            warnings=["No verified timetable records found; static demo timetable is suppressed for live journeys."],
            options=[],
        )

    csv_rows, csv_malformed, _ = _load_csv_rows(stn, csv_path=csv_path)
    return _evaluate_candidates(
        rows=csv_rows,
        station=stn,
        eta_min_of_day=eta_min_of_day,
        mct_min=mct_min,
        destination=destination,
        exclude_train=exclude_train,
        k=k,
        safety_margin_min=safety_margin_min,
        status_lookup=status_lookup,
        now_min=now_min,
        base_date=base_date,
        source="curated-demo-csv",
        is_demo_timetable=True,
        timetable_stale=timetable_stale,
        timetable_fallback_used=True,
        timetable_error=err,
        feeder_eta_uncertain=feeder_eta_uncertain,
        pre_malformed_count=csv_malformed,
        rank_weights=rank_weights,
        suppress_next_day_if_same_day=suppress_next_day_if_same_day,
    )


def next_services_from_csv(
    station: str,
    eta_min_of_day: float,
    mct_min: float,
    exclude_train: Optional[str] = None,
    k: int = 3,
    destination: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Backward-compatible list wrapper around `recommend_services_from_csv`."""
    return recommend_services_from_csv(
        station=station,
        eta_min_of_day=eta_min_of_day,
        mct_min=mct_min,
        destination=destination,
        exclude_train=exclude_train,
        k=k,
    ).options


def next_services(
    table: Any,
    station: str,
    eta_min_of_day: float,
    mct_min: float,
    exclude_train: Optional[str] = None,
    k: int = 3,
    destination: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Backward-compatible list wrapper around `recommend_services`."""
    return recommend_services(
        table=table,
        station=station,
        eta_min_of_day=eta_min_of_day,
        mct_min=mct_min,
        destination=destination,
        exclude_train=exclude_train,
        k=k,
    ).options
