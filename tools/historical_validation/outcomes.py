"""Explicit historical outcome definitions, leakage guards, and chronological splits."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from tools.historical_validation import (
    DISRUPTED_STATUSES,
    IST,
    NOT_STARTED_STATUS,
    POST_RUN_LEAKAGE_COLUMNS,
)


def assert_no_post_run_leakage(features: Mapping[str, Any]) -> None:
    """Raise ValueError if any post-run outcome column appears in a prediction-time feature dict."""
    forbidden = sorted(k for k in features.keys() if k in POST_RUN_LEAKAGE_COLUMNS)
    if forbidden:
        raise ValueError(
            f"Data leakage detected: post-run columns present in prediction-time features: {', '.join(forbidden)}"
        )


def _service_date_ist(dt: Optional[datetime]) -> Optional[date]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        raise ValueError("Naive datetime encountered while deriving IST service date")
    return dt.astimezone(IST).date()


def extract_delay_outcomes(rows: Sequence[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """Partition stop-level delay records into explicit reported, estimated, missing, and non-completed cohorts.

    Primary delay evaluation MUST use `reported_completed` only.
    Estimated (`reported=False` with non-null actual) and non-completed runs are never
    mixed into the primary cohort.
    """
    buckets: Dict[str, List[Dict[str, Any]]] = {
        "arrival_reported_completed": [],
        "arrival_estimated_completed": [],
        "arrival_anomalous_completed": [],
        "arrival_missing_or_null": [],
        "departure_reported_completed": [],
        "departure_estimated_completed": [],
        "departure_anomalous_completed": [],
        "departure_missing_or_null": [],
        "not_started": [],
        "non_completed": [],
    }
    for r in rows:
        status = str(r.get("status") or "missing")
        if status == NOT_STARTED_STATUS:
            buckets["not_started"].append({
                "train_number": r["train_number"],
                "station_code": r["station_code"],
                "start_date": r["start_date"].isoformat() if isinstance(r.get("start_date"), date) else r.get("start_date"),
                "service_date_arrival": _service_date_ist(r.get("scheduled_arrival")),
                "service_date_departure": _service_date_ist(r.get("scheduled_departure")),
                "status": status,
                "seq": r.get("seq"),
            })
            continue
        if status != "completed":
            buckets["non_completed"].append({
                "train_number": r["train_number"],
                "station_code": r["station_code"],
                "start_date": r["start_date"].isoformat() if isinstance(r.get("start_date"), date) else r.get("start_date"),
                "service_date_arrival": _service_date_ist(r.get("scheduled_arrival")),
                "service_date_departure": _service_date_ist(r.get("scheduled_departure")),
                "status": status,
                "seq": r.get("seq"),
            })
            continue

        # Arrival (screened independently of departure)
        sched_a = r.get("scheduled_arrival")
        act_a = r.get("actual_arrival")
        if r.get("has_arrival_anomaly") and sched_a is not None:
            delay_a_raw = r.get("arrival_delay_min")
            buckets["arrival_anomalous_completed"].append({
                "train_number": r["train_number"],
                "station_code": r["station_code"],
                "start_date": r["start_date"],
                "service_date": _service_date_ist(sched_a),
                "scheduled": sched_a,
                "actual": act_a,
                "delay_min": int(delay_a_raw) if delay_a_raw is not None else None,
                "reported": bool(r.get("arrival_reported")),
                "anomalies": list(r.get("arrival_anomalies") or []),
                "exclusion_reason": "arrival_anomaly",
                "status": "completed",
            })
        elif sched_a is not None and act_a is not None:
            delay_a = r.get("arrival_delay_min")
            if delay_a is None:
                delay_a = int(round((act_a - sched_a).total_seconds() / 60.0))
            rec_a = {
                "train_number": r["train_number"],
                "station_code": r["station_code"],
                "start_date": r["start_date"],
                "service_date": _service_date_ist(sched_a),
                "scheduled": sched_a,
                "actual": act_a,
                "delay_min": int(delay_a),
                "reported": bool(r.get("arrival_reported")),
                "run_quality": r.get("run_quality"),
                "status": "completed",
            }
            if rec_a["reported"]:
                buckets["arrival_reported_completed"].append(rec_a)
            else:
                buckets["arrival_estimated_completed"].append(rec_a)
        elif sched_a is not None:
            buckets["arrival_missing_or_null"].append({
                "train_number": r["train_number"],
                "station_code": r["station_code"],
                "service_date": _service_date_ist(sched_a),
                "reason": "missing_actual_arrival",
            })

        # Departure (screened independently of arrival)
        sched_d = r.get("scheduled_departure")
        act_d = r.get("actual_departure")
        if r.get("has_departure_anomaly") and sched_d is not None:
            delay_d_raw = r.get("departure_delay_min")
            buckets["departure_anomalous_completed"].append({
                "train_number": r["train_number"],
                "station_code": r["station_code"],
                "start_date": r["start_date"],
                "service_date": _service_date_ist(sched_d),
                "scheduled": sched_d,
                "actual": act_d,
                "delay_min": int(delay_d_raw) if delay_d_raw is not None else None,
                "reported": bool(r.get("departure_reported")),
                "anomalies": list(r.get("departure_anomalies") or []),
                "exclusion_reason": "departure_anomaly",
                "status": "completed",
            })
        elif sched_d is not None and act_d is not None:
            delay_d = r.get("departure_delay_min")
            if delay_d is None:
                delay_d = int(round((act_d - sched_d).total_seconds() / 60.0))
            rec_d = {
                "train_number": r["train_number"],
                "station_code": r["station_code"],
                "start_date": r["start_date"],
                "service_date": _service_date_ist(sched_d),
                "scheduled": sched_d,
                "actual": act_d,
                "delay_min": int(delay_d),
                "reported": bool(r.get("departure_reported")),
                "run_quality": r.get("run_quality"),
                "status": "completed",
            }
            if rec_d["reported"]:
                buckets["departure_reported_completed"].append(rec_d)
            else:
                buckets["departure_estimated_completed"].append(rec_d)
        elif sched_d is not None:
            buckets["departure_missing_or_null"].append({
                "train_number": r["train_number"],
                "station_code": r["station_code"],
                "service_date": _service_date_ist(sched_d),
                "reason": "missing_actual_departure",
            })

    return buckets


def evaluate_connection_pair(
    inbound: Dict[str, Any],
    outbound: Dict[str, Any],
    mct_min: float,
    *,
    max_gap_min: float = 720.0,
    screen_anomalies: bool = True,
    require_reported: bool = True,
    exclude_repeated_station: bool = False,
) -> Dict[str, Any]:
    """Evaluate a single matched `(inbound_arrival_row, outbound_departure_row)` pair.

    Primary binary outcomes (`SUCCESSFUL` / `MISSED`) require:
      - Both runs have `status == "completed"`.
      - Non-null scheduled & actual timestamps in IST.
      - Scheduled gap `0 < sched_dep2 - sched_arr1 <= max_gap_min`.
      - `arrival_reported` is True on inbound AND `departure_reported` is True on outbound.

    Boundary rule:
      - `actual_margin_min = (actual_dep2 - actual_arr1)/60 - mct_min`
      - `actual_margin_min >= 0` -> `SUCCESSFUL` (exact MCT boundary counts as successful)
      - `actual_margin_min < 0`  -> `MISSED`

    Missing actual times are NEVER treated as proof of a missed connection; they are
    explicitly excluded with `exclusion_reason`.
    """
    sched_a = inbound.get("scheduled_arrival")
    sched_d = outbound.get("scheduled_departure")
    transfer_date = _service_date_ist(sched_a) if sched_a is not None else None
    gap_min: Optional[float] = None
    crosses_midnight = False
    if sched_a is not None and sched_d is not None:
        gap_min = round((sched_d - sched_a).total_seconds() / 60.0, 2)
        crosses_midnight = _service_date_ist(sched_d) != _service_date_ist(sched_a)

    base: Dict[str, Any] = {
        "inbound_train": inbound.get("train_number"),
        "outbound_train": outbound.get("train_number"),
        "station": inbound.get("station_code"),
        "inbound_start_date": inbound.get("start_date"),
        "outbound_start_date": outbound.get("start_date"),
        "transfer_date": transfer_date,
        "outbound_service_date": _service_date_ist(sched_d) if sched_d is not None else None,
        "crosses_midnight": crosses_midnight,
        "gap_min": gap_min,
        "mct_min": float(mct_min),
        "planned_buffer_min": round(gap_min - float(mct_min), 2) if gap_min is not None else None,
        "inbound_status": inbound.get("status"),
        "outbound_status": outbound.get("status"),
        "actual_margin_min": None,
        "outcome": "EXCLUDED",
        "exclusion_reason": None,
        "is_primary": False,
    }

    if float(mct_min) < 0:
        base["exclusion_reason"] = "invalid_mct"
        return base
    if inbound.get("station_code") != outbound.get("station_code"):
        base["exclusion_reason"] = "station_mismatch"
        return base
    if inbound.get("train_number") == outbound.get("train_number"):
        base["exclusion_reason"] = "same_train"
        return base
    if sched_a is None or sched_d is None:
        base["exclusion_reason"] = "missing_scheduled_time"
        return base
    assert gap_min is not None
    if gap_min <= 0 or gap_min > max_gap_min:
        base["exclusion_reason"] = "invalid_transfer_gap"
        return base

    in_status = str(inbound.get("status") or "missing")
    out_status = str(outbound.get("status") or "missing")
    if in_status == NOT_STARTED_STATUS:
        base["outcome"] = "NOT_STARTED_EXCLUDED"
        base["exclusion_reason"] = "inbound_not_started"
        return base
    if out_status == NOT_STARTED_STATUS:
        base["outcome"] = "NOT_STARTED_EXCLUDED"
        base["exclusion_reason"] = "outbound_not_started"
        return base
    if in_status != "completed":
        base["outcome"] = "DISRUPTED_EXCLUDED" if in_status in DISRUPTED_STATUSES else "EXCLUDED"
        base["exclusion_reason"] = f"inbound_{in_status}"
        return base
    if out_status != "completed":
        base["outcome"] = "DISRUPTED_EXCLUDED" if out_status in DISRUPTED_STATUSES else "EXCLUDED"
        base["exclusion_reason"] = f"outbound_{out_status}"
        return base

    if exclude_repeated_station:
        if inbound.get("is_repeated_station_in_run"):
            base["exclusion_reason"] = "inbound_repeated_station_in_run"
            return base
        if outbound.get("is_repeated_station_in_run"):
            base["exclusion_reason"] = "outbound_repeated_station_in_run"
            return base

    if screen_anomalies:
        if inbound.get("has_arrival_anomaly"):
            base["outcome"] = "ANOMALY_EXCLUDED"
            base["exclusion_reason"] = "inbound_arrival_anomaly"
            base["inbound_arrival_anomalies"] = list(inbound.get("arrival_anomalies") or [])
            return base
        if outbound.get("has_departure_anomaly"):
            base["outcome"] = "ANOMALY_EXCLUDED"
            base["exclusion_reason"] = "outbound_departure_anomaly"
            base["outbound_departure_anomalies"] = list(outbound.get("departure_anomalies") or [])
            return base

    act_a = inbound.get("actual_arrival")
    act_d = outbound.get("actual_departure")
    if act_a is None:
        base["exclusion_reason"] = "missing_inbound_actual"
        return base
    if act_d is None:
        base["exclusion_reason"] = "missing_outbound_actual"
        return base

    if require_reported:
        if not bool(inbound.get("arrival_reported")):
            base["exclusion_reason"] = "estimated_inbound_actual"
            return base
        if not bool(outbound.get("departure_reported")):
            base["exclusion_reason"] = "estimated_outbound_actual"
            return base

    actual_gap_min = (act_d - act_a).total_seconds() / 60.0
    actual_margin_min = round(actual_gap_min - float(mct_min), 2)
    base["actual_margin_min"] = actual_margin_min
    base["outcome"] = "SUCCESSFUL" if actual_margin_min >= 0.0 else "MISSED"
    base["is_primary"] = True
    return base


def match_journeys(
    rows: Sequence[Dict[str, Any]],
    journeys: Sequence[Mapping[str, Any]],
    default_mct_min: float = 20.0,
) -> List[Dict[str, Any]]:
    """Match requested journey specs against ingested rows using exact IST **service dates**.

    Each journey dict specifies:
      - `inbound_train`, `outbound_train`, `station`, `transfer_date` (YYYY-MM-DD or `date`)
      - optional `outbound_service_date` (defaults to `transfer_date`, or `transfer_date + 1`
        when `crosses_midnight=True`), `mct_min`.

    Matches `DATE(scheduled_arrival)` for inbound and `DATE(scheduled_departure)` for
    outbound (NEVER `start_date`, which differs for overnight/multi-day trains).
    """
    arr_index: Dict[Tuple[str, str, date], List[Dict[str, Any]]] = {}
    dep_index: Dict[Tuple[str, str, date], List[Dict[str, Any]]] = {}
    for r in rows:
        tno = str(r["train_number"])
        stn = str(r["station_code"])
        sa_d = _service_date_ist(r.get("scheduled_arrival"))
        sd_d = _service_date_ist(r.get("scheduled_departure"))
        if sa_d is not None:
            arr_index.setdefault((tno, stn, sa_d), []).append(r)
        if sd_d is not None:
            dep_index.setdefault((tno, stn, sd_d), []).append(r)

    results: List[Dict[str, Any]] = []
    for j in journeys:
        in_t = str(j["inbound_train"]).strip()
        out_t = str(j["outbound_train"]).strip()
        stn = str(j["station"]).strip().upper()
        td_raw = j["transfer_date"]
        td = td_raw if isinstance(td_raw, date) else date.fromisoformat(str(td_raw))
        od_raw = j.get("outbound_service_date")
        if od_raw is not None:
            od = od_raw if isinstance(od_raw, date) else date.fromisoformat(str(od_raw))
        elif j.get("crosses_midnight"):
            od = td + timedelta(days=1)
        else:
            od = td
        mct = float(j.get("mct_min", default_mct_min))

        in_matches = arr_index.get((in_t, stn, td), [])
        out_matches = dep_index.get((out_t, stn, od), [])
        if not in_matches or not out_matches:
            results.append({
                "inbound_train": in_t,
                "outbound_train": out_t,
                "station": stn,
                "transfer_date": td,
                "outbound_service_date": od,
                "mct_min": mct,
                "outcome": "EXCLUDED",
                "exclusion_reason": "missing_inbound_row" if not in_matches else "missing_outbound_row",
                "is_primary": False,
            })
            continue
        if len(in_matches) > 1 or len(out_matches) > 1:
            results.append({
                "inbound_train": in_t,
                "outbound_train": out_t,
                "station": stn,
                "transfer_date": td,
                "outbound_service_date": od,
                "mct_min": mct,
                "outcome": "EXCLUDED",
                "exclusion_reason": "ambiguous_match",
                "is_primary": False,
            })
            continue
        results.append(evaluate_connection_pair(in_matches[0], out_matches[0], mct))
    return results


def discover_connection_pairs(
    rows: Sequence[Dict[str, Any]],
    station_mct: Mapping[str, float],
    *,
    max_gap_min: float = 720.0,
    max_pairs: int = 10000,
    screen_anomalies: bool = True,
    require_reported: bool = True,
    exclude_repeated_station: bool = False,
) -> List[Dict[str, Any]]:
    """Construct feasible same-station interchange pairs from ingested rows (including cross-midnight)."""
    by_stn: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        stn = str(r["station_code"])
        if stn in station_mct:
            by_stn.setdefault(stn, []).append(r)

    pairs: List[Dict[str, Any]] = []
    for stn in sorted(by_stn.keys()):
        mct = float(station_mct[stn])
        stn_rows = by_stn[stn]
        arrivals = [r for r in stn_rows if r.get("scheduled_arrival") is not None]
        departures = sorted(
            (r for r in stn_rows if r.get("scheduled_departure") is not None),
            key=lambda x: x["scheduled_departure"],
        )
        for ar in arrivals:
            sa = ar["scheduled_arrival"]
            for dp in departures:
                sd = dp["scheduled_departure"]
                diff_min = (sd - sa).total_seconds() / 60.0
                if diff_min <= 0:
                    continue
                if diff_min > max_gap_min:
                    break
                if ar["train_number"] == dp["train_number"]:
                    continue
                pairs.append(
                    evaluate_connection_pair(
                        ar,
                        dp,
                        mct,
                        max_gap_min=max_gap_min,
                        screen_anomalies=screen_anomalies,
                        require_reported=require_reported,
                        exclude_repeated_station=exclude_repeated_station,
                    )
                )
                if len(pairs) >= max_pairs:
                    return pairs
    return pairs


def assign_chronological_splits(
    records: Sequence[Mapping[str, Any]],
    date_key: str = "transfer_date",
    *,
    train_frac: float = 0.50,
    val_frac: float = 0.20,
    embargo_days: int = 2,
    right_censor_days: int = 3,
    max_dataset_date: Optional[date] = None,
) -> Dict[str, Any]:
    """Assign each record strictly chronologically to train/embargo/val/test/excluded_right_censored.

    - Excludes the final `right_censor_days` calendar days relative to `max_dataset_date`
      (or the maximum observed date) to eliminate right-censoring bias from unfinished runs.
    - Inserts `embargo_days` between train & val and between val & test so multi-day runs
      and same-day fog events cannot straddle split boundaries.
    """
    if not (0.0 < train_frac < 1.0) or not (0.0 <= val_frac < 1.0) or (train_frac + val_frac) >= 1.0:
        raise ValueError("train_frac and val_frac must sum to < 1.0")
    if embargo_days < 0 or right_censor_days < 0:
        raise ValueError("embargo_days and right_censor_days must be non-negative")

    all_dates: List[date] = []
    parsed: List[Optional[date]] = []
    for r in records:
        v = r.get(date_key)
        if isinstance(v, datetime):
            d = v.date()
        elif isinstance(v, date):
            d = v
        elif isinstance(v, str) and v.strip():
            d = date.fromisoformat(v.strip())
        else:
            d = None
        parsed.append(d)
        if d is not None:
            all_dates.append(d)

    if not all_dates:
        return {"assignments": ["missing_date" for _ in records], "counts": {"missing_date": len(records)}, "boundaries": None}

    hi_date = max_dataset_date if max_dataset_date is not None else max(all_dates)
    censor_cutoff = hi_date - timedelta(days=right_censor_days) if right_censor_days > 0 else hi_date
    lo_date = min(all_dates)
    eligible_days: List[date] = []
    cur = lo_date
    while cur <= censor_cutoff:
        eligible_days.append(cur)
        cur += timedelta(days=1)

    n_elig = len(eligible_days)
    n_train = max(1, int(round(n_elig * train_frac))) if n_elig > 0 else 0
    n_val = int(round(n_elig * val_frac)) if n_elig > 0 else 0

    train_end_idx = n_train - 1
    emb1_end_idx = train_end_idx + embargo_days
    val_start_idx = emb1_end_idx + 1
    val_end_idx = val_start_idx + n_val - 1 if n_val > 0 else emb1_end_idx
    emb2_end_idx = val_end_idx + (embargo_days if n_val > 0 else 0)
    test_start_idx = emb2_end_idx + 1

    day_label: Dict[date, str] = {}
    for i, d in enumerate(eligible_days):
        if i <= train_end_idx:
            day_label[d] = "train"
        elif i <= emb1_end_idx:
            day_label[d] = "embargo"
        elif n_val > 0 and i <= val_end_idx:
            day_label[d] = "val"
        elif n_val > 0 and i <= emb2_end_idx:
            day_label[d] = "embargo"
        elif i >= test_start_idx:
            day_label[d] = "test"
        else:
            day_label[d] = "embargo"

    assignments: List[str] = []
    counts: Dict[str, int] = {}
    for d in parsed:
        if d is None:
            lbl = "missing_date"
        elif right_censor_days > 0 and d > censor_cutoff:
            lbl = "excluded_right_censored"
        else:
            lbl = day_label.get(d, "embargo")
        assignments.append(lbl)
        counts[lbl] = counts.get(lbl, 0) + 1

    return {
        "assignments": assignments,
        "counts": counts,
        "boundaries": {
            "minDate": lo_date.isoformat(),
            "maxDatasetDate": hi_date.isoformat(),
            "rightCensorCutoffInclusive": censor_cutoff.isoformat(),
            "eligibleCalendarDays": n_elig,
            "embargoDays": embargo_days,
            "rightCensorDays": right_censor_days,
            "trainDates": sorted(d.isoformat() for d, l in day_label.items() if l == "train"),
            "valDates": sorted(d.isoformat() for d, l in day_label.items() if l == "val"),
            "testDates": sorted(d.isoformat() for d, l in day_label.items() if l == "test"),
        },
    }
