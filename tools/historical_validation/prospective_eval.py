"""Offline outcome matching and genuine prospective validation framework (Phase 6D.5).

Strictly offline / dev-only — never imported by production Lambda handlers under `src/`.
Matches archived, immutable prediction snapshots (built by `src/common/prospective.py`)
against post-run actual train outcomes (e.g. `pjay-in/indian-railways-delays` `2026-10-10_`
or verified NTES/RailRadar post-run records) WITHOUT mutating original snapshots or allowing
post-event information to leak into prediction-time inputs.

IMPORTANT: Accuracy and calibration metrics are gated behind `min_runs_required` and
`min_positives_required`. Do NOT publish accuracy or calibration claims while
`readyForAccuracyClaims` is False.
"""
from __future__ import annotations

import copy
import math
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

_SRC_DIR = str(Path(__file__).resolve().parents[2] / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from common.prospective import (
    OUTCOME_FIELDS_FORBIDDEN_IN_SNAPSHOT,
    verify_snapshot_integrity,
)

IST = timezone(timedelta(hours=5, minutes=30), name="IST")

DISRUPTED_OUTCOME_STATUSES = frozenset({
    "cancelled",
    "canceled",
    "partially_cancelled",
    "partial_cancelled",
    "short_terminated",
    "diverted",
    "incomplete",
})

UNKNOWN_OUTCOME_STATUSES = frozenset({
    "not_started",
    "not started",
    "unknown",
    "missing",
    "",
})


def _contains_outcome_field(obj: Any) -> Optional[str]:
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            if str(k) in OUTCOME_FIELDS_FORBIDDEN_IN_SNAPSHOT:
                return str(k)
            found = _contains_outcome_field(v)
            if found:
                return found
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            found = _contains_outcome_field(item)
            if found:
                return found
    return None


def _parse_dt_ist(val: Any) -> Optional[datetime]:
    """Parse an ISO timestamp string or datetime into timezone-aware IST (+05:30). Rejects naive."""
    if val is None:
        return None
    if isinstance(val, datetime):
        if val.tzinfo is None:
            raise ValueError("Naive datetime encountered; explicit timezone required.")
        return val.astimezone(IST)
    if isinstance(val, str) and val.strip():
        dt = datetime.fromisoformat(val.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            raise ValueError(f"Naive timestamp string rejected: {val!r}")
        return dt.astimezone(IST)
    return None


def _service_date_str(dt: Optional[datetime], fallback: Optional[str] = None) -> Optional[str]:
    if dt is not None:
        return dt.astimezone(IST).date().isoformat()
    if fallback and str(fallback).strip():
        return str(fallback).strip()[:10]
    return None


def index_actual_outcomes(
    actual_rows: Sequence[Mapping[str, Any]],
) -> Tuple[Dict[Tuple[str, str, str], List[Mapping[str, Any]]], Dict[Tuple[str, str, str], List[Mapping[str, Any]]]]:
    """Index post-run actual stop rows by `(train_number, station_code, service_date_ist)`.

    Uses IST **service date** (`DATE(scheduled_arrival)` / `DATE(scheduled_departure)`),
    NOT `start_date`, so overnight and cross-midnight runs match reliably.
    """
    arr_idx: Dict[Tuple[str, str, str], List[Mapping[str, Any]]] = defaultdict(list)
    dep_idx: Dict[Tuple[str, str, str], List[Mapping[str, Any]]] = defaultdict(list)
    for row in actual_rows:
        tno = str(row.get("train_number") or "").strip()  # preserve leading zeros
        stn = str(row.get("station_code") or "").strip().upper()
        if not tno or not stn:
            continue
        try:
            sa = _parse_dt_ist(row.get("scheduled_arrival"))
            sd = _parse_dt_ist(row.get("scheduled_departure"))
        except ValueError:
            continue
        sa_d = _service_date_str(sa, row.get("service_date_arrival"))
        sd_d = _service_date_str(sd, row.get("service_date_departure"))
        if sa_d:
            arr_idx[(tno, stn, sa_d)].append(row)
        if sd_d:
            dep_idx[(tno, stn, sd_d)].append(row)
    return arr_idx, dep_idx


def _extract_envelope(snapshot: Mapping[str, Any]) -> Mapping[str, Any]:
    """Accept either a DynamoDB SnapshotsTable item (containing `prospective`) or a raw envelope."""
    if isinstance(snapshot.get("prospective"), Mapping):
        return snapshot["prospective"]
    return snapshot


def _norm_status(raw: Any) -> str:
    return str(raw or "").strip().lower().replace(" ", "_")


def match_snapshot_to_outcomes(
    snapshot: Mapping[str, Any],
    arr_index: Mapping[Tuple[str, str, str], Sequence[Mapping[str, Any]]],
    dep_index: Mapping[Tuple[str, str, str], Sequence[Mapping[str, Any]]],
    *,
    require_integrity: bool = True,
    require_live_eligible: bool = True,
    min_lead_time_min: float = 0.0,
) -> List[Dict[str, Any]]:
    """Match every transfer in an immutable prediction snapshot against post-run actual outcomes.

    Never mutates `snapshot`. Returns one new matched record per transfer with explicit outcome:
      - `SUCCESSFUL` (both completed & reported, `actual_margin_min >= 0`)
      - `MISSED` (both completed & reported, `actual_margin_min < 0`)
      - `DISRUPTED` (cancelled / short_terminated / partially_cancelled / diverted / incomplete)
      - `UNKNOWN` (missing actuals, estimated/unreported, `not_started`, unmatched, or ambiguous)
      - `EXCLUDED` (integrity failure, outcome leakage in snapshot, post-event prediction, or simulated)
    """
    env = copy.deepcopy(dict(_extract_envelope(snapshot)))
    snap_id = str(env.get("snapshotId") or snapshot.get("snapshotId") or "")
    content_sha = str(env.get("contentSha256") or snapshot.get("contentSha256") or "")
    trip_id = str(env.get("tripId") or snapshot.get("tripId") or "")
    pred_epoch_raw = env.get("predictedAtEpoch")
    pred_epoch = float(pred_epoch_raw) if pred_epoch_raw is not None else None
    pred_utc = env.get("predictedAtUtc")
    model_version = env.get("modelVersion")
    is_sim = bool(env.get("isSimulated", True))
    is_elig = bool(env.get("isEligibleForValidation", False))
    transfers = env.get("transfers") if isinstance(env.get("transfers"), list) else []

    integrity_ok = verify_snapshot_integrity(env) if content_sha else False
    leaked_field = _contains_outcome_field(env)
    matched_at_utc = datetime.now(timezone.utc).isoformat()

    results: List[Dict[str, Any]] = []
    for tr in transfers:
        tr_idx = int(tr.get("transferIndex", 0))
        stn = str(tr.get("station") or "").strip().upper()
        obs = tr.get("observations") or {}
        obs_in = obs.get("inboundTrain") or {}
        obs_out = obs.get("outboundTrain") or {}
        w_in = obs.get("inboundWeather") or {}
        pred = tr.get("prediction") or {}

        in_tno = str(obs_in.get("trainNumber") or "").strip()
        out_tno = str(obs_out.get("trainNumber") or "").strip()
        in_date = str(obs_in.get("serviceDate") or "").strip()[:10] or None
        out_date = str(obs_out.get("serviceDate") or "").strip()[:10] or None
        mct_min = float(tr["mctMin"]) if tr.get("mctMin") is not None else 20.0
        sched_arr_iso = tr.get("scheduledArrivalIst")
        sched_dep_iso = tr.get("scheduledDepartureIst")
        # Derive exact IST service dates from scheduledArrivalIst / scheduledDepartureIst when available
        try:
            sa_dt = _parse_dt_ist(sched_arr_iso)
            sd_dt = _parse_dt_ist(sched_dep_iso)
        except ValueError:
            sa_dt = sd_dt = None
        in_svc_date = _service_date_str(sa_dt, in_date)
        out_svc_date = _service_date_str(sd_dt, out_date)

        rec: Dict[str, Any] = {
            "snapshotId": snap_id,
            "snapshotContentSha256": content_sha,
            "tripId": trip_id,
            "transferIndex": tr_idx,
            "modelVersion": model_version,
            "predictedAtUtc": pred_utc,
            "predictedAtEpoch": pred_epoch,
            "matchedAtUtc": matched_at_utc,
            "station": stn,
            "inboundTrain": in_tno,
            "outboundTrain": out_tno,
            "inboundServiceDate": in_svc_date,
            "outboundServiceDate": out_svc_date,
            "transferDate": in_svc_date,
            "inboundTrainRunId": tr.get("inboundTrainRunId") or (f"{in_tno}#{in_svc_date}" if in_tno and in_svc_date else None),
            "outboundTrainRunId": tr.get("outboundTrainRunId") or (f"{out_tno}#{out_svc_date}" if out_tno and out_svc_date else None),
            "leadTimeToDepartureMin": tr.get("leadTimeToDepartureMin"),
            "leadTimeToArrivalMin": tr.get("leadTimeToArrivalMin"),
            "gapMin": tr.get("gapMin"),
            "mctMin": mct_min,
            "plannedBufferMin": tr.get("plannedBufferMin"),
            "predictedState": pred.get("state"),
            "predictedRiskScore": pred.get("riskScore"),
            "predictedDelayInboundMin": pred.get("predictedDelayInboundMin"),
            "predictedDelayOutboundMin": pred.get("predictedDelayOutboundMin"),
            "confidence": pred.get("confidence"),
            "uncertaintyLevel": pred.get("uncertaintyLevel"),
            "fogCategory": w_in.get("fogCategory") if w_in.get("dataClass") in ("live", "manual_preset") else "unavailable",
            "weatherDataClass": w_in.get("dataClass", "unavailable"),
            "isSimulated": is_sim,
            "integrityVerified": integrity_ok,
            "actualArrivalIst": None,
            "actualDepartureIst": None,
            "actualMarginMin": None,
            "inboundActualStatus": None,
            "outboundActualStatus": None,
            "outcome": "UNKNOWN",
            "exclusionReason": None,
            "isPrimaryEvaluable": False,
        }

        if leaked_field is not None:
            rec["outcome"] = "EXCLUDED"
            rec["exclusionReason"] = f"snapshot_contains_outcome_leakage:{leaked_field}"
            results.append(rec)
            continue
        if require_integrity and not integrity_ok:
            rec["outcome"] = "EXCLUDED"
            rec["exclusionReason"] = "snapshot_integrity_mismatch"
            results.append(rec)
            continue
        if require_live_eligible and (is_sim or not is_elig):
            rec["outcome"] = "EXCLUDED"
            rec["exclusionReason"] = "simulated_snapshot_excluded" if is_sim else "snapshot_not_validation_eligible"
            results.append(rec)
            continue
        if not in_tno or not out_tno or not stn or not in_svc_date or not out_svc_date:
            rec["outcome"] = "UNKNOWN"
            rec["exclusionReason"] = "incomplete_snapshot_identity"
            results.append(rec)
            continue

        in_matches = list(arr_index.get((in_tno, stn, in_svc_date), ()))
        out_matches = list(dep_index.get((out_tno, stn, out_svc_date), ()))
        if len(in_matches) == 0:
            rec["outcome"] = "UNKNOWN"
            rec["exclusionReason"] = "unmatched_inbound"
            results.append(rec)
            continue
        if len(out_matches) == 0:
            rec["outcome"] = "UNKNOWN"
            rec["exclusionReason"] = "unmatched_outbound"
            results.append(rec)
            continue
        if len(in_matches) > 1 or len(out_matches) > 1:
            rec["outcome"] = "UNKNOWN"
            rec["exclusionReason"] = "ambiguous_match"
            results.append(rec)
            continue

        in_row = in_matches[0]
        out_row = out_matches[0]
        in_st = _norm_status(in_row.get("status"))
        out_st = _norm_status(out_row.get("status"))
        rec["inboundActualStatus"] = in_st or "missing"
        rec["outboundActualStatus"] = out_st or "missing"

        # Check actual timestamps for post-event leakage before accepting any outcome
        try:
            act_a = _parse_dt_ist(in_row.get("actual_arrival"))
            act_d = _parse_dt_ist(out_row.get("actual_departure"))
        except ValueError:
            rec["outcome"] = "UNKNOWN"
            rec["exclusionReason"] = "invalid_actual_timezone"
            results.append(rec)
            continue

        rec["actualArrivalIst"] = act_a.isoformat() if act_a else None
        rec["actualDepartureIst"] = act_d.isoformat() if act_d else None

        if pred_epoch is not None:
            min_lead_s = float(min_lead_time_min) * 60.0
            if (act_a is not None and pred_epoch >= act_a.timestamp() - min_lead_s) or (
                act_d is not None and pred_epoch >= act_d.timestamp() - min_lead_s
            ):
                rec["outcome"] = "EXCLUDED"
                rec["exclusionReason"] = "post_event_prediction_leakage"
                results.append(rec)
                continue

        # Screen anomalous post-run actuals (either pre-flagged by ingest.py or inline sched_dep < sched_arr)
        in_anom = bool(in_row.get("has_arrival_anomaly"))
        if not in_anom:
            try:
                in_sa = _parse_dt_ist(in_row.get("scheduled_arrival"))
                in_sd = _parse_dt_ist(in_row.get("scheduled_departure"))
                if in_sa is not None and in_sd is not None and in_sd < in_sa:
                    in_anom = True
            except ValueError:
                pass
        if in_anom:
            rec["outcome"] = "UNKNOWN"
            rec["exclusionReason"] = "anomalous_inbound_actual"
            results.append(rec)
            continue
        if bool(out_row.get("has_departure_anomaly")):
            rec["outcome"] = "UNKNOWN"
            rec["exclusionReason"] = "anomalous_outbound_actual"
            results.append(rec)
            continue

        if in_st in DISRUPTED_OUTCOME_STATUSES:
            rec["outcome"] = "DISRUPTED"
            rec["exclusionReason"] = f"inbound_{in_st}"
            results.append(rec)
            continue
        if out_st in DISRUPTED_OUTCOME_STATUSES:
            rec["outcome"] = "DISRUPTED"
            rec["exclusionReason"] = f"outbound_{out_st}"
            results.append(rec)
            continue
        if in_st in UNKNOWN_OUTCOME_STATUSES or in_st != "completed":
            rec["outcome"] = "UNKNOWN"
            rec["exclusionReason"] = f"inbound_{in_st or 'missing'}"
            results.append(rec)
            continue
        if out_st in UNKNOWN_OUTCOME_STATUSES or out_st != "completed":
            rec["outcome"] = "UNKNOWN"
            rec["exclusionReason"] = f"outbound_{out_st or 'missing'}"
            results.append(rec)
            continue

        if act_a is None:
            rec["outcome"] = "UNKNOWN"
            rec["exclusionReason"] = "missing_inbound_actual"
            results.append(rec)
            continue
        if act_d is None:
            rec["outcome"] = "UNKNOWN"
            rec["exclusionReason"] = "missing_outbound_actual"
            results.append(rec)
            continue
        if not bool(in_row.get("arrival_reported")):
            rec["outcome"] = "UNKNOWN"
            rec["exclusionReason"] = "estimated_inbound_actual"
            results.append(rec)
            continue
        if not bool(out_row.get("departure_reported")):
            rec["outcome"] = "UNKNOWN"
            rec["exclusionReason"] = "estimated_outbound_actual"
            results.append(rec)
            continue

        actual_gap_min = (act_d - act_a).total_seconds() / 60.0
        actual_margin_min = round(actual_gap_min - mct_min, 2)
        rec["actualMarginMin"] = actual_margin_min
        rec["outcome"] = "SUCCESSFUL" if actual_margin_min >= 0.0 else "MISSED"
        rec["isPrimaryEvaluable"] = pred.get("riskScore") is not None
        results.append(rec)

    return results


def assign_train_run_aware_splits(
    matched_records: Sequence[Mapping[str, Any]],
    *,
    embargo_days: int = 2,
    train_frac: float = 0.6,
    val_frac: float = 0.2,
) -> Dict[str, Any]:
    """Assign chronological, train-run-grouped splits (NEVER randomly split correlated snapshots).

    All snapshots sharing the same `inboundTrainRunId` land in the exact same split,
    ordered by each train-run's earliest `transferDate` with `embargo_days` gaps between
    train/val and val/test.
    """
    run_dates: Dict[str, date] = {}
    for rec in matched_records:
        rid = rec.get("inboundTrainRunId")
        td_s = rec.get("transferDate")
        if not rid or not td_s:
            continue
        try:
            td = date.fromisoformat(str(td_s)[:10])
        except ValueError:
            continue
        if rid not in run_dates or td < run_dates[rid]:
            run_dates[rid] = td

    if not run_dates:
        return {"counts": {}, "runAssignment": {}, "boundaries": {}}

    unique_dates = sorted(set(run_dates.values()))
    n_d = len(unique_dates)
    if n_d < 3 + 2 * embargo_days:
        # Too few calendar days for embargoed 3-way split; place all in 'insufficient_span'
        return {
            "counts": {"insufficient_span": len(matched_records)},
            "runAssignment": {rid: "insufficient_span" for rid in run_dates},
            "boundaries": {"distinctDates": n_d, "minRequiredDates": 3 + 2 * embargo_days},
        }

    # Clamp boundaries so train, val, and test each receive at least 1 day separated by embargo_days.
    max_val_end = n_d - 1 - embargo_days - 1
    max_tr_end = max_val_end - embargo_days - 1
    tr_end_idx = max(0, min(max_tr_end, int(round(n_d * train_frac)) - 1))
    val_start_idx = tr_end_idx + embargo_days + 1
    val_end_idx = max(val_start_idx, min(max_val_end, int(round(n_d * (train_frac + val_frac))) - 1))
    te_start_idx = val_end_idx + embargo_days + 1

    train_cut = unique_dates[tr_end_idx]
    val_lo = unique_dates[val_start_idx] if val_start_idx < n_d else None
    val_hi = unique_dates[min(val_end_idx, n_d - 1)] if val_start_idx < n_d else None
    test_lo = unique_dates[te_start_idx] if te_start_idx < n_d else None

    run_split: Dict[str, str] = {}
    for rid, d in run_dates.items():
        if d <= train_cut:
            run_split[rid] = "train"
        elif val_lo is not None and val_hi is not None and val_lo <= d <= val_hi:
            run_split[rid] = "val"
        elif test_lo is not None and d >= test_lo:
            run_split[rid] = "test"
        else:
            run_split[rid] = "embargo"

    counts: Counter = Counter()
    for rec in matched_records:
        rid = rec.get("inboundTrainRunId")
        counts[run_split.get(rid, "unassigned") if rid else "unassigned"] += 1

    return {
        "counts": dict(sorted(counts.items())),
        "runAssignment": run_split,
        "boundaries": {
            "trainEndInclusive": train_cut.isoformat(),
            "valStartInclusive": val_lo.isoformat() if val_lo else None,
            "valEndInclusive": val_hi.isoformat() if val_hi else None,
            "testStartInclusive": test_lo.isoformat() if test_lo else None,
            "embargoDays": embargo_days,
        },
    }


def _lead_time_bucket(val: Any) -> str:
    if val is None or isinstance(val, bool):
        return "unknown"
    f = float(val)
    if f < 30:
        return "<30m"
    if f < 60:
        return "30-60m"
    if f < 120:
        return "60-120m"
    if f < 240:
        return "120-240m"
    return ">=240m"


def _margin_bucket(val: Any) -> str:
    if val is None or isinstance(val, bool):
        return "unknown"
    f = float(val)
    if f < 0:
        return "below_mct (<0m)"
    if f <= 15:
        return "tight (0-15m)"
    if f <= 45:
        return "moderate (15-45m)"
    return "comfortable (>45m)"


def _binary_metrics(
    records: Sequence[Mapping[str, Any]],
    *,
    score_fn,
    threshold: float,
    n_bins: int = 10,
) -> Dict[str, Any]:
    n = len(records)
    if n == 0:
        return {"count": 0}
    tp = fp = tn = fn = 0
    brier_sum = 0.0
    pos_sum = 0
    bins: List[List[Tuple[float, int]]] = [[] for _ in range(n_bins)]
    run_brier: Dict[str, List[float]] = defaultdict(list)

    for r in records:
        y = 1 if r["outcome"] == "MISSED" else 0
        p = max(0.0, min(1.0, float(score_fn(r))))
        yhat = 1 if p >= threshold else 0
        pos_sum += y
        if y == 1 and yhat == 1:
            tp += 1
        elif y == 0 and yhat == 1:
            fp += 1
        elif y == 0 and yhat == 0:
            tn += 1
        else:
            fn += 1
        sq = (p - y) ** 2
        brier_sum += sq
        rid = str(r.get("inboundTrainRunId") or r.get("snapshotId") or "")
        run_brier[rid].append(sq)
        b_idx = min(n_bins - 1, int(p * n_bins))
        bins[b_idx].append((p, y))

    base_rate = pos_sum / n
    brier = brier_sum / n
    brier_ref = base_rate * (1.0 - base_rate)
    bss = (1.0 - brier / brier_ref) if brier_ref > 0 else None

    ece = 0.0
    cal_bins = []
    for i, grp in enumerate(bins):
        if not grp:
            continue
        cnt = len(grp)
        avg_p = sum(x[0] for x in grp) / cnt
        avg_y = sum(x[1] for x in grp) / cnt
        ece += (cnt / n) * abs(avg_p - avg_y)
        cal_bins.append({
            "bin": f"{i / n_bins:.1f}-{(i + 1) / n_bins:.1f}",
            "count": cnt,
            "meanPredicted": round(avg_p, 4),
            "observedRate": round(avg_y, 4),
        })

    # Cluster-robust SE for Brier score by inboundTrainRunId
    g = len(run_brier)
    brier_ci = None
    if g >= 2:
        ss = sum((sum(vals) - brier * len(vals)) ** 2 for vals in run_brier.values())
        se = math.sqrt((g / (g - 1)) * ss) / n
        brier_ci = {
            "clusters": g,
            "seCluster": round(se, 5),
            "ci95Low": round(max(0.0, brier - 1.96 * se), 5),
            "ci95High": round(min(1.0, brier + 1.96 * se), 5),
        }

    return {
        "count": n,
        "positives": pos_sum,
        "negatives": n - pos_sum,
        "baseRate": round(base_rate, 4),
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "precision": round(tp / (tp + fp), 4) if (tp + fp) > 0 else None,
        "recall": round(tp / (tp + fn), 4) if (tp + fn) > 0 else None,
        "falsePositiveRate": round(fp / (fp + tn), 4) if (fp + tn) > 0 else None,
        "falseNegativeRate": round(fn / (fn + tp), 4) if (fn + tp) > 0 else None,
        "brierScore": round(brier, 5),
        "brierSkillScoreVsClimatology": round(bss, 5) if bss is not None else None,
        "brierClusterCI": brier_ci,
        "expectedCalibrationError": round(ece, 5),
        "calibrationBins": cal_bins,
    }


def evaluate_prospective_predictions(
    matched_records: Sequence[Mapping[str, Any]],
    *,
    risk_threshold: float = 0.5,
    min_runs_required: int = 100,
    min_positives_required: int = 20,
    n_calibration_bins: int = 10,
) -> Dict[str, Any]:
    """Evaluate matched, independent prospective predictions with a strict sample-size gate."""
    outcome_counts = Counter(str(r.get("outcome") or "UNKNOWN") for r in matched_records)
    exclusion_counts = Counter(
        str(r.get("exclusionReason"))
        for r in matched_records
        if r.get("outcome") not in ("SUCCESSFUL", "MISSED") and r.get("exclusionReason")
    )
    def _is_finite_score(val: Any) -> bool:
        if val is None or isinstance(val, bool):
            return False
        try:
            return math.isfinite(float(val))
        except (TypeError, ValueError):
            return False

    evaluable = [
        r
        for r in matched_records
        if r.get("isPrimaryEvaluable")
        and r.get("outcome") in ("SUCCESSFUL", "MISSED")
        and _is_finite_score(r.get("predictedRiskScore"))
        and not r.get("isSimulated")
    ]
    distinct_runs = len({r.get("inboundTrainRunId") for r in evaluable if r.get("inboundTrainRunId")})
    positives = sum(1 for r in evaluable if r["outcome"] == "MISSED")
    ready = (distinct_runs >= min_runs_required) and (positives >= min_positives_required)

    if not ready:
        status = "INSUFFICIENT_DATA"
        warning = (
            f"Do NOT publish accuracy or calibration claims yet: have {distinct_runs} distinct "
            f"inbound train-runs ({positives} missed connections), require at least "
            f"{min_runs_required} runs and {min_positives_required} missed connections."
        )
    else:
        status = "READY_FOR_REPORTING"
        warning = None

    fogmode_overall = _binary_metrics(
        evaluable,
        score_fn=lambda r: r["predictedRiskScore"],
        threshold=risk_threshold,
        n_bins=n_calibration_bins,
    )
    # Schedule-only baseline: predicts 1.0 iff plannedBufferMin < 0 else 0.0
    baseline_overall = _binary_metrics(
        [r for r in evaluable if r.get("plannedBufferMin") is not None],
        score_fn=lambda r: 1.0 if float(r["plannedBufferMin"]) < 0 else 0.0,
        threshold=0.5,
        n_bins=2,
    )

    def _stratify(bucket_fn) -> Dict[str, Any]:
        groups: Dict[str, List[Mapping[str, Any]]] = defaultdict(list)
        for r in evaluable:
            groups[bucket_fn(r)].append(r)
        return {
            k: _binary_metrics(v, score_fn=lambda r: r["predictedRiskScore"], threshold=risk_threshold, n_bins=5)
            for k, v in sorted(groups.items())
        }

    return {
        "status": status,
        "readyForAccuracyClaims": ready,
        "publishable": ready,
        "warning": warning,
        "thresholds": {
            "riskThreshold": risk_threshold,
            "minRunsRequired": min_runs_required,
            "minPositivesRequired": min_positives_required,
        },
        "counts": {
            "totalMatchedRecords": len(matched_records),
            "outcomeCounts": dict(sorted(outcome_counts.items())),
            "exclusionCounts": dict(sorted(exclusion_counts.items())),
            "evaluableCount": len(evaluable),
            "distinctInboundRuns": distinct_runs,
            "missedCount": positives,
        },
        "fogmodeOverall": fogmode_overall,
        "scheduleOnlyBaseline": baseline_overall,
        "byLeadTime": _stratify(lambda r: _lead_time_bucket(r.get("leadTimeToDepartureMin"))),
        "byPlannedMargin": _stratify(lambda r: _margin_bucket(r.get("plannedBufferMin"))),
        "byWeather": _stratify(lambda r: str(r.get("fogCategory") or "unavailable")),
        "trainRunAwareSplits": assign_train_run_aware_splits(evaluable),
    }
