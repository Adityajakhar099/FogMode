"""Evaluator Lambda — periodic two-train connection risk evaluation & claim-before-send alerting."""
from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from math import isfinite
from typing import Any, Dict, List, Optional, Tuple

import boto3
from botocore.exceptions import ClientError

from common.fogmode_risk import (
    DataStatus,
    MODEL_VERSION,
    Report,
    STALE_THRESHOLD_MIN,
    TrainStatus,
    Trip,
    _rep_tie_key,
    _validate_rho,
    assess_connection,
    cautious_eta_delay,
    is_leg2_short_terminated_disrupting,
    is_short_terminated_before_transfer,
    normalize_platform,
    normalize_train_status,
    should_alert,
)
from common.historical_priors import build_trip_historical_context
from common.messages import render_alert, sanitize_sns_subject
from common.observability import (
    categorize_error,
    emit_dynamodb_error,
    emit_metrics,
    extract_request_id,
    log_event,
)
from common.prospective import (
    build_prediction_snapshot,
    build_transfer_prediction,
    should_capture_snapshot,
)
from common.providers import get_provider
from common.recommend import clamp_eta_to_now_ist, recommend_services
from common.sns_filters import ensure_email_subscription, remove_trip_from_email_subscription
from common.weather import get_corridor_fog, get_route_weather

ddb = boto3.resource("dynamodb")
TRIPS = ddb.Table(os.environ["TRIPS_TABLE"])
SNAPS = ddb.Table(os.environ["SNAPSHOTS_TABLE"])
TIMETABLE = ddb.Table(os.environ["TIMETABLE_TABLE"])
sns = boto3.client("sns")
scheduler = boto3.client("scheduler")
TOPIC = os.environ["ALERT_TOPIC_ARN"]


