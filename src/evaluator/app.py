"""Evaluator Lambda — periodic two-train connection risk evaluation & claim-before-send alerting."""
from __future__ import annotations

import json
import os
import time
from datetime import date, timedelta
from decimal import Decimal
from math import isfinite
from typing import Any, Dict, List, Tuple

import boto3
from botocore.exceptions import ClientError

from common.fogmode_risk import (
    DataStatus,
    Report,
    TrainStatus,
    Trip,
    _rep_tie_key,
    _validate_rho,
    assess_connection,
    cautious_eta_delay,
    is_leg2_short_terminated_disrupting,
    is_short_terminated_before_transfer,
    normalize_train_status,
    should_alert,
)
from common.messages import render_alert
from common.providers import get_provider
from common.recommend import recommend_services
from common.sns_filters import remove_trip_from_email_subscription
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


def _stop_schedule(trip_id: str) -> None:
    try:
        scheduler.delete_schedule(Name=f"fog-{trip_id}", GroupName="default")
    except ClientError:
        pass


def _round_opt(val: float | None, digits: int) -> float | None:
    return round(val, digits) if val is not None else None


def handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    trip_id = event["tripId"]
    t = TRIPS.get_item(Key={"tripId": trip_id}).get("Item")
    if not t or t.get("status") != "ACTIVE":
        _stop_schedule(trip_id)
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
            raise
        return {"tripId": trip_id, "noData": True, "state": safe_state}

    if not reports1 and not reports2:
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
    )

    if not reports1 and not assessment.disrupted:
        return _persist_no_data()

    p = assessment.risk_score
    state = assessment.state
    mu1, sd1 = assessment.leg1.mu, assessment.leg1.sigma
    mu2, sd2 = assessment.leg2.mu, assessment.leg2.sigma
    stale_combined = assessment.stale_min
    eta_left = assessment.eta_left_min
    status_unknown = (
        assessment.leg1.data_status == DataStatus.UNKNOWN_STATUS.value
        or assessment.leg2.data_status == DataStatus.UNKNOWN_STATUS.value
    )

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
    )

    primary_est = assessment.leg1 if assessment.leg1.source is not None else assessment.leg2
    fallback_rep = reports1[-1] if reports1 else reports2[-1]
    data_source = primary_est.source or fallback_rep.source
    data_kind = primary_est.kind or fallback_rep.kind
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
        "dataSource": data_source,
        "dataKind": data_kind,
        "updatedAt": int(now_epoch),
        "version": new_ver,
        **({"status": "ENDED"} if finished_sim else {}),
        **extra,
    }

    alert_event_id = f"{trip_id}#{state}#{new_ver}"
    alert_render_state = state
    if alert:
        prev_alerted = str(t.get("alertedState", "UNKNOWN"))
        # If R7 fired an UNKNOWN advisory while state is WATCH/AT_RISK outside the horizon,
        # record alertedState as UNKNOWN (not WATCH/AT_RISK) so a later escalation inside the
        # horizon still triggers R1, while repeated UNKNOWN advisories remain throttled.
        if (
            why == "train operational status unknown - verify live"
            and state in ("WATCH", "AT_RISK")
            and prev_alerted in ("SAFE", "UNKNOWN")
        ):
            alert_render_state = "UNKNOWN"
        upd.update(
            {
                "alertedState": alert_render_state,
                "lastAlertP": score_rounded,
                "lastAlertMin": now_min,
                "lastAlertWhy": why,
                "lastAlertDisruptionReason": assessment.disruption_reason if state == "DISRUPTED" else None,
                "lastAlertEventId": alert_event_id,
            }
        )

    # CLAIM-BEFORE-SEND: commit state with optimistic locking BEFORE publishing SNS
    try:
        TRIPS.update_item(
            Key={"tripId": trip_id},
            UpdateExpression="SET " + ", ".join(f"#{k} = :{k}" for k in upd),
            ConditionExpression="#version = :expected",
            ExpressionAttributeNames={f"#{k}": k for k in upd},
            ExpressionAttributeValues=_dec(
                {**{f":{k}": v for k, v in upd.items()}, ":expected": int(t.get("version", 0))}
            ),
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return {"tripId": trip_id, "conflict": True}
        raise

    # Persist evaluation snapshot for chart & history (3-day TTL)
    leg1_delay_rounded = _round_opt(assessment.leg1.last_delay_min, 1)
    SNAPS.put_item(
        Item=_dec(
            {
                "tripId": trip_id,
                "ts": int(now_epoch * 1000),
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
                "disruptionReason": assessment.disruption_reason,
                "state": state,
                "staleMin": round(stale_combined, 1) if stale_combined is not None else None,
                "staleMinLeg1": round(assessment.stale_min_leg1, 1) if assessment.stale_min_leg1 is not None else None,
                "staleMinLeg2": round(assessment.stale_min_leg2, 1) if assessment.stale_min_leg2 is not None else None,
                "alert": alert,
                "why": why,
                "source": data_source,
                "kind": data_kind,
                "ttl": int(now_epoch) + 3 * 86400,
            }
        )
    )

    alert_delivered = False
    if alert:
        leg1_reaches_transfer = assessment.leg1.operational_status not in (
            TrainStatus.CANCELLED.value,
            TrainStatus.SHORT_TERMINATED.value,
        ) or assessment.leg1.data_status != DataStatus.DISRUPTED.value
        recommendation_note = None
        if leg1_reaches_transfer and mu1 is not None and sd1 is not None:
            cautious_arr = float(t["arrMinOfDay"]) + cautious_eta_delay(mu1, sd1)
            rec = recommend_services(
                TIMETABLE,
                t["transferStn"],
                cautious_arr,
                float(t["mctMin"]),
                destination=str(t["destStn"]) if t.get("destStn") else None,
                exclude_train=t["leg2"]["train"],
                base_date=leg1_date,
                feeder_eta_uncertain=assessment.uncertainty_level in ("HIGH", "INSUFFICIENT_DATA"),
            )
            opts = rec.options
            recommendation_note = rec.explanation
        else:
            opts = []
            if not leg1_reaches_transfer:
                recommendation_note = (
                    f"Feeder train {t['leg1']['train']} is disrupted and may not reach {t['transferStn']}; "
                    "onward backup options are withheld."
                )
        subject, body = render_alert(
            t,
            alert_render_state,
            p,
            why,
            mu1,
            stale_combined,
            opts,
            mu_conn=mu2,
            visibility_m=weather.get("minVisibilityM"),
            disruption_reason=assessment.disruption_reason,
            conditional_on_leg2_schedule=assessment.conditional_on_leg2_schedule,
            uncertainty_level=uncertainty_level,
            status_unknown=status_unknown,
            recommendation_note=recommendation_note,
            weather_warning=weather_warning,
            weather_is_partial=weather_is_partial,
        )
        try:
            sns.publish(
                TopicArn=TOPIC,
                Subject=subject[:100],
                Message=body,
                MessageAttributes={"tripId": {"DataType": "String", "StringValue": trip_id}},
            )
            alert_delivered = True
        except ClientError as exc:
            print(json.dumps({"level": "ERROR", "msg": "sns_publish_failed", "tripId": trip_id, "err": str(exc)}))

    if finished_sim:
        _stop_schedule(trip_id)
        if t.get("email"):
            remove_trip_from_email_subscription(sns, TOPIC, str(t["email"]), trip_id)

    # Structured CloudWatch log (and EMF-ready fields)
    print(
        json.dumps(
            {
                "tripId": trip_id,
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
            }
        )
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
        "why": why,
    }