def _dec(obj: Any) -> Any:
    if isinstance(obj, bool) or obj is None:
        return obj
    if isinstance(obj, float):
        if not isfinite(obj):
            raise ValueError(f"Cannot serialize non-finite float for DynamoDB: {obj!r}")
        return Decimal(str(obj))
    if isinstance(obj, Decimal):
        if obj.is_nan() or obj.is_infinite():
            raise ValueError(f"Cannot serialize non-finite Decimal for DynamoDB: {obj!r}")
        return obj
    if isinstance(obj, dict):
        return {k: _dec(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_dec(v) for v in obj]
    return obj


def _fl(val: Any, default: float | None = None) -> float | None:
    if val is None:
        return default
    return float(val)


MAX_STORED_REPORTS = 10


def _report_identity_key(raw: Dict[str, Any]) -> Tuple[Any, ...]:
    """Canonical identity key for exact-duplicate suppression at a single `t_min`.

    Normalizes status strings (including `None`/lowercase aliases) and `terminated_at`
    case, and preserves `terminated_before_transfer` and `run_left_min` so meaningful
    conflicts (e.g. non-disrupting vs. disrupting `SHORT_TERMINATED`) are never dropped.
    """
    delay = float(raw["delay_min"]) if raw.get("delay_min") is not None else None
    run_left = float(raw["run_left_min"]) if raw.get("run_left_min") is not None else None
    status = normalize_train_status(raw.get("status"), has_delay=delay is not None)
    term_at_raw = raw.get("terminated_at")
    term_at = (str(term_at_raw).strip().upper() or None) if term_at_raw is not None else None
    term_before = raw.get("terminated_before_transfer")
    if term_before is not None:
        term_before = bool(term_before)
    return (status, delay, term_at, term_before, run_left)


def _compress_timestamp_group(
    grp: List[Dict[str, Any]],
    leg: str,
    transfer_stn: str | None,
    dest_stn: str | None,
) -> List[Dict[str, Any]]:
    """Bound a single timestamp's conflicting entries without losing conservative signals.

    Retains (at most one per slot, deduplicated, typically 2-3 and at most 7 entries):
      - highest-priority `CANCELLED`
      - highest-priority disrupting `SHORT_TERMINATED`
      - highest-priority `UNKNOWN`
      - highest-priority non-disrupting `SHORT_TERMINATED`
      - maximum and minimum numeric-delay `RUNNING`/non-disrupting `SHORT_TERMINATED`
        (preserving both the conservative extreme for each leg and exact delay spread)
      - one `RUNNING`/non-disrupting `SHORT_TERMINATED` with `delay_min is None`
    """
    if len(grp) <= 2:
        return grp

    parsed = [(_to_reports([r])[0], r) for r in grp]

    def _is_disrupting(rep_obj: Report) -> bool:
        if leg == "leg2":
            return is_leg2_short_terminated_disrupting(rep_obj, dest_stn=dest_stn)
        return is_short_terminated_before_transfer(rep_obj, transfer_stn=transfer_stn)

    keep_ids: set[int] = set()

    def _pick_best(cands: List[Tuple[Report, Dict[str, Any]]], *, key_fn=None) -> None:
        if not cands:
            return
        fn = key_fn or (lambda pair: _rep_tie_key(pair[0], leg))
        _, raw_chosen = max(cands, key=fn)
        keep_ids.add(id(raw_chosen))

    cancelled = [p for p in parsed if p[0].status == TrainStatus.CANCELLED.value]
    short_dis = [p for p in parsed if p[0].status == TrainStatus.SHORT_TERMINATED.value and _is_disrupting(p[0])]
    unknown = [p for p in parsed if p[0].status == TrainStatus.UNKNOWN.value]
    short_non = [p for p in parsed if p[0].status == TrainStatus.SHORT_TERMINATED.value and not _is_disrupting(p[0])]
    active_num = [
        p for p in parsed
        if p[0].delay_min is not None and p not in cancelled and p not in short_dis and p not in unknown
    ]
    active_null = [
        p for p in parsed
        if p[0].delay_min is None and p not in cancelled and p not in short_dis and p not in unknown
    ]

    _pick_best(cancelled)
    _pick_best(short_dis)
    _pick_best(unknown)
    _pick_best(short_non)
    _pick_best(active_num, key_fn=lambda pair: _rep_tie_key(pair[0], "leg1"))
    _pick_best(active_num, key_fn=lambda pair: _rep_tie_key(pair[0], "leg2"))
    _pick_best(active_null)

    return [r for r in grp if id(r) in keep_ids]


def _retain_reports(
    items: List[Dict[str, Any]],
    leg: str,
    transfer_stn: str | None,
    dest_stn: str | None,
    max_items: int = MAX_STORED_REPORTS,
) -> List[Dict[str, Any]]:
    """Enforce `max_items` cap while protecting conservative entries from FIFO eviction.

    Policy:
      1. If `len(items) <= max_items`, retain all entries unchanged.
      2. Compress each multi-entry timestamp group to its conservative + spread
         representatives via `_compress_timestamp_group` (at most 7 entries per group).
      3. If still above `max_items`, drop the oldest timestamp groups first while
         always keeping the entire compressed group for the latest timestamp.
    """
    if len(items) <= max_items:
        return items

    groups: List[Tuple[float, List[Dict[str, Any]]]] = []
    for r in items:
        t_val = float(r["t_min"])
        if groups and groups[-1][0] == t_val:
            groups[-1][1].append(r)
        else:
            groups.append((t_val, [r]))

    compressed = [
        (t_val, _compress_timestamp_group(grp, leg, transfer_stn, dest_stn))
        for t_val, grp in groups
    ]
    total = sum(len(grp) for _, grp in compressed)
    while len(compressed) > 1 and total > max_items:
        _, dropped = compressed.pop(0)
        total -= len(dropped)

    return [r for _, grp in compressed for r in grp]


def _append_report(
    existing: List[Dict[str, Any]],
    rep: Dict[str, Any] | None,
    *,
    leg: str = "leg1",
    transfer_stn: str | None = None,
    dest_stn: str | None = None,
) -> Tuple[List[Dict[str, Any]], bool]:
    """Insert a report keeping chronological order; return `(items, out_of_order)`.

    - Exact duplicates (normalized status, numeric delay, `terminated_at`,
      `terminated_before_transfer`, `run_left_min`) at the same `t_min` are ignored.
    - Conflicting reports sharing the same `t_min` are *retained* so downstream
      contradiction detection persists across consecutive evaluator invocations.
    - Retention is bounded to `MAX_STORED_REPORTS` via `_retain_reports` without
      evicting `CANCELLED`, disrupting `SHORT_TERMINATED`, or conservative delay extremes.
    - `out_of_order` is True only when `rep` has `t_min` strictly earlier than the
      latest stored report AND `rep` is actually retained (an immediately evicted
      report older than the retained window does not alter history or flag out-of-order).
    """
    items = list(existing or [])
    if rep is None:
        return items, False
    rep_t = float(rep["t_min"])
    if not isfinite(rep_t):
        return items, False
    max_t = max((float(x["t_min"]) for x in items), default=None)
    rep_key = _report_identity_key(rep)

    insert_idx = len(items)
    for idx, cur in enumerate(items):
        cur_t = float(cur["t_min"])
        if cur_t == rep_t:
            if _report_identity_key(cur) == rep_key:
                return _retain_reports(items, leg, transfer_stn, dest_stn), False
            insert_idx = idx + 1
        elif cur_t > rep_t:
            insert_idx = idx
            break

    items.insert(insert_idx, rep)
    retained = _retain_reports(items, leg, transfer_stn, dest_stn)
    retained_new = any(x is rep for x in retained)
    out_of_order = bool(max_t is not None and rep_t < max_t and retained_new)
    return retained, out_of_order


def _resolve_leg2_date(t: Dict[str, Any]) -> str:
    """Return leg 2's departure date, deriving leg1.date + 1 day for legacy cross-midnight trips."""
    leg2_date = t.get("leg2", {}).get("date")
    if leg2_date:
        return str(leg2_date)
    leg1_date = str(t["leg1"]["date"])
    arr_min = t.get("arrMinOfDay")
    dep_min = t.get("depMinOfDay")
    if arr_min is not None and dep_min is not None and float(dep_min) <= float(arr_min):
        try:
            return (date.fromisoformat(leg1_date) + timedelta(days=1)).isoformat()
        except ValueError:
            return leg1_date
    return leg1_date


def _to_reports(raw: List[Dict[str, Any]]) -> List[Report]:
    out: List[Report] = []
    for r in raw:
        delay = float(r["delay_min"]) if r.get("delay_min") is not None else None
        run_left = float(r["run_left_min"]) if r.get("run_left_min") is not None else None
        out.append(
            Report(
                t_min=float(r["t_min"]),
                delay_min=delay,
                run_left_min=run_left,
                source=str(r.get("source", "simulator")),
                kind=str(r.get("kind", "simulated")),
                status=normalize_train_status(r.get("status"), has_delay=delay is not None),
                terminated_at=r.get("terminated_at"),
                terminated_before_transfer=r.get("terminated_before_transfer"),
            )
        )
    return out


def _stop_schedule(trip_id: str, request_id: Optional[str] = None) -> None:
    try:
        scheduler.delete_schedule(Name=f"fog-{trip_id}", GroupName="default")
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code != "ResourceNotFoundException":
            emit_metrics({"SchedulerOperationFailure": 1}, dimensions={"Service": "fogmode-evaluator"})
            log_event(
                severity="WARN",
                service="fogmode-evaluator",
                operation="scheduler_delete",
                request_id=request_id,
                outcome="failure",
                error_category=categorize_error(exc),
                fields={"tripId": trip_id, "errorCode": code},
            )


def _round_opt(val: float | None, digits: int) -> float | None:
    return round(val, digits) if val is not None else None


MAX_PLATFORM_CHANGE_HISTORY = 10
PLATFORM_FLIP_COOLDOWN_MIN = 15.0
MULTI_LEG_FETCH_DEADLINE_S = 10.0
_OVERALL_STATE_RANK = {"SAFE": 0, "UNKNOWN": 1, "WATCH": 2, "AT_RISK": 3, "CRITICAL": 4, "DISRUPTED": 5}


def _fetch_extra_reports_parallel(
    prov: Any,
    tasks: List[Tuple[str, str, str, str, str]],
    now_min: float,
    trip: Dict[str, Any],
    deadline_s: float = MULTI_LEG_FETCH_DEADLINE_S,
) -> Dict[str, Optional[Dict[str, Any]]]:
    """Fetch independent multi-leg reports in bounded parallel with an overall deadline.

    `tasks` is a list of `(task_key, train_no, date_str, station, leg_role)`.
    Individual failures or timeouts degrade gracefully to `None`.
    """
    if not tasks:
        return {}
    results: Dict[str, Optional[Dict[str, Any]]] = {tk[0]: None for tk in tasks}
    deadline = time.monotonic() + max(0.5, float(deadline_s))

    def _run_one(item: Tuple[str, str, str, str, str]) -> Tuple[str, Optional[Dict[str, Any]]]:
        tk, tno, d_str, stn, role = item
        try:
            rep = prov.fetch(tno, d_str, stn, now_min, trip, leg=role)
            return tk, rep if isinstance(rep, dict) else None
        except Exception:
            return tk, None

    pool = ThreadPoolExecutor(max_workers=min(4, len(tasks)))
    try:
        future_map = {pool.submit(_run_one, item): item[0] for item in tasks}
        remaining = max(0.05, deadline - time.monotonic())
        try:
            for fut in as_completed(future_map, timeout=remaining):
                tk = future_map[fut]
                try:
                    _, rep = fut.result(timeout=0)
                    results[tk] = rep
                except Exception:
                    results[tk] = None
                if time.monotonic() >= deadline:
                    break
        except TimeoutError:
            pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    prov_name = str(trip.get("provider", "sim")).strip().lower() if isinstance(trip, dict) else "sim"
    if prov_name != "sim":
        missing_extra = sum(1 for v in results.values() if v is None)
        if missing_extra:
            emit_metrics({"ProviderDataUnavailable": missing_extra}, dimensions={"Provider": prov_name})
    return results


def _prior_blend_from_assessment(a: Any) -> Optional[Dict[str, Any]]:
    w1 = float(getattr(a, "leg1_prior_weight", 0.0) or 0.0)
    w2 = float(getattr(a, "leg2_prior_weight", 0.0) or 0.0)
    if w1 <= 0.0 and w2 <= 0.0:
        return None
    out: Dict[str, Any] = {"leg1Weight": round(w1, 4), "leg2Weight": round(w2, 4)}
    if w1 > 0.0:
        out["leg1LiveMu"] = getattr(a, "leg1_live_mu", None)
        out["leg1PriorMu"] = getattr(a, "leg1_prior_mu", None)
    if w2 > 0.0:
        out["leg2LiveMu"] = getattr(a, "leg2_live_mu", None)
        out["leg2PriorMu"] = getattr(a, "leg2_prior_mu", None)
    return out


def _transfer_summary_from_assessment(tr_meta: Dict[str, Any], a: Any) -> Dict[str, Any]:
    s_range = (
        [round(a.risk_score_range[0], 4), round(a.risk_score_range[1], 4)]
        if a.risk_score_range is not None
        else None
    )
    blend = _prior_blend_from_assessment(a)
    return {
        **tr_meta,
        "state": a.state,
        "riskScore": _round_opt(a.risk_score, 4),
        "riskScoreRange": s_range,
        "uncertaintyLevel": a.uncertainty_level,
        "confidence": a.confidence,
        "shortfallMin": _round_opt(a.shortfall_min, 4),
        "mu": round(a.leg1.mu, 1) if a.leg1.mu is not None else None,
        "sigma": round(a.leg1.sigma, 1) if a.leg1.sigma is not None else None,
        "muConn": _round_opt(a.leg2.mu, 1),
        "sigmaConn": _round_opt(a.leg2.sigma, 1),
        "disrupted": a.disrupted,
        "disruptionReason": a.disruption_reason,
        "leg1Status": a.leg1.operational_status,
        "leg2Status": a.leg2.operational_status,
        "leg1DataStatus": a.leg1.data_status,
        "leg2DataStatus": a.leg2.data_status,
        "staleMin": round(a.stale_min, 1) if a.stale_min is not None else None,
        "isCalibratedProbability": a.is_calibrated_probability,
        "priorBlend": blend,
    }


R8_HORIZON_MIN = 240.0


def _alert_why_priority(why: str) -> int:
    """Return descending priority rank for selecting the headline alert across multi-leg transfers."""
    if why.startswith("disrupted:"):
        return 70
    if why.startswith("escalated to "):
        return 60
    if why.startswith("disruption cleared"):
        return 50
    if why == "risk increased materially":
        return 40
    if why == "train operational status unknown - verify live":
        return 30
    if why == "feed silent - running blind":
        return 20
    if why.startswith("platform changed:"):
        return 10
    return 0


def _detect_platform_changes(
    readings: List[Tuple[str, str, str, Optional[Dict[str, Any]], int, str]],
    prev_platforms: Dict[str, Any],
    prev_alerted: Dict[str, Any],
    now_min: float,
    now_epoch: float,
    eta_by_transfer: Optional[Dict[int, float]] = None,
) -> Tuple[Dict[str, str], Dict[str, Any], List[Dict[str, Any]]]:
    """Compare incoming live/simulated platform readings against prior known baseline.

    - Baseline is established ONLY from a previous valid live/simulated reading (never
      from a scheduled timetable platform).
    - Missing values and formatting-only changes never trigger alerts.
    - When a change is suppressed by flip-flop cooldown (`PLATFORM_FLIP_COOLDOWN_MIN`) or
      deferred outside the `R8_HORIZON_MIN` window, `lastKnownPlatforms` is NOT advanced
      so the suppressed change remains eligible for notification once allowed.
    """
    updated_platforms: Dict[str, str] = {}
    for k, v in (prev_platforms or {}).items():
        nv = normalize_platform(v)
        if nv is not None:
            updated_platforms[str(k)] = nv
    updated_alerted: Dict[str, Any] = dict(prev_alerted or {})
    changes: List[Dict[str, Any]] = []

    for leg_key, train_no, station, rep, tr_idx, role in readings:
        if not isinstance(rep, dict):
            continue
        new_pf = normalize_platform(rep.get("platform"))
        if new_pf is None:
            continue
        prev_pf = updated_platforms.get(leg_key)
        if prev_pf is None:
            # First valid live/simulated reading establishes baseline only (no alert).
            updated_platforms[leg_key] = new_pf
            continue
        if prev_pf == new_pf:
            continue

        # Check rapid flip-flop cooldown (A -> B -> A) and same-target dedup within cooldown.
        last_al = updated_alerted.get(leg_key)
        if isinstance(last_al, dict):
            try:
                at_min = float(last_al.get("atMin", -1e9))
            except (TypeError, ValueError):
                at_min = -1e9
            since_al = now_min - at_min
            if str(last_al.get("from") or "") == new_pf and str(last_al.get("to") or "") == prev_pf and since_al < PLATFORM_FLIP_COOLDOWN_MIN:
                # Do NOT advance updated_platforms; if train stays on new_pf after cooldown, it will alert.
                continue
            if str(last_al.get("to") or "") == new_pf and since_al < PLATFORM_FLIP_COOLDOWN_MIN:
                continue

        # Check per-transfer R8 horizon; defer without advancing baseline if outside 4 h window.
        if eta_by_transfer is not None and tr_idx in eta_by_transfer:
            tr_eta = eta_by_transfer[tr_idx]
            if tr_eta is not None and tr_eta > R8_HORIZON_MIN:
                continue

        raw_kind = str(rep.get("kind") or "estimated").lower()
        kind = raw_kind if raw_kind in ("observed", "estimated", "simulated") else "estimated"
        updated_platforms[leg_key] = new_pf
        changes.append(
            {
                "leg": leg_key,
                "train": str(train_no),
                "station": str(station),
                "transferIndex": int(tr_idx),
                "role": role,
                "from": prev_pf,
                "to": new_pf,
                "detectedAtMin": round(float(now_min), 1),
                "detectedAtEpoch": int(now_epoch),
                "kind": kind,
                "source": str(rep.get("source") or "unknown"),
            }
        )
        updated_alerted[leg_key] = {"from": prev_pf, "to": new_pf, "atMin": round(float(now_min), 2)}

    return updated_platforms, updated_alerted, changes


def handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    start_mono = time.monotonic()
    req_id = extract_request_id(event, context)
    try:
        return _handle_evaluation(event, context, req_id=req_id, start_mono=start_mono)
    except Exception as exc:
        dur_ms = (time.monotonic() - start_mono) * 1000.0
        emit_metrics({"EvaluationFailure": 1}, dimensions={"Service": "fogmode-evaluator"})
        log_event(
            severity="ERROR",
            service="fogmode-evaluator",
            operation="evaluate_trip",
            request_id=req_id,
            outcome="failure",
            error_category=categorize_error(exc),
            duration_ms=dur_ms,
            fields={"tripId": event.get("tripId") if isinstance(event, dict) else None, "errorType": type(exc).__name__},
        )
        raise


def _handle_evaluation(event: Dict[str, Any], context: Any, *, req_id: Optional[str], start_mono: float) -> Dict[str, Any]:
    trip_id = event["tripId"]
    trigger = str(event.get("trigger") or "scheduled").strip().lower()
    try:
        t = TRIPS.get_item(Key={"tripId": trip_id}).get("Item")
    except ClientError as exc:
        emit_dynamodb_error("TripsTable", "trip_get", exc, service="fogmode-evaluator", request_id=req_id)
        raise
    if not t or t.get("status") != "ACTIVE":
        _stop_schedule(trip_id, request_id=req_id)
        return {"tripId": trip_id, "stopped": True}

    prov = get_provider(t)
    now_epoch = time.time()
    now_min, extra = prov.clock(t, now_epoch)

    try:
        now_min_valid = now_min is not None and not isinstance(now_min, bool) and isfinite(float(now_min))
    except (TypeError, ValueError):
        now_min_valid = False
    if not now_min_valid:
        prev_state = str(t.get("state", "UNKNOWN"))
        safe_state = "UNKNOWN" if prev_state in ("SAFE", "UNKNOWN") else prev_state
        new_ver = int(t.get("version", 0)) + 1
        invalid_upd: Dict[str, Any] = {
            "state": safe_state,
            "lastP": None,
            "riskScore": None,
            "uncertaintyLevel": "INSUFFICIENT_DATA",
            "confidence": "UNAVAILABLE",
            "uncertaintyReasons": ["invalid_clock_time"],
            "dataSufficient": False,
            "updatedAt": int(now_epoch),
            "version": new_ver,
        }
        try:
            TRIPS.update_item(
                Key={"tripId": trip_id},
                UpdateExpression="SET " + ", ".join(f"#{k} = :{k}" for k in invalid_upd),
                ConditionExpression="#version = :expected",
                ExpressionAttributeNames={f"#{k}": k for k in invalid_upd},
                ExpressionAttributeValues=_dec(
                    {**{f":{k}": v for k, v in invalid_upd.items()}, ":expected": int(t.get("version", 0))}
                ),
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return {"tripId": trip_id, "conflict": True}
            emit_dynamodb_error("TripsTable", "trip_update_invalid_clock", exc, service="fogmode-evaluator", request_id=req_id)
            raise
        return {
            "tripId": trip_id,
            "invalidClock": True,
            "state": safe_state,
            "p": None,
            "riskScore": None,
            "uncertaintyLevel": "INSUFFICIENT_DATA",
            "confidence": "UNAVAILABLE",
            "alert": False,
            "alertDelivered": False,
            "why": "invalid clock time",
        }
    now_min = float(now_min)

    leg1_date = str(t["leg1"]["date"])
    leg2_date = _resolve_leg2_date(t)
    rep1 = prov.fetch(t["leg1"]["train"], leg1_date, t["transferStn"], now_min, t, leg="leg1")
    rep2 = prov.fetch(t["leg2"]["train"], leg2_date, t["transferStn"], now_min, t, leg="leg2")
    prov_name = str(t.get("provider", "sim")).strip().lower()
    if prov_name != "sim":
        missing_cnt = (1 if rep1 is None else 0) + (1 if rep2 is None else 0)
        if missing_cnt:
            emit_metrics({"ProviderDataUnavailable": missing_cnt}, dimensions={"Provider": prov_name})

    transfer_stn_str = str(t["transferStn"])
    dest_stn_str = str(t["destStn"]) if t.get("destStn") else None
    raw1, ooo1 = _append_report(
        t.get("leg1Reports", []),
        rep1,
        leg="leg1",
        transfer_stn=transfer_stn_str,
        dest_stn=dest_stn_str,
    )
    raw2, ooo2 = _append_report(
        t.get("leg2Reports", []),
        rep2,
        leg="leg2",
        transfer_stn=transfer_stn_str,
        dest_stn=dest_stn_str,
    )
    reports1 = _to_reports(raw1)
    reports2 = _to_reports(raw2)

    historical_ctx = build_trip_historical_context(
        t["leg1"].get("train"),
        t["leg2"].get("train"),
        transfer_stn_str,
        t["leg1"].get("schedArr"),
        t["leg2"].get("schedDep"),
        legs=t.get("legs") if isinstance(t.get("legs"), list) else None,
        transfers=t.get("transfers") if isinstance(t.get("transfers"), list) else None,
    )
    evaluated_at_iso = datetime.fromtimestamp(now_epoch, tz=timezone.utc).isoformat()

    def _persist_no_data() -> Dict[str, Any]:
        """Persist clock progress and any leg-2 reports without claiming SAFE."""
        prev_state = str(t.get("state", "UNKNOWN"))
        safe_state = "UNKNOWN" if prev_state in ("SAFE", "UNKNOWN") else prev_state
        new_ver = int(t.get("version", 0)) + 1
        nodata_upd: Dict[str, Any] = {
            "state": safe_state,
            "lastP": None,
            "riskScore": None,
            "uncertaintyLevel": "INSUFFICIENT_DATA",
            "confidence": "UNAVAILABLE",
            "dataSufficient": False,
            "leg1Reports": raw1,
            "leg2Reports": raw2,
            "historicalContext": historical_ctx,
            "evaluatedAt": evaluated_at_iso,
            "updatedAt": int(now_epoch),
            "version": new_ver,
            **extra,
        }
        try:
            TRIPS.update_item(
                Key={"tripId": trip_id},
                UpdateExpression="SET " + ", ".join(f"#{k} = :{k}" for k in nodata_upd),
                ConditionExpression="#version = :expected",
                ExpressionAttributeNames={f"#{k}": k for k in nodata_upd},
                ExpressionAttributeValues=_dec(
                    {**{f":{k}": v for k, v in nodata_upd.items()}, ":expected": int(t.get("version", 0))}
                ),
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return {"tripId": trip_id, "conflict": True}
            emit_dynamodb_error("TripsTable", "trip_update_nodata", exc, service="fogmode-evaluator", request_id=req_id)
            raise
        nodata_snap_written = False
        if trigger == "creation":
            # Record an explicit unavailable-data creation snapshot (all transfers) so validation never misses creation baseline.
            origin_ep = _fl(t.get("originEpoch"), now_epoch)
            nd_legs = t.get("legs") if isinstance(t.get("legs"), list) else []
            nd_transfers = t.get("transfers") if isinstance(t.get("transfers"), list) else []
            nd_preds: List[Dict[str, Any]] = []
            if len(nd_legs) >= 3 and len(nd_transfers) >= len(nd_legs) - 1:
                for nd_i, nd_tm in enumerate(nd_transfers):
                    lf = nd_legs[nd_i]
                    lt = nd_legs[nd_i + 1]
                    nd_preds.append(
                        build_transfer_prediction(
                            transfer_index=nd_i,
                            from_leg={"train": lf.get("train"), "date": str(lf.get("date") or leg1_date)},
                            to_leg={"train": lt.get("train"), "date": str(lt.get("date") or leg2_date)},
                            station=str(nd_tm.get("station", transfer_stn_str)),
                            dest_stn=nd_tm.get("destStn", dest_stn_str if nd_i == 0 else None),
                            gap_min=_fl(nd_tm.get("gapMin", t.get("gapMin"))),
                            mct_min=_fl(nd_tm.get("mctMin", t.get("mctMin"))),
                            arr_min_of_day=_fl(nd_tm.get("arrMinOfDay", t.get("arrMinOfDay") if nd_i == 0 else None)),
                            dep_min_of_day=_fl(nd_tm.get("depMinOfDay", t.get("depMinOfDay") if nd_i == 0 else None)),
                            assessment=None,
                            state=safe_state,
                            risk_score=None,
                            risk_score_range=None,
                            uncertainty_level="INSUFFICIENT_DATA",
                            confidence="UNAVAILABLE",
                            now_epoch=now_epoch,
                            now_min=now_min,
                            origin_epoch=origin_ep,
                            weather_in=None,
                            weather_out=None,
                            rep_in=rep1 if nd_i == 0 else None,
                            rep_out=rep2 if nd_i == 0 else None,
                            use_live_weather=bool(t.get("useLiveWeather", False)),
                            fallback_fog=str(t.get("fog", "dense")),
                        )
                    )
            else:
                nd_preds.append(
                    build_transfer_prediction(
                        transfer_index=0,
                        from_leg={"train": t["leg1"]["train"], "date": leg1_date},
                        to_leg={"train": t["leg2"]["train"], "date": leg2_date},
                        station=transfer_stn_str,
                        dest_stn=dest_stn_str,
                        gap_min=_fl(t.get("gapMin")),
                        mct_min=_fl(t.get("mctMin")),
                        arr_min_of_day=_fl(t.get("arrMinOfDay")),
                        dep_min_of_day=_fl(t.get("depMinOfDay")),
                        assessment=None,
                        state=safe_state,
                        risk_score=None,
                        risk_score_range=None,
                        uncertainty_level="INSUFFICIENT_DATA",
                        confidence="UNAVAILABLE",
                        now_epoch=now_epoch,
                        now_min=now_min,
                        origin_epoch=origin_ep,
                        weather_in=None,
                        weather_out=None,
                        rep_in=rep1,
                        rep_out=rep2,
                        use_live_weather=bool(t.get("useLiveWeather", False)),
                        fallback_fog=str(t.get("fog", "dense")),
                    )
                )
            env0 = build_prediction_snapshot(
                trip=t,
                now_epoch=now_epoch,
                now_min=now_min,
                trigger="creation",
                transfer_predictions=nd_preds,
                overall_state=safe_state,
                overall_risk_score=None,
                model_version=MODEL_VERSION,
            )
            snap_ts0 = int(now_epoch * 1000)
            try:
                SNAPS.put_item(
                    Item=_dec(
                        {
                            "tripId": trip_id,
                            "ts": snap_ts0,
                            "nowMin": round(now_min, 1),
                            "delayMin": None,
                            "mu": None,
                            "sigma": None,
                            "muConn": None,
                            "sigmaConn": None,
                            "p": None,
                            "riskScore": None,
                            "riskScoreRange": None,
                            "isCalibratedProbability": False,
                            "uncertaintyLevel": "INSUFFICIENT_DATA",
                            "confidence": "UNAVAILABLE",
                            "uncertaintyReasons": ["no_reports_available"],
                            "state": safe_state,
                            "alert": False,
                            "why": "creation_no_data",
                            "source": "none",
                            "kind": "unavailable",
                            "schemaVersion": env0["schemaVersion"],
                            "modelVersion": env0["modelVersion"],
                            "snapshotId": env0["snapshotId"],
                            "contentSha256": env0["contentSha256"],
                            "dedupHash": env0["dedupHash"],
                            "recordKind": env0["recordKind"],
                            "immutable": True,
                            "trigger": "creation",
                            "predictedAtUtc": env0["predictedAtUtc"],
                            "predictedAtEpoch": env0["predictedAtEpoch"],
                            "ownerIdHash": env0["ownerIdHash"],
                            "isSimulated": env0["isSimulated"],
                            "isEligibleForValidation": False,
                            "retentionDays": env0["retentionDays"],
                            "prospective": env0,
                            "ttl": env0["ttl"],
                        }
                    ),
                    ConditionExpression="attribute_not_exists(tripId) AND attribute_not_exists(ts)",
                )
                nodata_snap_written = True
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                    emit_metrics({"SnapshotWriteFailure": 1}, dimensions={"Service": "fogmode-evaluator"})
                    emit_dynamodb_error("SnapshotsTable", "snapshot_put_creation_nodata", exc, service="fogmode-evaluator", request_id=req_id)
        emit_metrics({"EvaluationNoData": 1}, dimensions={"Service": "fogmode-evaluator"})
        log_event(
            severity="INFO",
            service="fogmode-evaluator",
            operation="evaluate_trip",
            request_id=req_id,
            outcome="no_data",
            duration_ms=(time.monotonic() - start_mono) * 1000.0,
            fields={"tripId": trip_id, "state": safe_state, "snapshotWritten": nodata_snap_written},
        )
        return {"tripId": trip_id, "noData": True, "state": safe_state, "snapshotWritten": nodata_snap_written}

    legs_cfg = t.get("legs") if isinstance(t.get("legs"), list) else []
    transfers_cfg = t.get("transfers") if isinstance(t.get("transfers"), list) else []
    is_multi_leg = len(legs_cfg) >= 3 and len(transfers_cfg) >= len(legs_cfg) - 1

    if not is_multi_leg and not reports1 and not reports2:
        return _persist_no_data()

    # Route-aware weather (optional live Open-Meteo, or manual/simulator preset).
    # Leg 2 is evaluated independently against its own route (never copies leg 1's inbound corridor).
    use_live_weather = bool(t.get("useLiveWeather", False))
    fallback_fog = str(t.get("fog", "dense"))
    leg1_cfg = t.get("leg1") or {}
    leg2_cfg = t.get("leg2") or {}
    merged_coords: Dict[str, Dict[str, Any]] = {}
    for cfg in (leg1_cfg, leg2_cfg):
        rc = cfg.get("routeCoords")
        if isinstance(rc, dict):
            for k_c, v_c in rc.items():
                if isinstance(v_c, dict) and v_c.get("lat") is not None and v_c.get("lon") is not None:
                    merged_coords[str(k_c).upper()] = {
                        "name": v_c.get("name", str(k_c).upper()),
                        "lat": float(v_c["lat"]),
                        "lon": float(v_c["lon"]),
                    }
    extra_weather_kw = {"station_coords": merged_coords} if merged_coords else {}
    if leg1_cfg.get("origin") or leg1_cfg.get("routeStations"):
        weather = get_route_weather(
            transfer_stn_str,
            fallback_fog=fallback_fog,
            enable_live=use_live_weather,
            leg="leg1",
            origin_stn=leg1_cfg.get("origin"),
            route_stations=leg1_cfg.get("routeStations"),
            **extra_weather_kw,
        )
    else:
        weather = get_corridor_fog(
            transfer_stn_str,
            fallback_fog=fallback_fog,
            enable_live=use_live_weather,
            **extra_weather_kw,
        )
    leg2_has_route_info = bool(
        leg2_cfg.get("origin") or leg2_cfg.get("routeStations") or leg2_cfg.get("originatesAtTransfer")
    )
    weather_leg2 = get_route_weather(
        transfer_stn_str,
        fallback_fog=fallback_fog,
        enable_live=use_live_weather,
        leg="leg2",
        origin_stn=leg2_cfg.get("origin"),
        route_stations=leg2_cfg.get("routeStations"),
        originates_at_transfer=bool(leg2_cfg.get("originatesAtTransfer", False)),
        prefetched_weather=weather,
        **extra_weather_kw,
    )
    if use_live_weather:
        fog_level = weather["fogCategory"]
        vis_leg1 = weather.get("minVisibilityM") if weather.get("source") == "open-meteo" else None
        fog_level_leg2 = weather_leg2["fogCategory"]
        vis_leg2 = weather_leg2.get("minVisibilityM") if weather_leg2.get("source") == "open-meteo" else None
    else:
        fog_level = fallback_fog
        vis_leg1 = None
        fog_level_leg2 = fallback_fog
        vis_leg2 = None

    rho_input: float | None = None
    invalid_rho = False
    raw_rho = t.get("delayCorrelation")
    if raw_rho is not None:
        try:
            rho_input = _validate_rho(raw_rho)
        except ValueError:
            rho_input = None
            invalid_rho = True

    trip_model = Trip(
        gap_min=float(t["gapMin"]),
        mct_min=float(t["mctMin"]),
        transfer_stn=transfer_stn_str,
        dest_stn=dest_stn_str,
    )
    prev_seen_leg1 = _fl(t.get("lastSeenMin"))
    prev_seen_leg2 = _fl(t.get("lastSeenMinLeg2"))
    use_historical_blend = prov_name != "sim" and bool(historical_ctx.get("available"))
    assessment = assess_connection(
        trip=trip_model,
        now_min=now_min,
        leg1_reports=reports1,
        leg2_reports=reports2,
        fog=fog_level,
        prev_state=str(t.get("state", "UNKNOWN")),
        prev_seen_leg1=prev_seen_leg1,
        prev_seen_leg2=prev_seen_leg2,
        transfer_stn=transfer_stn_str,
        dest_stn=trip_model.dest_stn,
        leg1_out_of_order=ooo1,
        leg2_out_of_order=ooo2,
        fog_leg2=fog_level_leg2,
        visibility_m=vis_leg1,
        visibility_m_leg2=vis_leg2,
        rho=rho_input,
        leg1_prior=historical_ctx.get("leg1") if use_historical_blend else None,
        leg2_prior=historical_ctx.get("leg2") if use_historical_blend else None,
    )

    t0_no_data = not reports1 and not assessment.disrupted
    if not is_multi_leg and t0_no_data:
        return _persist_no_data()

    p = assessment.risk_score
    state = "UNKNOWN" if (t0_no_data and str(t.get("state", "UNKNOWN")) in ("SAFE", "UNKNOWN")) else assessment.state
    mu1, sd1 = assessment.leg1.mu, assessment.leg1.sigma
    mu2, sd2 = assessment.leg2.mu, assessment.leg2.sigma
    stale_combined = assessment.stale_min
    eta_left = assessment.eta_left_min
    status_unknown = (
        assessment.leg1.data_status == DataStatus.UNKNOWN_STATUS.value
        or assessment.leg2.data_status == DataStatus.UNKNOWN_STATUS.value
    )

    # Multi-leg evaluation (only when trip has 3+ legs; 2-leg path stays untouched)
    updated_transfers: Optional[List[Dict[str, Any]]] = None
    extra_leg_reports_map: Dict[str, List[Dict[str, Any]]] = dict(t.get("legReports") or {}) if is_multi_leg else {}
    extra_leg_live_meta: Dict[str, Dict[str, Any]] = dict(t.get("legLiveMeta") or {}) if is_multi_leg else {}
    platform_readings: List[Tuple[str, str, str, Optional[Dict[str, Any]], int, str]] = [
        ("leg1", str(t["leg1"]["train"]), transfer_stn_str, rep1, 0, "arrival"),
        ("leg2", str(t["leg2"]["train"]), transfer_stn_str, rep2, 0, "departure"),
    ]
    overall_state = state
    overall_risk_score = _round_opt(p, 4)
    overall_risk_kind = "worst_transfer_heuristic"
    eta_by_transfer: Dict[int, float] = {0: eta_left}
    transfer_contexts: List[Dict[str, Any]] = []
    any_extra_usable = False

    if is_multi_leg:
        # Fetch reports for extra transfers (index >= 1) in bounded parallel with overall deadline
        fetch_tasks: List[Tuple[str, str, str, str, str]] = []
        for idx in range(1, len(transfers_cfg)):
            tr_m = transfers_cfg[idx]
            tr_s = str(tr_m.get("station", "")).upper()
            l_from = legs_cfg[idx]
            l_to = legs_cfg[idx + 1]
            # For RailRadar, "arrival"/"departure" selects delayArrival/delayDeparture;
            # for SimulatorProvider, "leg{n}" selects "leg{n}Reports".
            is_sim_prov = str(t.get("provider", "sim")) == "sim"
            fetch_tasks.append((
                f"t{idx}_from",
                str(l_from["train"]),
                str(l_from.get("date") or leg2_date),
                tr_s,
                f"leg{idx + 1}" if is_sim_prov else "arrival",
            ))
            fetch_tasks.append((
                f"t{idx}_to",
                str(l_to["train"]),
                str(l_to.get("date") or leg2_date),
                tr_s,
                f"leg{idx + 2}" if is_sim_prov else "departure",
            ))
        fetched_extra = _fetch_extra_reports_parallel(prov, fetch_tasks, now_min, t)
        t0_summary = _transfer_summary_from_assessment(dict(transfers_cfg[0]), assessment)
        if t0_no_data:
            t0_summary["state"] = state
        updated_transfers = [t0_summary]
        transfer_contexts.append(
            {
                "idx": 0,
                "meta": dict(transfers_cfg[0]),
                "assessment": assessment,
                "state": state,
                "p": p,
                "stale": stale_combined,
                "eta_left": eta_left,
                "fresh": assessment.fresh_for_recovery,
                "status_unknown": status_unknown,
                "cond_leg2": assessment.conditional_on_leg2_schedule,
                "disruption_reason": assessment.disruption_reason,
                "weather": weather,
                "weather_warning": None,
                "weather_is_partial": False,
                "from_leg": legs_cfg[0],
                "to_leg": legs_cfg[1],
                "rep_in": rep1,
                "rep_out": rep2,
                "station": transfer_stn_str,
                "dest": dest_stn_str,
                "has_data": not t0_no_data,
            }
        )
        for idx in range(1, len(transfers_cfg)):
            tr_m = dict(transfers_cfg[idx])
            tr_s = str(tr_m.get("station", "")).upper()
            tr_dest = str(tr_m.get("destStn") or "").upper() or None
            l_from = legs_cfg[idx]
            l_to = legs_cfg[idx + 1]
            r_from = fetched_extra.get(f"t{idx}_from")
            r_to = fetched_extra.get(f"t{idx}_to")
            hist_from_key = f"leg{idx + 1}_arr_t{idx}"
            hist_to_key = f"leg{idx + 2}_dep_t{idx}"
            raw_f, ooo_f = _append_report(
                extra_leg_reports_map.get(hist_from_key, []),
                r_from,
                leg="leg1",
                transfer_stn=tr_s,
                dest_stn=tr_dest,
            )
            raw_t, ooo_t = _append_report(
                extra_leg_reports_map.get(hist_to_key, []),
                r_to,
                leg="leg2",
                transfer_stn=tr_s,
                dest_stn=tr_dest,
            )
            extra_leg_reports_map[hist_from_key] = raw_f
            extra_leg_reports_map[hist_to_key] = raw_t
            if isinstance(r_from, dict) and any(r_from.get(k) is not None for k in ("current_station", "platform", "train_name")):
                extra_leg_live_meta[f"leg{idx + 1}"] = {
                    k: r_from[k]
                    for k in ("train_name", "platform", "current_station", "current_station_name", "current_lat", "current_lon", "speed_kmh", "last_updated_at")
                    if r_from.get(k) is not None
                }
            if isinstance(r_to, dict) and any(r_to.get(k) is not None for k in ("current_station", "platform", "train_name")):
                extra_leg_live_meta[f"leg{idx + 2}"] = {
                    k: r_to[k]
                    for k in ("train_name", "platform", "current_station", "current_station_name", "current_lat", "current_lon", "speed_kmh", "last_updated_at")
                    if r_to.get(k) is not None
                }
            # Track BOTH arriving and departing platform changes with distinct keys per transfer
            platform_readings.append((f"leg{idx + 1}_arr_t{idx}", str(l_from["train"]), tr_s, r_from, idx, "arrival"))
            platform_readings.append((f"leg{idx + 2}", str(l_to["train"]), tr_s, r_to, idx, "departure"))
            reps_f = _to_reports(raw_f)
            reps_t = _to_reports(raw_t)
            if not reps_f and not reps_t:
                updated_transfers.append({
                    **tr_m,
                    "state": "UNKNOWN",
                    "riskScore": None,
                    "uncertaintyLevel": "INSUFFICIENT_DATA",
                    "confidence": "UNAVAILABLE",
                    "disrupted": False,
                    "isCalibratedProbability": False,
                })
                transfer_contexts.append(
                    {
                        "idx": idx,
                        "meta": tr_m,
                        "assessment": None,
                        "state": "UNKNOWN",
                        "p": None,
                        "stale": None,
                        "eta_left": None,
                        "fresh": False,
                        "status_unknown": False,
                        "cond_leg2": False,
                        "disruption_reason": None,
                        "weather": None,
                        "weather_warning": None,
                        "weather_is_partial": False,
                        "from_leg": l_from,
                        "to_leg": l_to,
                        "rep_in": r_from,
                        "rep_out": r_to,
                        "station": tr_s,
                        "dest": tr_dest,
                        "has_data": False,
                    }
                )
                continue
            any_extra_usable = True
            tr_model = Trip(
                gap_min=float(tr_m.get("gapMin", 45)),
                mct_min=float(tr_m.get("mctMin", 20)),
                transfer_stn=tr_s,
                dest_stn=tr_dest,
            )
            tr_weather = get_corridor_fog(tr_s, fallback_fog=fallback_fog, enable_live=use_live_weather, **extra_weather_kw)
            tr_fog = str(tr_weather.get("fogCategory", fallback_fog))
            tr_hist_list = historical_ctx.get("perTransfer") if use_historical_blend else None
            tr_hist = tr_hist_list[idx] if (isinstance(tr_hist_list, list) and idx < len(tr_hist_list)) else {}
            tr_a = assess_connection(
                trip=tr_model,
                now_min=now_min,
                leg1_reports=reps_f,
                leg2_reports=reps_t,
                fog=tr_fog,
                prev_state=str(tr_m.get("state", "UNKNOWN")),
                transfer_stn=tr_s,
                dest_stn=tr_dest,
                leg1_out_of_order=ooo_f,
                leg2_out_of_order=ooo_t,
                fog_leg2=tr_fog,
                visibility_m=tr_weather.get("minVisibilityM"),
                visibility_m_leg2=tr_weather.get("minVisibilityM"),
                rho=rho_input,
                leg1_prior=tr_hist.get("arriving") if isinstance(tr_hist, dict) else None,
                leg2_prior=tr_hist.get("departing") if isinstance(tr_hist, dict) else None,
            )
            tr_eta = tr_a.eta_left_min
            eta_by_transfer[idx] = tr_eta
            updated_transfers.append(_transfer_summary_from_assessment(tr_m, tr_a))
            transfer_contexts.append(
                {
                    "idx": idx,
                    "meta": tr_m,
                    "assessment": tr_a,
                    "state": tr_a.state,
                    "p": tr_a.risk_score,
                    "stale": tr_a.stale_min,
                    "eta_left": tr_eta,
                    "fresh": tr_a.fresh_for_recovery,
                    "status_unknown": (
                        tr_a.leg1.data_status == DataStatus.UNKNOWN_STATUS.value
                        or tr_a.leg2.data_status == DataStatus.UNKNOWN_STATUS.value
                    ),
                    "cond_leg2": tr_a.conditional_on_leg2_schedule,
                    "disruption_reason": tr_a.disruption_reason,
                    "weather": tr_weather,
                    "weather_warning": tr_weather.get("coverageWarning") if (use_live_weather and tr_weather.get("isPartial")) else None,
                    "weather_is_partial": bool(use_live_weather and tr_weather.get("isPartial")),
                    "from_leg": l_from,
                    "to_leg": l_to,
                    "rep_in": r_from,
                    "rep_out": r_to,
                    "station": tr_s,
                    "dest": tr_dest,
                    "has_data": True,
                }
            )

        if t0_no_data and not any_extra_usable:
            return _persist_no_data()

        # Propagate non-mutating downstream impact from disrupted/critical earlier transfers
        # while keeping each transfer's own independent state and riskScore intact.
        prior_issue_reason: Optional[str] = None
        for idx_tr, tr_obj in enumerate(updated_transfers):
            tr_obj["priorTransferAffected"] = prior_issue_reason is not None
            if prior_issue_reason is not None:
                tr_obj["priorTransferReason"] = prior_issue_reason
            else:
                tr_obj.pop("priorTransferReason", None)
            if prior_issue_reason is None:
                st_cur = str(tr_obj.get("state") or "UNKNOWN")
                if tr_obj.get("disrupted") or st_cur == "DISRUPTED":
                    prior_issue_reason = (
                        f"Earlier transfer T{idx_tr + 1} at {tr_obj.get('station', '?')} is DISRUPTED — "
                        "this subsequent connection may be unreachable."
                    )
                elif st_cur == "CRITICAL":
                    prior_issue_reason = (
                        f"Earlier transfer T{idx_tr + 1} at {tr_obj.get('station', '?')} is CRITICAL "
                        "(high missed-connection risk) — this subsequent connection depends on catching it."
                    )

        overall_state = max(
            (str(tr.get("state", "UNKNOWN")) for tr in updated_transfers),
            key=lambda s: _OVERALL_STATE_RANK.get(s, 0),
        )
        scores = [float(tr["riskScore"]) for tr in updated_transfers if tr.get("riskScore") is not None]
        overall_risk_score = round(max(scores), 4) if scores else None
    elif len(transfers_cfg) == 1:
        updated_transfers = [_transfer_summary_from_assessment(dict(transfers_cfg[0]), assessment)]

    # Platform-change detection (baseline strictly from prior live reading, never scheduled platform)
    seed_platforms: Dict[str, Any] = dict(t.get("lastKnownPlatforms") or {})
    if "leg1" not in seed_platforms and isinstance(t.get("leg1LiveMeta"), dict):
        seed_platforms["leg1"] = t["leg1LiveMeta"].get("platform")
    if "leg2" not in seed_platforms and isinstance(t.get("leg2LiveMeta"), dict):
        seed_platforms["leg2"] = t["leg2LiveMeta"].get("platform")
    updated_platforms, updated_alerted_platforms, new_platform_changes = _detect_platform_changes(
        platform_readings,
        seed_platforms,
        t.get("lastAlertedPlatforms") or {},
        now_min,
        now_epoch,
        eta_by_transfer=eta_by_transfer,
    )
    platform_history = (list(t.get("platformChanges") or []) + new_platform_changes)[-MAX_PLATFORM_CHANGE_HISTORY:]

    alert_eval_state = overall_state if is_multi_leg else state
    alert_eval_p = overall_risk_score if (is_multi_leg and overall_risk_score is not None) else p
    alert_disruption = assessment.disruption_reason
    alert_primary_ctx: Optional[Dict[str, Any]] = None
    firing_transfer_results: Dict[int, Tuple[str, Dict[str, Any]]] = {}

    if not is_multi_leg:
        alert, why = should_alert(
            alerted_state=str(t.get("alertedState", "UNKNOWN")),
            new_state=state,
            p=p,
            last_alert_p=_fl(t.get("lastAlertP")),
            now_min=now_min,
            last_alert_t=_fl(t.get("lastAlertMin")),
            stale_min=stale_combined,
            eta_left_min=eta_left,
            fresh=assessment.fresh_for_recovery,
            status_unknown=status_unknown,
            disruption_reason=assessment.disruption_reason,
            last_disruption_reason=t.get("lastAlertDisruptionReason"),
            conditional_on_leg2_schedule=assessment.conditional_on_leg2_schedule,
            platform_changes=new_platform_changes,
        )
    else:
        # Evaluate R0-R5, R7, R8 independently per transfer using each transfer's own metrics.
        for ctx in transfer_contexts:
            idx = ctx["idx"]
            tr_m = ctx["meta"]
            tr_pcs = [pc for pc in new_platform_changes if pc.get("transferIndex") == idx]
            if not ctx["has_data"] and not tr_pcs:
                continue
            tr_prev_alerted = str(tr_m.get("alertedState", "UNKNOWN"))
            tr_alert, tr_why = should_alert(
                alerted_state=tr_prev_alerted,
                new_state=ctx["state"],
                p=ctx["p"],
                last_alert_p=_fl(tr_m.get("lastAlertP")),
                now_min=now_min,
                last_alert_t=_fl(tr_m.get("lastAlertMin")),
                stale_min=ctx["stale"],
                eta_left_min=ctx["eta_left"] if ctx["eta_left"] is not None else 0.0,
                fresh=ctx["fresh"],
                status_unknown=ctx["status_unknown"],
                disruption_reason=ctx["disruption_reason"],
                last_disruption_reason=tr_m.get("lastAlertDisruptionReason"),
                conditional_on_leg2_schedule=ctx["cond_leg2"],
                platform_changes=tr_pcs,
            )
            # Suppress individual-transfer R6 all-clear; R6 is evaluated across ALL transfers below.
            if tr_alert and tr_why not in ("all clear", "status verified - all clear"):
                firing_transfer_results[idx] = (tr_why, ctx)

        if firing_transfer_results:
            alert = True
            best_idx = max(
                firing_transfer_results.keys(),
                key=lambda i: (
                    _alert_why_priority(firing_transfer_results[i][0]),
                    _OVERALL_STATE_RANK.get(firing_transfer_results[i][1]["state"], 0),
                    float(firing_transfer_results[i][1]["p"]) if firing_transfer_results[i][1]["p"] is not None else -1.0,
                ),
            )
            why, alert_primary_ctx = firing_transfer_results[best_idx]
            alert_disruption = alert_primary_ctx["disruption_reason"]
            if overall_state == "DISRUPTED" and not alert_disruption and updated_transfers:
                alert_disruption = next((tr.get("disruptionReason") for tr in updated_transfers if tr.get("disrupted")), None)
        else:
            # Journey-level R6 all-clear: requires ALL transfers to be SAFE, fresh, and verified.
            all_safe_verified = bool(transfer_contexts) and all(
                ctx["state"] == "SAFE"
                and ctx["fresh"]
                and not ctx["status_unknown"]
                and not ctx["cond_leg2"]
                and ctx["p"] is not None
                and ctx["stale"] is not None
                and ctx["stale"] < STALE_THRESHOLD_MIN
                for ctx in transfer_contexts
            )
            prev_trip_alerted = str(t.get("alertedState", "UNKNOWN"))
            if all_safe_verified and prev_trip_alerted in ("WATCH", "AT_RISK", "CRITICAL", "DISRUPTED"):
                alert, why = True, "all clear"
                alert_primary_ctx = transfer_contexts[0]
            elif all_safe_verified and prev_trip_alerted == "UNKNOWN" and _fl(t.get("lastAlertMin")) is not None:
                alert, why = True, "status verified - all clear"
                alert_primary_ctx = transfer_contexts[0]
            else:
                alert, why = False, ""

    primary_est = assessment.leg1 if assessment.leg1.source is not None else assessment.leg2
    fallback_rep = reports1[-1] if reports1 else (reports2[-1] if reports2 else None)
    data_source = primary_est.source or (fallback_rep.source if fallback_rep is not None else "none")
    data_kind = primary_est.kind or (fallback_rep.kind if fallback_rep is not None else "unavailable")
    score_rounded = _round_opt(p, 4)
    score_range = (
        [round(assessment.risk_score_range[0], 4), round(assessment.risk_score_range[1], 4)]
        if assessment.risk_score_range is not None
        else None
    )
    model_components = {
        "sigmaModel": _round_opt(assessment.leg1.sigma_model, 4),
        "sigmaStale": _round_opt(assessment.leg1.sigma_stale, 4),
        "sigmaConflict": _round_opt(assessment.leg1.sigma_conflict, 4),
        "sigmaModelConn": _round_opt(assessment.leg2.sigma_model, 4),
        "sigmaStaleConn": _round_opt(assessment.leg2.sigma_stale, 4),
        "sigmaConflictConn": _round_opt(assessment.leg2.sigma_conflict, 4),
        "connSigmaModelUsed": _round_opt(assessment.conn_sigma_model_used, 4),
        "baseSd": _round_opt(assessment.base_sd, 4),
        "staleSd": _round_opt(assessment.stale_sd, 4),
        "shortfallMin": _round_opt(assessment.shortfall_min, 4),
        "mctSd": round(assessment.mct_sd, 4),
        "rhoUsed": _round_opt(assessment.rho_used, 4),
        "rhoSource": assessment.rho_source,
        "driftRate": _round_opt(assessment.leg1.drift_rate, 6),
        "driftRateConn": _round_opt(assessment.leg2.drift_rate, 6),
        "trendPointsUsed": assessment.leg1.trend_points_used,
        "trendPointsUsedConn": assessment.leg2.trend_points_used,
        "fogParamSource": assessment.leg1.fog_param_source,
        "fogParamSourceConn": assessment.leg2.fog_param_source,
    }
    uncertainty_reasons = list(assessment.uncertainty_reasons)
    if invalid_rho:
        uncertainty_reasons.append("invalid_correlation_fallback")
    uncertainty_level = assessment.uncertainty_level
    confidence = assessment.confidence
    weather_is_partial = False
    weather_warning: str | None = None
    if use_live_weather and weather.get("isPartial"):
        weather_is_partial = True
        weather_warning = weather.get("coverageWarning")
        if weather.get("source") == "manual-preset":
            uncertainty_reasons.append("weather_forecast_unavailable")
        else:
            uncertainty_reasons.append("weather_coverage_partial")
        # Reflect weather uncertainty without altering the numerical risk score or fog classification.
        if not assessment.disrupted and uncertainty_level == "LOW":
            uncertainty_level = "MODERATE"
            confidence = "MEDIUM"
    if use_live_weather and leg2_has_route_info and weather_leg2.get("isPartial"):
        if weather_leg2.get("source") == "manual-preset":
            uncertainty_reasons.append("leg2_weather_forecast_unavailable")
        else:
            uncertainty_reasons.append("leg2_weather_coverage_partial")
        if not assessment.disrupted and uncertainty_level == "LOW":
            uncertainty_level = "MODERATE"
            confidence = "MEDIUM"

    # Never advance lastKnownPlatforms for a change if alert was not actually emitted on this tick
    persisted_platforms = updated_platforms
    if new_platform_changes and not alert:
        persisted_platforms = {}
        for k, v in (seed_platforms or {}).items():
            nv = normalize_platform(v)
            if nv is not None:
                persisted_platforms[k] = nv
        changed_legs = {pc["leg"] for pc in new_platform_changes}
        for k, v in updated_platforms.items():
            if k not in changed_legs:
                persisted_platforms[k] = v

    new_ver = int(t.get("version", 0)) + 1
    finished_sim = t.get("provider", "sim") == "sim" and now_min >= 340.0
    upd: Dict[str, Any] = {
        "state": state,
        "lastP": score_rounded,
        "riskScore": score_rounded,
        "riskScoreRange": score_range,
        "isCalibratedProbability": assessment.is_calibrated_probability,
        "riskScoreKind": assessment.risk_score_kind,
        "uncertaintyLevel": uncertainty_level,
        "confidence": confidence,
        "uncertaintyReasons": uncertainty_reasons,
        "dataSufficient": assessment.data_sufficient,
        "conditionalOnLeg2Schedule": assessment.conditional_on_leg2_schedule,
        "disrupted": assessment.disrupted,
        "disruptionReason": assessment.disruption_reason,
        "leg1Status": assessment.leg1.operational_status,
        "leg2Status": assessment.leg2.operational_status,
        "leg1DataStatus": assessment.leg1.data_status,
        "leg2DataStatus": assessment.leg2.data_status,
        "lastSeenMin": (
            assessment.leg1.last_report_t
            if assessment.leg1.last_delay_min is not None and assessment.leg1.last_report_t is not None
            else prev_seen_leg1
        ),
        "lastSeenMinLeg2": (
            assessment.leg2.last_report_t
            if assessment.leg2.last_delay_min is not None and assessment.leg2.last_report_t is not None
            else prev_seen_leg2
        ),
        "staleMin": _round_opt(stale_combined, 1),
        "staleMinLeg1": _round_opt(assessment.stale_min_leg1, 1),
        "staleMinLeg2": _round_opt(assessment.stale_min_leg2, 1),
        "mu": _round_opt(mu1, 2),
        "sigma": _round_opt(sd1, 2),
        "muConn": _round_opt(mu2, 2),
        "sigmaConn": _round_opt(sd2, 2),
        **model_components,
        "effectiveFog": fog_level,
        "effectiveFogLeg2": fog_level_leg2,
        "visibilityMLeg1": _round_opt(vis_leg1, 1),
        "visibilityMLeg2": _round_opt(vis_leg2, 1),
        "weather": weather,
        "weatherLeg2": weather_leg2,
        "weatherIsPartial": weather_is_partial,
        "weatherCoverageWarning": weather_warning,
        "weatherLeg2RouteSpecific": bool(weather_leg2.get("routeSpecific", False)),
        "weatherLeg2CoverageWarning": weather_leg2.get("coverageWarning"),
        "leg1Reports": raw1,
        "leg2Reports": raw2,
        **(
            {
                "leg1LiveMeta": {
                    k: rep1[k]
                    for k in ("train_name", "platform", "current_station", "current_station_name", "current_lat", "current_lon", "speed_kmh", "last_updated_at")
                    if rep1.get(k) is not None
                }
            }
            if isinstance(rep1, dict) and any(rep1.get(k) is not None for k in ("current_station", "platform", "train_name"))
            else {}
        ),
        **(
            {
                "leg2LiveMeta": {
                    k: rep2[k]
                    for k in ("train_name", "platform", "current_station", "current_station_name", "current_lat", "current_lon", "speed_kmh", "last_updated_at")
                    if rep2.get(k) is not None
                }
            }
            if isinstance(rep2, dict) and any(rep2.get(k) is not None for k in ("current_station", "platform", "train_name"))
            else {}
        ),
        "lastKnownPlatforms": persisted_platforms,
        "lastAlertedPlatforms": updated_alerted_platforms if (alert or not new_platform_changes) else dict(t.get("lastAlertedPlatforms") or {}),
        "platformChanges": platform_history,
        "overallState": overall_state,
        "historicalContext": historical_ctx,
        "priorBlend": _prior_blend_from_assessment(assessment),
        "evaluatedAt": evaluated_at_iso,
        "missedConnectionLikely": bool(
            (overall_state if is_multi_leg else state) in ("CRITICAL", "DISRUPTED")
        ),
        "overallRiskScore": overall_risk_score,
        "overallRiskKind": overall_risk_kind,
        **({"transfers": updated_transfers} if updated_transfers is not None else {}),
        **({"legReports": extra_leg_reports_map} if is_multi_leg else {}),
        **({"legLiveMeta": extra_leg_live_meta} if is_multi_leg and extra_leg_live_meta else {}),
        "dataSource": data_source,
        "dataKind": data_kind,
        "updatedAt": int(now_epoch),
        "version": new_ver,
        **({"status": "ENDED"} if finished_sim else {}),
        **extra,
    }

    effective_state = alert_eval_state if is_multi_leg else state
    effective_p_rounded = _round_opt(alert_eval_p, 4) if is_multi_leg else score_rounded
    effective_disruption = alert_disruption if is_multi_leg else assessment.disruption_reason
    prev_alert_count = max(0, int(t.get("alertCount") or 0))
    try:
        max_alerts_per_trip = max(1, int(os.environ.get("MAX_ALERTS_PER_TRIP", "6")))
    except ValueError:
        max_alerts_per_trip = 6

    delivery_event_id = str(event.get("id") or event.get("deliveryId") or "").strip()
    alert_suppressed_reason: Optional[str] = None
    if alert and delivery_event_id and str(t.get("lastAlertDeliveryId") or "") == delivery_event_id:
        alert_suppressed_reason = "duplicate_delivery_event"
        log_event(
            severity="INFO",
            service="fogmode-evaluator",
            operation="alert_limit_check",
            request_id=req_id,
            outcome="suppressed",
            fields={
                "tripId": trip_id,
                "reason": alert_suppressed_reason,
                "deliveryId": delivery_event_id,
                "alertCount": prev_alert_count,
                "maxAlertsPerTrip": max_alerts_per_trip,
                "suppressedWhy": why,
            },
        )
        alert = False
        why = ""
    elif alert and prev_alert_count >= max_alerts_per_trip:
        alert_suppressed_reason = "max_alerts_reached"
        emit_metrics({"AlertSuppressedLimit": 1}, dimensions={"Service": "fogmode-evaluator"})
        log_event(
            severity="INFO",
            service="fogmode-evaluator",
            operation="alert_limit_check",
            request_id=req_id,
            outcome="suppressed",
            fields={
                "tripId": trip_id,
                "reason": alert_suppressed_reason,
                "alertCount": prev_alert_count,
                "maxAlertsPerTrip": max_alerts_per_trip,
                "suppressedWhy": why,
                "state": effective_state,
            },
        )
        alert = False
        why = ""

    new_alert_count = prev_alert_count + 1 if alert else prev_alert_count
    alert_event_id = f"{trip_id}#{effective_state}#{new_ver}"
    alert_render_state = effective_state
    prev_alert_snapshot: Optional[Dict[str, Any]] = None
    if alert:
        prev_alert_snapshot = {
            "alertCount": prev_alert_count,
            "alertedState": str(t.get("alertedState", "UNKNOWN")),
            "lastAlertP": t.get("lastAlertP"),
            "lastAlertMin": t.get("lastAlertMin"),
            "lastAlertWhy": t.get("lastAlertWhy"),
            "lastAlertDisruptionReason": t.get("lastAlertDisruptionReason"),
            "lastAlertEventId": t.get("lastAlertEventId"),
            "lastAlertDeliveryId": t.get("lastAlertDeliveryId"),
            "lastAlertedPlatforms": dict(t.get("lastAlertedPlatforms") or {}),
            **({"transfers": t.get("transfers")} if is_multi_leg and t.get("transfers") is not None else {}),
        }
        prev_alerted = str(t.get("alertedState", "UNKNOWN"))
        # If R7 fired an UNKNOWN advisory while state is WATCH/AT_RISK outside the horizon,
        # record alertedState as UNKNOWN (not WATCH/AT_RISK) so a later escalation inside the
        # horizon still triggers R1, while repeated UNKNOWN advisories remain throttled.
        if why.startswith("platform changed:"):
            # R8 platform-change alert must NEVER overwrite alertedState so subsequent
            # R1 escalations or R6 all-clears behave identically.
            alert_render_state = prev_alerted
        elif (
            why == "train operational status unknown - verify live"
            and effective_state in ("WATCH", "AT_RISK")
            and prev_alerted in ("SAFE", "UNKNOWN")
        ):
            alert_render_state = "UNKNOWN"
        if is_multi_leg and updated_transfers is not None:
            if why in ("all clear", "status verified - all clear"):
                for tr_obj in updated_transfers:
                    tr_obj["alertedState"] = "SAFE"
                    tr_obj["lastAlertMin"] = now_min
                    tr_obj["lastAlertP"] = tr_obj.get("riskScore")
                    tr_obj["lastAlertDisruptionReason"] = None
            else:
                for f_idx, (f_why, f_ctx) in firing_transfer_results.items():
                    tr_obj = updated_transfers[f_idx]
                    if not f_why.startswith("platform changed:"):
                        f_prev = str(tr_obj.get("alertedState", "UNKNOWN"))
                        if f_why == "train operational status unknown - verify live" and f_ctx["state"] in ("WATCH", "AT_RISK") and f_prev in ("SAFE", "UNKNOWN"):
                            tr_obj["alertedState"] = "UNKNOWN"
                        else:
                            tr_obj["alertedState"] = f_ctx["state"]
                    tr_obj["lastAlertMin"] = now_min
                    tr_obj["lastAlertP"] = _round_opt(f_ctx["p"], 4)
                    tr_obj["lastAlertDisruptionReason"] = f_ctx["disruption_reason"] if f_ctx["state"] == "DISRUPTED" else None
            upd["transfers"] = updated_transfers
        upd.update(
            {
                "alertedState": alert_render_state,
                "lastAlertP": effective_p_rounded,
                "lastAlertMin": now_min,
                "lastAlertWhy": why,
                "lastAlertDisruptionReason": effective_disruption if effective_state == "DISRUPTED" else None,
                "lastAlertEventId": alert_event_id,
                "alertCount": new_alert_count,
                "maxAlertsPerTrip": max_alerts_per_trip,
                **({"lastAlertDeliveryId": delivery_event_id} if delivery_event_id else {}),
            }
        )

    # Build immutable prospective prediction snapshot envelope (zero PII, zero post-run leakage)
    origin_ep = _fl(t.get("originEpoch"), now_epoch)
    transfer_predictions: List[Dict[str, Any]] = []
    if is_multi_leg and transfer_contexts:
        for ctx in transfer_contexts:
            c_idx = int(ctx["idx"])
            c_meta = ctx.get("meta") or {}
            c_a = ctx.get("assessment")
            c_from = ctx["from_leg"]
            c_to = ctx["to_leg"]
            c_range = (
                [round(c_a.risk_score_range[0], 4), round(c_a.risk_score_range[1], 4)]
                if (c_a is not None and c_a.risk_score_range is not None)
                else None
            )
            transfer_predictions.append(
                build_transfer_prediction(
                    transfer_index=c_idx,
                    from_leg={"train": c_from.get("train"), "date": str(c_from.get("date") or leg1_date)},
                    to_leg={"train": c_to.get("train"), "date": str(c_to.get("date") or leg2_date)},
                    station=str(ctx["station"]),
                    dest_stn=ctx.get("dest"),
                    gap_min=_fl(c_meta.get("gapMin", t.get("gapMin"))),
                    mct_min=_fl(c_meta.get("mctMin", t.get("mctMin"))),
                    arr_min_of_day=_fl(c_meta.get("arrMinOfDay", t.get("arrMinOfDay") if c_idx == 0 else None)),
                    dep_min_of_day=_fl(c_meta.get("depMinOfDay", t.get("depMinOfDay") if c_idx == 0 else None)),
                    assessment=c_a,
                    state=str(ctx["state"]),
                    risk_score=ctx.get("p"),
                    risk_score_range=c_range,
                    uncertainty_level=str(uncertainty_level if c_idx == 0 else (c_a.uncertainty_level if c_a is not None else "INSUFFICIENT_DATA")),
                    confidence=str(confidence if c_idx == 0 else (c_a.confidence if c_a is not None else "UNAVAILABLE")),
                    now_epoch=now_epoch,
                    now_min=now_min,
                    origin_epoch=origin_ep,
                    weather_in=weather if c_idx == 0 else ctx.get("weather"),
                    weather_out=weather_leg2 if c_idx == 0 else ctx.get("weather"),
                    rep_in=ctx.get("rep_in"),
                    rep_out=ctx.get("rep_out"),
                    use_live_weather=use_live_weather,
                    fallback_fog=fallback_fog,
                )
            )
    else:
        transfer_predictions.append(
            build_transfer_prediction(
                transfer_index=0,
                from_leg={"train": t["leg1"]["train"], "date": leg1_date},
                to_leg={"train": t["leg2"]["train"], "date": leg2_date},
                station=transfer_stn_str,
                dest_stn=dest_stn_str,
                gap_min=_fl(t.get("gapMin")),
                mct_min=_fl(t.get("mctMin")),
                arr_min_of_day=_fl(t.get("arrMinOfDay")),
                dep_min_of_day=_fl(t.get("depMinOfDay")),
                assessment=assessment,
                state=state,
                risk_score=p,
                risk_score_range=score_range,
                uncertainty_level=uncertainty_level,
                confidence=confidence,
                now_epoch=now_epoch,
                now_min=now_min,
                origin_epoch=origin_ep,
                weather_in=weather,
                weather_out=weather_leg2,
                rep_in=rep1,
                rep_out=rep2,
                use_live_weather=use_live_weather,
                fallback_fog=fallback_fog,
            )
        )

    prospective_env = build_prediction_snapshot(
        trip=t,
        now_epoch=now_epoch,
        now_min=now_min,
        trigger="alert" if (alert and trigger == "scheduled") else trigger,
        transfer_predictions=transfer_predictions,
        overall_state=overall_state,
        overall_risk_score=overall_risk_score,
        model_version=MODEL_VERSION,
    )
    should_write_snap, snap_reason = should_capture_snapshot(
        trigger=trigger,
        alert=alert,
        now_epoch=now_epoch,
        last_snapshot_epoch=_fl(t.get("lastSnapshotEpoch")),
        dedup_hash=prospective_env["dedupHash"],
        last_dedup_hash=str(t["lastSnapshotHash"]) if t.get("lastSnapshotHash") else None,
    )
    raw_snap_ts = int(now_epoch * 1000)
    prev_snap_ts = int(t["lastSnapshotTs"]) if t.get("lastSnapshotTs") is not None else None
    if should_write_snap and prev_snap_ts is not None and raw_snap_ts <= prev_snap_ts and snap_reason != "duplicate_within_interval":
        snap_ts = prev_snap_ts + 1
        # Keep snapshotId aligned with bumped sort key (snapshotId is excluded from contentSha256).
        prospective_env["snapshotId"] = f"{trip_id}#{snap_ts}#{prospective_env['contentSha256'][:12]}"
    else:
        snap_ts = raw_snap_ts
    if should_write_snap:
        upd["lastSnapshotEpoch"] = round(now_epoch, 3)
        upd["lastSnapshotHash"] = prospective_env["dedupHash"]
        upd["lastSnapshotTs"] = snap_ts

    # CLAIM-BEFORE-SEND: commit state with optimistic locking (and atomic alertCount < max guard) BEFORE publishing SNS
    update_names = {f"#{k}": k for k in upd}
    update_vals: Dict[str, Any] = {**{f":{k}": v for k, v in upd.items()}, ":expected": int(t.get("version", 0))}
    update_cond = "#version = :expected"
    if alert:
        update_names.setdefault("#alertCount", "alertCount")
        update_vals[":max_alerts"] = max_alerts_per_trip
        update_cond = "#version = :expected AND (attribute_not_exists(#alertCount) OR #alertCount < :max_alerts)"
    try:
        TRIPS.update_item(
            Key={"tripId": trip_id},
            UpdateExpression="SET " + ", ".join(f"#{k} = :{k}" for k in upd),
            ConditionExpression=update_cond,
            ExpressionAttributeNames=update_names,
            ExpressionAttributeValues=_dec(update_vals),
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            log_event(
                severity="INFO",
                service="fogmode-evaluator",
                operation="trip_update_conflict",
                request_id=req_id,
                outcome="conflict",
                fields={
                    "tripId": trip_id,
                    "alertClaimed": alert,
                    "expectedVersion": int(t.get("version", 0)),
                    "alertCount": prev_alert_count,
                    "maxAlertsPerTrip": max_alerts_per_trip,
                },
            )
            return {"tripId": trip_id, "conflict": True, "alert": False, "alertDelivered": False}
        emit_dynamodb_error("TripsTable", "trip_update", exc, service="fogmode-evaluator", request_id=req_id)
        raise

    # Persist immutable evaluation + prospective prediction snapshot (configurable TTL, default 180 days)
    leg1_delay_rounded = _round_opt(assessment.leg1.last_delay_min, 1)
    snapshot_written = False
    snapshot_skipped_reason: Optional[str] = None if should_write_snap else snap_reason
    if should_write_snap:
        snap_item: Dict[str, Any] = {
            "tripId": trip_id,
            "ts": snap_ts,
            "nowMin": round(now_min, 1),
            "delayMin": leg1_delay_rounded,
            "mu": round(mu1, 1) if mu1 is not None else None,
            "sigma": round(sd1, 1) if sd1 is not None else None,
            "muConn": _round_opt(mu2, 1),
            "sigmaConn": _round_opt(sd2, 1),
            **model_components,
            "p": score_rounded,
            "riskScore": score_rounded,
            "riskScoreRange": score_range,
            "isCalibratedProbability": assessment.is_calibrated_probability,
            "uncertaintyLevel": uncertainty_level,
            "confidence": confidence,
            "uncertaintyReasons": uncertainty_reasons,
            "weatherIsPartial": weather_is_partial,
            "leg1Status": assessment.leg1.operational_status,
            "leg2Status": assessment.leg2.operational_status,
            "leg1DataStatus": assessment.leg1.data_status,
            "leg2DataStatus": assessment.leg2.data_status,
            "disruptionReason": effective_disruption if (is_multi_leg and alert) else assessment.disruption_reason,
            "state": effective_state if (is_multi_leg and alert) else state,
            "staleMin": round(stale_combined, 1) if stale_combined is not None else None,
            "staleMinLeg1": round(assessment.stale_min_leg1, 1) if assessment.stale_min_leg1 is not None else None,
            "staleMinLeg2": round(assessment.stale_min_leg2, 1) if assessment.stale_min_leg2 is not None else None,
            "alert": alert,
            "why": why,
            **({"platformChanges": new_platform_changes} if new_platform_changes else {}),
            "source": data_source,
            "kind": data_kind,
            # Phase 6D.5 prospective validation metadata (additive; strictly immutable)
            "schemaVersion": prospective_env["schemaVersion"],
            "modelVersion": prospective_env["modelVersion"],
            "snapshotId": prospective_env["snapshotId"],
            "contentSha256": prospective_env["contentSha256"],
            "dedupHash": prospective_env["dedupHash"],
            "recordKind": prospective_env["recordKind"],
            "immutable": True,
            "trigger": prospective_env["trigger"],
            "captureReason": snap_reason,
            "predictedAtUtc": prospective_env["predictedAtUtc"],
            "predictedAtEpoch": prospective_env["predictedAtEpoch"],
            "ownerIdHash": prospective_env["ownerIdHash"],
            "isSimulated": prospective_env["isSimulated"],
            "isEligibleForValidation": prospective_env["isEligibleForValidation"],
            "retentionDays": prospective_env["retentionDays"],
            "prospective": prospective_env,
            "ttl": prospective_env["ttl"],
        }
        try:
            SNAPS.put_item(
                Item=_dec(snap_item),
                ConditionExpression="attribute_not_exists(tripId) AND attribute_not_exists(ts)",
            )
            snapshot_written = True
        except ClientError as exc:
            snapshot_written = False
            err_code = exc.response["Error"]["Code"]
            if err_code == "ConditionalCheckFailedException":
                snapshot_skipped_reason = "already_exists"
            else:
                # Never drop a committed passenger SNS alert because of a transient snapshot write error.
                snapshot_skipped_reason = "write_failed"
                emit_metrics({"SnapshotWriteFailure": 1}, dimensions={"Service": "fogmode-evaluator"})
                emit_dynamodb_error("SnapshotsTable", "snapshot_put", exc, service="fogmode-evaluator", request_id=req_id)

    alert_delivered = False
    if alert:
        if is_multi_leg and alert_primary_ctx is not None:
            p_ctx = alert_primary_ctx
            p_a = p_ctx["assessment"]
            r_trip = {
                **t,
                "leg1": p_ctx["from_leg"],
                "leg2": p_ctx["to_leg"],
                "transferStn": p_ctx["station"],
                "destStn": p_ctx["dest"],
                "gapMin": p_ctx["meta"].get("gapMin", t["gapMin"]),
                "mctMin": p_ctx["meta"].get("mctMin", t["mctMin"]),
                "arrMinOfDay": p_ctx["meta"].get("arrMinOfDay", t["arrMinOfDay"]),
            }
            r_state = alert_render_state if not why.startswith("platform changed:") else p_ctx["state"]
            r_p = p_ctx["p"]
            r_mu1 = p_a.leg1.mu if p_a is not None else None
            r_sd1 = p_a.leg1.sigma if p_a is not None else None
            r_mu2 = p_a.leg2.mu if p_a is not None else None
            r_stale = p_ctx["stale"]
            r_vis = (p_ctx["weather"] or {}).get("minVisibilityM")
            r_disruption = p_ctx["disruption_reason"] or effective_disruption
            r_cond = p_ctx["cond_leg2"]
            r_unc = p_a.uncertainty_level if p_a is not None else "INSUFFICIENT_DATA"
            r_unk = p_ctx["status_unknown"]
            r_wwarn = p_ctx["weather_warning"]
            r_wpart = p_ctx["weather_is_partial"]
            r_l1_reaches = (
                p_a is None
                or p_a.leg1.operational_status not in (TrainStatus.CANCELLED.value, TrainStatus.SHORT_TERMINATED.value)
                or p_a.leg1.data_status != DataStatus.DISRUPTED.value
            )
            r_date = str(p_ctx["from_leg"].get("date") or leg1_date)
        else:
            r_trip = t
            r_state = alert_render_state
            r_p = p
            r_mu1, r_sd1, r_mu2 = mu1, sd1, mu2
            r_stale = stale_combined
            r_vis = weather.get("minVisibilityM")
            r_disruption = assessment.disruption_reason
            r_cond = assessment.conditional_on_leg2_schedule
            r_unc = uncertainty_level
            r_unk = status_unknown
            r_wwarn = weather_warning
            r_wpart = weather_is_partial
            r_l1_reaches = assessment.leg1.operational_status not in (
                TrainStatus.CANCELLED.value,
                TrainStatus.SHORT_TERMINATED.value,
            ) or assessment.leg1.data_status != DataStatus.DISRUPTED.value
            r_date = leg1_date

        recommendation_note = None
        if r_l1_reaches and r_mu1 is not None and r_sd1 is not None:
            cautious_arr = float(r_trip["arrMinOfDay"]) + cautious_eta_delay(r_mu1, r_sd1)
            if prov_name != "sim":
                cautious_arr = clamp_eta_to_now_ist(cautious_arr, r_date, now_epoch=now_epoch)
            r_dest = str(r_trip["destStn"]) if r_trip.get("destStn") else None
            r_unc_flag = r_unc in ("HIGH", "INSUFFICIENT_DATA")
            rec = None
            if prov_name == "railradar" and r_dest:
                from common.railradar import get_cached_live_train, recommend_trains_between

                live_rec = recommend_trains_between(
                    r_trip["transferStn"],
                    r_dest,
                    eta_min_of_day=cautious_arr,
                    mct_min=float(r_trip["mctMin"]),
                    exclude_train=r_trip["leg2"]["train"],
                    k=3,
                    base_date=r_date,
                    status_lookup=lambda tn, dd, st: get_cached_live_train(tn, dd, st, leg="leg2"),
                    feeder_eta_uncertain=r_unc_flag,
                    suppress_next_day_if_same_day=True,
                )
                if live_rec.options:
                    rec = live_rec
            if rec is None:
                rec = recommend_services(
                    TIMETABLE,
                    r_trip["transferStn"],
                    cautious_arr,
                    float(r_trip["mctMin"]),
                    destination=r_dest,
                    exclude_train=r_trip["leg2"]["train"],
                    base_date=r_date,
                    feeder_eta_uncertain=r_unc_flag,
                    allow_demo_fallback=(prov_name == "sim"),
                    suppress_next_day_if_same_day=True,
                )
            opts = rec.options
            recommendation_note = rec.explanation
        else:
            opts = []
            if not r_l1_reaches:
                recommendation_note = (
                    f"Feeder train {r_trip['leg1']['train']} is disrupted and may not reach {r_trip['transferStn']}; "
                    "onward backup options are withheld."
                )
        subject, body = render_alert(
            r_trip,
            r_state,
            r_p,
            why,
            r_mu1,
            r_stale,
            opts,
            mu_conn=r_mu2,
            visibility_m=r_vis,
            disruption_reason=r_disruption,
            conditional_on_leg2_schedule=r_cond,
            uncertainty_level=r_unc,
            status_unknown=r_unk,
            recommendation_note=recommendation_note,
            weather_warning=r_wwarn,
            weather_is_partial=r_wpart,
            platform_changes=new_platform_changes if new_platform_changes else None,
            alert_number=new_alert_count,
            max_alerts=max_alerts_per_trip,
        )
        # Reconcile FilterPolicy for subscriptions that were PendingConfirmation when this trip was created.
        sub_email = str(t.get("email") or "").strip()
        if sub_email and str(t.get("subscriptionStatus") or "") != "active":
            try:
                max_sns = max(1, int(os.environ.get("MAX_SNS_TRIPS_PER_EMAIL", "5")))
            except ValueError:
                max_sns = 5
            rec_status = ensure_email_subscription(
                sns, TOPIC, sub_email, trip_id, max_trips=max_sns, allow_subscribe=False
            )
            if rec_status == "active":
                try:
                    TRIPS.update_item(
                        Key={"tripId": trip_id},
                        UpdateExpression="SET subscriptionStatus = :st",
                        ExpressionAttributeValues={":st": "active"},
                    )
                except Exception:
                    pass
        safe_subject = sanitize_sns_subject(subject)
        try:
            pub_res = sns.publish(
                TopicArn=TOPIC,
                Subject=safe_subject,
                Message=body,
                MessageAttributes={"tripId": {"DataType": "String", "StringValue": trip_id}},
            )
            alert_delivered = True
            emit_metrics({"SnsPublishSuccess": 1}, dimensions={"Service": "fogmode-evaluator"})
            log_event(
                severity="INFO",
                service="fogmode-evaluator",
                operation="sns_publish",
                request_id=req_id,
                outcome="success",
                fields={
                    "tripId": trip_id,
                    "messageId": pub_res.get("MessageId") if isinstance(pub_res, dict) else None,
                    "why": why,
                },
            )
        except Exception as exc:
            err_code = (
                exc.response.get("Error", {}).get("Code", type(exc).__name__)
                if isinstance(exc, ClientError)
                else type(exc).__name__
            )
            emit_metrics({"SnsPublishFailure": 1}, dimensions={"Service": "fogmode-evaluator"})
            log_event(
                severity="ERROR",
                service="fogmode-evaluator",
                operation="sns_publish",
                request_id=req_id,
                outcome="failure",
                error_category="sns_error",
                fields={"msg": "sns_publish_failed", "tripId": trip_id, "errorCode": err_code},
            )
            # Release the claimed notification slot so failed deliveries do not consume the 6-alert cap.
            if prev_alert_snapshot is not None:
                rb_names = {f"#{k}": k for k in prev_alert_snapshot}
                rb_vals: Dict[str, Any] = {
                    **{f":{k}": v for k, v in prev_alert_snapshot.items()},
                    ":claimed_evt": alert_event_id,
                    ":claimed_cnt": new_alert_count,
                }
                try:
                    TRIPS.update_item(
                        Key={"tripId": trip_id},
                        UpdateExpression="SET " + ", ".join(f"#{k} = :{k}" for k in prev_alert_snapshot),
                        ConditionExpression="#lastAlertEventId = :claimed_evt AND #alertCount = :claimed_cnt",
                        ExpressionAttributeNames=rb_names,
                        ExpressionAttributeValues=_dec(rb_vals),
                    )
                    new_alert_count = prev_alert_count
                    log_event(
                        severity="INFO",
                        service="fogmode-evaluator",
                        operation="alert_slot_release",
                        request_id=req_id,
                        outcome="released",
                        fields={"tripId": trip_id, "restoredAlertCount": prev_alert_count},
                    )
                except Exception as rb_exc:
                    log_event(
                        severity="WARN",
                        service="fogmode-evaluator",
                        operation="alert_slot_release",
                        request_id=req_id,
                        outcome="skipped",
                        fields={"tripId": trip_id, "errType": type(rb_exc).__name__},
                    )

    if finished_sim:
        _stop_schedule(trip_id, request_id=req_id)
        if t.get("email"):
            rm_status = remove_trip_from_email_subscription(sns, TOPIC, str(t["email"]), trip_id)
            if rm_status == "error":
                emit_metrics({"SnsCleanupFailure": 1}, dimensions={"Service": "fogmode-evaluator"})

    eval_dur_ms = (time.monotonic() - start_mono) * 1000.0
    emit_metrics(
        {"EvaluationSuccess": 1, "EvaluationDuration": eval_dur_ms},
        dimensions={"Service": "fogmode-evaluator"},
        units={"EvaluationSuccess": "Count", "EvaluationDuration": "Milliseconds"},
    )
    log_event(
        severity="INFO",
        service="fogmode-evaluator",
        operation="evaluate_trip",
        request_id=req_id,
        outcome="success",
        duration_ms=eval_dur_ms,
        fields={
            "tripId": trip_id,
            "trigger": trigger,
            "nowMin": round(now_min, 1),
            "p": round(p, 3) if p is not None else None,
            "riskScore": round(p, 3) if p is not None else None,
            "state": state,
            "uncertaintyLevel": uncertainty_level,
            "confidence": confidence,
            "weatherIsPartial": weather_is_partial,
            "staleMin": round(stale_combined, 1) if stale_combined is not None else None,
            "staleMinLeg1": round(assessment.stale_min_leg1, 1) if assessment.stale_min_leg1 is not None else None,
            "staleMinLeg2": round(assessment.stale_min_leg2, 1) if assessment.stale_min_leg2 is not None else None,
            "alert": alert,
            "alertDelivered": alert_delivered,
            "why": why,
            "fog": fog_level,
            "snapshotWritten": snapshot_written,
        },
    )
    return {
        "tripId": trip_id,
        "nowMin": now_min,
        "p": score_rounded,
        "riskScore": score_rounded,
        "isCalibratedProbability": assessment.is_calibrated_probability,
        "state": state,
        "uncertaintyLevel": uncertainty_level,
        "confidence": confidence,
        "weatherIsPartial": weather_is_partial,
        "disruptionReason": assessment.disruption_reason,
        "staleMin": round(stale_combined, 1) if stale_combined is not None else None,
        "alert": alert,
        "alertDelivered": alert_delivered,
        "alertCount": new_alert_count,
        "maxAlertsPerTrip": max_alerts_per_trip,
        **({"alertSuppressedReason": alert_suppressed_reason} if alert_suppressed_reason else {}),
        "why": why,
        "overallState": overall_state,
        "historicalContext": historical_ctx,
        "priorBlend": _prior_blend_from_assessment(assessment),
        "evaluatedAt": evaluated_at_iso,
        "missedConnectionLikely": bool(
            (overall_state if is_multi_leg else state) in ("CRITICAL", "DISRUPTED")
        ),
        "overallRiskScore": overall_risk_score,
        "overallRiskKind": overall_risk_kind,
        "modelVersion": MODEL_VERSION,
        "snapshotWritten": snapshot_written,
        "snapshotId": prospective_env["snapshotId"] if snapshot_written else None,
        "snapshotRetentionDays": prospective_env["retentionDays"],
        **({"snapshotSkippedReason": snapshot_skipped_reason} if snapshot_skipped_reason else {}),
        **({"platformChanges": new_platform_changes} if new_platform_changes else {}),
    }
