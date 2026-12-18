"""Prospective prediction snapshot builder, immutability hashing, and leakage guards (Phase 6D.5).

Pure Python, zero external dependencies. Imported by `evaluator.app` to record immutable,
timestamped prediction-time snapshots alongside the exact observations available when each
prediction was generated — without mutating risk formulas, fabricating missing inputs,
storing unnecessary PII, or allowing post-run outcome fields into prediction records.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from math import isfinite
from typing import Any, Dict, List, Mapping, Optional, Tuple

from common.fogmode_risk import MODEL_VERSION, STALE_THRESHOLD_MIN

IST = timezone(timedelta(hours=5, minutes=30), name="IST")

SNAPSHOT_SCHEMA_VERSION = "1.0.0"
DEFAULT_SNAPSHOT_RETENTION_DAYS = 180
MIN_SNAPSHOT_RETENTION_DAYS = 1
MAX_SNAPSHOT_RETENTION_DAYS = 3650
DEFAULT_SNAPSHOT_INTERVAL_MIN = 30.0
MIN_SNAPSHOT_INTERVAL_MIN = 0.0
MAX_SNAPSHOT_INTERVAL_MIN = 1440.0

FORBIDDEN_PII_FIELDS = frozenset({
    "email",
    "phone",
    "phoneNumber",
    "passengerName",
    "pnr",
    "token",
    "accessToken",
    "refreshToken",
    "idToken",
    "authorization",
    "password",
})

OUTCOME_FIELDS_FORBIDDEN_IN_SNAPSHOT = frozenset({
    "actualArrival",
    "actualDeparture",
    "actualMarginMin",
    "actualOutcome",
    "matchedOutcome",
    "outcomeMatchedAtUtc",
    "missed",
    "actual_arrival",
    "actual_departure",
    "arrival_delay_min_actual",
    "departure_delay_min_actual",
})


def _to_json_safe(obj: Any) -> Any:
    """Recursively normalize Decimals and tuples to deterministic JSON primitives."""
    if obj is None or isinstance(obj, (bool, str, int)):
        return obj
    if isinstance(obj, Decimal):
        f = float(obj)
        if not isfinite(f):
            raise ValueError(f"Non-finite Decimal in snapshot: {obj!r}")
        return int(f) if f.is_integer() else f
    if isinstance(obj, float):
        if not isfinite(obj):
            raise ValueError(f"Non-finite float in snapshot: {obj!r}")
        return int(obj) if obj.is_integer() else obj
    if isinstance(obj, Mapping):
        return {str(k): _to_json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_to_json_safe(v) for v in obj]
    return str(obj)


def _canonical_sha256(obj: Any) -> str:
    payload = json.dumps(_to_json_safe(obj), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _round_opt(val: Any, digits: int = 2) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if not isfinite(f):
        return None
    return round(f, digits)


def get_snapshot_retention_days(raw: Optional[str] = None) -> int:
    """Return validated snapshot retention period in days (default 180, range 1..3650)."""
    val = os.environ.get("SNAPSHOT_RETENTION_DAYS") if raw is None else raw
    if val is None or str(val).strip() == "":
        return DEFAULT_SNAPSHOT_RETENTION_DAYS
    try:
        days = int(str(val).strip())
    except (TypeError, ValueError):
        return DEFAULT_SNAPSHOT_RETENTION_DAYS
    if days < MIN_SNAPSHOT_RETENTION_DAYS or days > MAX_SNAPSHOT_RETENTION_DAYS:
        return DEFAULT_SNAPSHOT_RETENTION_DAYS
    return days


def get_snapshot_interval_min(raw: Optional[str] = None) -> float:
    """Return validated minimum interval (minutes) between identical scheduled snapshots."""
    val = os.environ.get("SNAPSHOT_INTERVAL_MIN") if raw is None else raw
    if val is None or str(val).strip() == "":
        return DEFAULT_SNAPSHOT_INTERVAL_MIN
    try:
        mins = float(str(val).strip())
    except (TypeError, ValueError):
        return DEFAULT_SNAPSHOT_INTERVAL_MIN
    if not isfinite(mins) or mins < MIN_SNAPSHOT_INTERVAL_MIN or mins > MAX_SNAPSHOT_INTERVAL_MIN:
        return DEFAULT_SNAPSHOT_INTERVAL_MIN
    return mins


def compute_snapshot_ttl(now_epoch: float, retention_days: Optional[int] = None) -> int:
    """Compute DynamoDB TTL epoch seconds (`now_epoch + retention_days * 86400`)."""
    if isinstance(now_epoch, bool) or not isfinite(float(now_epoch)):
        raise ValueError(f"now_epoch must be finite, got {now_epoch!r}")
    days = get_snapshot_retention_days() if retention_days is None else int(retention_days)
    if days < MIN_SNAPSHOT_RETENTION_DAYS or days > MAX_SNAPSHOT_RETENTION_DAYS:
        raise ValueError(f"retention_days must be in [{MIN_SNAPSHOT_RETENTION_DAYS}, {MAX_SNAPSHOT_RETENTION_DAYS}], got {days}")
    return int(now_epoch) + days * 86400


def hash_owner_id(user_id: Optional[str], salt: Optional[str] = None) -> Optional[str]:
    """Return a non-reversible SHA-256 digest of an opaque Cognito user ID (never raw email)."""
    if not user_id or not str(user_id).strip():
        return None
    s = os.environ.get("SNAPSHOT_OWNER_HASH_SALT", "") if salt is None else salt
    raw = f"{s}:{str(user_id).strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def classify_observation_data_class(
    raw_kind: Optional[str],
    has_value: bool,
    *,
    is_stale: bool = False,
    source: Optional[str] = None,
) -> str:
    """Explicitly classify an observation's provenance and availability.

    Returns one of: `live`, `estimated`, `simulated`, `stale`, `manual_preset`, `unavailable`.
    """
    src = str(source or "").strip().lower()
    if src == "manual-preset":
        return "manual_preset"
    if not has_value:
        return "unavailable"
    kind = str(raw_kind or "").strip().lower()
    if kind == "simulated" or src.startswith("simulator:"):
        return "simulated"
    if is_stale:
        return "stale"
    if kind in ("observed", "live"):
        return "live"
    if kind == "estimated":
        return "estimated"
    return "unavailable"


def compute_scheduled_ist(
    date_str: Optional[str],
    min_of_day: Optional[float],
) -> Tuple[Optional[str], Optional[int]]:
    """Convert `(YYYY-MM-DD, minutes_from_midnight)` in IST (+05:30) to `(iso_str, epoch_s)`."""
    if not date_str or min_of_day is None or isinstance(min_of_day, bool):
        return None, None
    try:
        m = float(min_of_day)
        if not isfinite(m):
            return None, None
        base = datetime.fromisoformat(str(date_str).strip()[:10]).replace(tzinfo=IST)
        dt = base + timedelta(minutes=m)
        return dt.isoformat(), int(dt.timestamp())
    except (TypeError, ValueError):
        return None, None


def _iso_utc(epoch: Optional[float]) -> Optional[str]:
    if epoch is None or isinstance(epoch, bool):
        return None
    try:
        f = float(epoch)
    except (TypeError, ValueError):
        return None
    if not isfinite(f):
        return None
    return datetime.fromtimestamp(f, tz=timezone.utc).isoformat()


def _resolve_observed_utc(
    raw_report: Optional[Mapping[str, Any]],
    last_report_t: Optional[float],
    origin_epoch: Optional[float],
) -> Optional[str]:
    if isinstance(raw_report, Mapping):
        lua = raw_report.get("last_updated_at")
        if isinstance(lua, str) and lua.strip():
            return lua.strip()
        if isinstance(lua, (int, float)) and not isinstance(lua, bool) and isfinite(float(lua)):
            return _iso_utc(float(lua))
    if last_report_t is not None and origin_epoch is not None:
        try:
            return _iso_utc(float(origin_epoch) + float(last_report_t) * 60.0)
        except (TypeError, ValueError):
            return None
    return None


def build_train_observation(
    *,
    train_no: str,
    service_date: Optional[str],
    station: str,
    role: str,
    raw_report: Optional[Mapping[str, Any]],
    leg_estimate: Any,
    now_min: float,
    origin_epoch: Optional[float],
    stale_threshold_min: float = STALE_THRESHOLD_MIN,
) -> Dict[str, Any]:
    """Capture the exact train observation available at prediction time. Never fabricates values."""
    tno = str(train_no or "").strip()  # preserve leading zeros!
    stn = str(station or "").strip().upper()
    source: Optional[str] = None
    raw_kind: Optional[str] = None
    last_t: Optional[float] = None
    delay_min: Optional[float] = None
    run_left_min: Optional[float] = None
    stale_min: Optional[float] = None
    op_status = "UNKNOWN"
    data_status = "MISSING"
    terminated_at: Optional[str] = None
    platform: Optional[str] = None

    if leg_estimate is not None:
        source = getattr(leg_estimate, "source", None)
        raw_kind = getattr(leg_estimate, "kind", None)
        last_t = getattr(leg_estimate, "last_report_t", None)
        delay_min = getattr(leg_estimate, "last_delay_min", None)
        run_left_min = getattr(leg_estimate, "run_left_min", None)
        stale_min = getattr(leg_estimate, "stale_min", None)
        op_status = str(getattr(leg_estimate, "operational_status", "UNKNOWN") or "UNKNOWN")
        data_status = str(getattr(leg_estimate, "data_status", "MISSING") or "MISSING")

    if isinstance(raw_report, Mapping):
        if source is None and raw_report.get("source") is not None:
            source = str(raw_report["source"])
        if raw_kind is None and raw_report.get("kind") is not None:
            raw_kind = str(raw_report["kind"])
        if last_t is None and raw_report.get("t_min") is not None:
            last_t = float(raw_report["t_min"])
        if delay_min is None and raw_report.get("delay_min") is not None:
            delay_min = float(raw_report["delay_min"])
        if run_left_min is None and raw_report.get("run_left_min") is not None:
            run_left_min = float(raw_report["run_left_min"])
        if raw_report.get("terminated_at") is not None:
            terminated_at = str(raw_report["terminated_at"]).strip().upper() or None
        if raw_report.get("platform") is not None and str(raw_report["platform"]).strip() != "":
            platform = str(raw_report["platform"]).strip()

    if stale_min is None and last_t is not None and isfinite(float(now_min)):
        stale_min = max(0.0, float(now_min) - float(last_t))

    has_value = (
        delay_min is not None
        or op_status in ("CANCELLED", "SHORT_TERMINATED")
        or raw_report is not None
    )
    is_stale = bool(stale_min is not None and float(stale_min) >= float(stale_threshold_min))
    data_class = classify_observation_data_class(raw_kind, has_value, is_stale=is_stale, source=source)

    # Record platform ONLY when actually present; mark whether it came from a verified live source.
    platform_verified_live = bool(
        platform is not None
        and str(raw_kind or "").strip().lower() in ("observed", "live")
        and not str(source or "").strip().lower().startswith("simulator:")
    )

    return {
        "trainNumber": tno,
        "trainRunId": f"{tno}#{service_date}" if (tno and service_date) else None,
        "serviceDate": str(service_date) if service_date else None,
        "station": stn,
        "role": role,
        "source": source or "none",
        "rawKind": raw_kind or "unavailable",
        "dataClass": data_class,
        "observedAtMin": _round_opt(last_t, 2),
        "observedAtUtc": _resolve_observed_utc(raw_report, last_t, origin_epoch),
        "freshnessMin": _round_opt(stale_min, 2),
        "isStale": is_stale,
        "operationalStatus": op_status,
        "dataStatus": data_status,
        "delayMin": _round_opt(delay_min, 2),
        "runLeftMin": _round_opt(run_left_min, 2),
        "platform": platform,
        "platformVerifiedLive": platform_verified_live,
        "terminatedAt": terminated_at,
    }


def build_weather_observation(
    *,
    weather: Optional[Mapping[str, Any]],
    use_live_weather: bool,
    fallback_fog: str,
    captured_at_utc: str,
    scope: str,
) -> Dict[str, Any]:
    """Capture the exact weather observation available at prediction time."""
    if not isinstance(weather, Mapping) or not weather:
        return {
            "scope": scope,
            "source": "manual-preset" if not use_live_weather else "unavailable",
            "dataClass": "manual_preset" if not use_live_weather else "unavailable",
            "observedAtUtc": captured_at_utc,
            "freshnessMin": 0.0 if not use_live_weather else None,
            "isStale": False,
            "isPartial": True,
            "fogCategory": fallback_fog if not use_live_weather else None,
            "minVisibilityM": None,
            "routeSpecific": False,
            "stationsRequested": 0,
            "stationsMatched": 0,
            "coverageWarning": "weather_unavailable" if use_live_weather else None,
        }

    src = str(weather.get("source") or "unavailable")
    is_live = bool(use_live_weather and src == "open-meteo")
    if is_live:
        data_class = "live"
    elif src == "manual-preset" or not use_live_weather:
        data_class = "manual_preset"
    else:
        data_class = "unavailable"

    obs_utc = str(weather.get("fetchedAtUtc") or weather.get("observedAtUtc") or captured_at_utc)
    min_vis = _round_opt(weather.get("minVisibilityM"), 1) if is_live else None
    return {
        "scope": scope,
        "source": src,
        "dataClass": data_class,
        "observedAtUtc": obs_utc,
        "freshnessMin": _round_opt(weather.get("freshnessMin"), 2) if weather.get("freshnessMin") is not None else 0.0,
        "isStale": bool(weather.get("isStale", False)),
        "isPartial": bool(weather.get("isPartial", False)),
        "fogCategory": str(weather.get("fogCategory") or fallback_fog),
        "minVisibilityM": min_vis,
        "routeSpecific": bool(weather.get("routeSpecific", False)),
        "stationsRequested": int(weather.get("stationsRequested") or 0),
        "stationsMatched": int(weather.get("stationsMatched") or 0),
        "coverageWarning": weather.get("coverageWarning"),
    }


def build_transfer_prediction(
    *,
    transfer_index: int,
    from_leg: Mapping[str, Any],
    to_leg: Mapping[str, Any],
    station: str,
    dest_stn: Optional[str],
    gap_min: Optional[float],
    mct_min: Optional[float],
    arr_min_of_day: Optional[float],
    dep_min_of_day: Optional[float],
    assessment: Any,
    state: str,
    risk_score: Optional[float],
    risk_score_range: Optional[List[float]],
    uncertainty_level: str,
    confidence: str,
    now_epoch: float,
    now_min: float,
    origin_epoch: Optional[float],
    weather_in: Optional[Mapping[str, Any]],
    weather_out: Optional[Mapping[str, Any]],
    rep_in: Optional[Mapping[str, Any]],
    rep_out: Optional[Mapping[str, Any]],
    use_live_weather: bool,
    fallback_fog: str,
) -> Dict[str, Any]:
    """Build a complete, leak-free transfer-level prediction and observation block."""
    captured_utc = _iso_utc(now_epoch) or datetime.now(timezone.utc).isoformat()
    in_date = str(from_leg.get("date") or "") or None
    out_date = str(to_leg.get("date") or in_date or "") or None

    # Handle cross-midnight transfer where dep_min_of_day < arr_min_of_day and out_date == in_date
    sched_arr_iso, sched_arr_ep = compute_scheduled_ist(in_date, arr_min_of_day)
    eff_out_date = out_date
    if (
        in_date
        and out_date == in_date
        and arr_min_of_day is not None
        and dep_min_of_day is not None
        and float(dep_min_of_day) < float(arr_min_of_day)
    ):
        try:
            eff_out_date = (datetime.fromisoformat(in_date[:10]) + timedelta(days=1)).strftime("%Y-%m-%d")
        except ValueError:
            eff_out_date = out_date
    sched_dep_iso, sched_dep_ep = compute_scheduled_ist(eff_out_date, dep_min_of_day)

    lead_arr = _round_opt((sched_arr_ep - now_epoch) / 60.0, 2) if sched_arr_ep is not None else None
    lead_dep = _round_opt((sched_dep_ep - now_epoch) / 60.0, 2) if sched_dep_ep is not None else None
    planned_buf = _round_opt(float(gap_min) - float(mct_min), 2) if (gap_min is not None and mct_min is not None) else None

    leg1_est = getattr(assessment, "leg1", None) if assessment is not None else None
    leg2_est = getattr(assessment, "leg2", None) if assessment is not None else None

    obs_in = build_train_observation(
        train_no=str(from_leg.get("train") or ""),
        service_date=in_date,
        station=station,
        role="arrival",
        raw_report=rep_in,
        leg_estimate=leg1_est,
        now_min=now_min,
        origin_epoch=origin_epoch,
    )
    obs_out = build_train_observation(
        train_no=str(to_leg.get("train") or ""),
        service_date=eff_out_date,
        station=station,
        role="departure",
        raw_report=rep_out,
        leg_estimate=leg2_est,
        now_min=now_min,
        origin_epoch=origin_epoch,
    )
    obs_w_in = build_weather_observation(
        weather=weather_in,
        use_live_weather=use_live_weather,
        fallback_fog=fallback_fog,
        captured_at_utc=captured_utc,
        scope="inbound",
    )
    obs_w_out = build_weather_observation(
        weather=weather_out,
        use_live_weather=use_live_weather,
        fallback_fog=fallback_fog,
        captured_at_utc=captured_utc,
        scope="outbound",
    )

    return {
        "transferIndex": int(transfer_index),
        "station": str(station or "").strip().upper(),
        "destStation": str(dest_stn).strip().upper() if dest_stn else None,
        "inboundTrainRunId": obs_in["trainRunId"],
        "outboundTrainRunId": obs_out["trainRunId"],
        "scheduledArrivalIst": sched_arr_iso,
        "scheduledDepartureIst": sched_dep_iso,
        "scheduledArrivalEpoch": sched_arr_ep,
        "scheduledDepartureEpoch": sched_dep_ep,
        "leadTimeToArrivalMin": lead_arr,
        "leadTimeToDepartureMin": lead_dep,
        "gapMin": _round_opt(gap_min, 2),
        "mctMin": _round_opt(mct_min, 2),
        "plannedBufferMin": planned_buf,
        "prediction": {
            "state": str(state),
            "riskScore": _round_opt(risk_score, 4),
            "riskScoreRange": [_round_opt(risk_score_range[0], 4), _round_opt(risk_score_range[1], 4)]
            if isinstance(risk_score_range, (list, tuple)) and len(risk_score_range) == 2
            else None,
            "isCalibratedProbability": False,
            "predictedDelayInboundMin": _round_opt(getattr(leg1_est, "mu", None), 2) if leg1_est is not None else None,
            "predictedSigmaInboundMin": _round_opt(getattr(leg1_est, "sigma", None), 2) if leg1_est is not None else None,
            "predictedDelayOutboundMin": _round_opt(getattr(leg2_est, "mu", None), 2) if leg2_est is not None else None,
            "predictedSigmaOutboundMin": _round_opt(getattr(leg2_est, "sigma", None), 2) if leg2_est is not None else None,
            "uncertaintyLevel": str(uncertainty_level),
            "confidence": str(confidence),
            "disrupted": bool(getattr(assessment, "disrupted", False)) if assessment is not None else False,
            "disruptionReason": getattr(assessment, "disruption_reason", None) if assessment is not None else None,
            "dataSufficient": bool(getattr(assessment, "data_sufficient", False)) if assessment is not None else False,
            "conditionalOnLeg2Schedule": bool(getattr(assessment, "conditional_on_leg2_schedule", False)) if assessment is not None else False,
        },
        "observations": {
            "inboundTrain": obs_in,
            "outboundTrain": obs_out,
            "inboundWeather": obs_w_in,
            "outboundWeather": obs_w_out,
        },
    }


def assert_snapshot_no_pii_or_leakage(obj: Any, path: str = "") -> None:
    """Recursively reject PII keys and post-run outcome keys inside a prediction snapshot."""
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            ks = str(k)
            full = f"{path}.{ks}" if path else ks
            if ks in FORBIDDEN_PII_FIELDS:
                raise ValueError(f"PII field forbidden in prediction snapshot: {full}")
            if ks in OUTCOME_FIELDS_FORBIDDEN_IN_SNAPSHOT:
                raise ValueError(f"Post-run outcome field forbidden in prediction snapshot: {full}")
            assert_snapshot_no_pii_or_leakage(v, full)
    elif isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            assert_snapshot_no_pii_or_leakage(item, f"{path}[{idx}]")


def _dedup_projection(transfers: List[Dict[str, Any]], overall_state: str, overall_risk_score: Optional[float], provider: str, model_version: str) -> Dict[str, Any]:
    """Extract substantive prediction + observation fields excluding wall-clock freshness/lead-time."""
    proj_transfers = []
    for tr in transfers:
        pred = tr.get("prediction") or {}
        obs = tr.get("observations") or {}
        obs_in = obs.get("inboundTrain") or {}
        obs_out = obs.get("outboundTrain") or {}
        w_in = obs.get("inboundWeather") or {}
        w_out = obs.get("outboundWeather") or {}
        proj_transfers.append({
            "idx": tr.get("transferIndex"),
            "station": tr.get("station"),
            "inRun": tr.get("inboundTrainRunId"),
            "outRun": tr.get("outboundTrainRunId"),
            "pred": pred,
            "inObs": {k: obs_in.get(k) for k in ("source", "rawKind", "observedAtMin", "observedAtUtc", "operationalStatus", "dataStatus", "delayMin", "runLeftMin", "platform", "terminatedAt")},
            "outObs": {k: obs_out.get(k) for k in ("source", "rawKind", "observedAtMin", "observedAtUtc", "operationalStatus", "dataStatus", "delayMin", "runLeftMin", "platform", "terminatedAt")},
            "wIn": {k: w_in.get(k) for k in ("source", "fogCategory", "minVisibilityM", "isPartial")},
            "wOut": {k: w_out.get(k) for k in ("source", "fogCategory", "minVisibilityM", "isPartial")},
        })
    return {
        "modelVersion": model_version,
        "provider": provider,
        "overallState": overall_state,
        "overallRiskScore": _round_opt(overall_risk_score, 4),
        "transfers": proj_transfers,
    }


def build_prediction_snapshot(
    *,
    trip: Mapping[str, Any],
    now_epoch: float,
    now_min: Optional[float],
    trigger: str,
    transfer_predictions: List[Dict[str, Any]],
    overall_state: str,
    overall_risk_score: Optional[float],
    model_version: str = MODEL_VERSION,
    retention_days: Optional[int] = None,
) -> Dict[str, Any]:
    """Build the immutable, content-hashed prospective prediction snapshot envelope."""
    if isinstance(now_epoch, bool) or not isfinite(float(now_epoch)):
        raise ValueError(f"now_epoch must be finite, got {now_epoch!r}")
    trip_id = str(trip.get("tripId") or "")
    provider = str(trip.get("provider") or "sim").strip().lower()
    is_simulated = provider == "sim" or any(
        (tr.get("observations") or {}).get(side, {}).get("dataClass") == "simulated"
        for tr in transfer_predictions
        for side in ("inboundTrain", "outboundTrain")
    )
    has_live_or_est = any(
        (tr.get("observations") or {}).get(side, {}).get("dataClass") in ("live", "estimated", "stale")
        for tr in transfer_predictions
        for side in ("inboundTrain", "outboundTrain")
    )
    has_prediction = any(
        (tr.get("prediction") or {}).get("riskScore") is not None
        or (tr.get("prediction") or {}).get("disrupted")
        for tr in transfer_predictions
    )
    is_eligible = bool((not is_simulated) and has_live_or_est and has_prediction)

    eff_days = get_snapshot_retention_days() if retention_days is None else int(retention_days)
    ttl_epoch = compute_snapshot_ttl(now_epoch, retention_days=eff_days)
    predicted_utc = _iso_utc(now_epoch) or datetime.now(timezone.utc).isoformat()
    norm_trigger = str(trigger or "scheduled").strip().lower()
    if norm_trigger not in ("creation", "scheduled", "manual", "alert"):
        norm_trigger = "scheduled"

    t0 = transfer_predictions[0] if transfer_predictions else {}
    dedup_hash = _canonical_sha256(
        _dedup_projection(transfer_predictions, overall_state, overall_risk_score, provider, model_version)
    )

    body: Dict[str, Any] = {
        "schemaVersion": SNAPSHOT_SCHEMA_VERSION,
        "modelVersion": model_version,
        "recordKind": "PREDICTION_SNAPSHOT",
        "immutable": True,
        "trigger": norm_trigger,
        "tripId": trip_id,
        "ownerIdHash": hash_owner_id(trip.get("userId")),
        "provider": provider,
        "isSimulated": is_simulated,
        "isEligibleForValidation": is_eligible,
        "predictedAtUtc": predicted_utc,
        "predictedAtEpoch": int(now_epoch),
        "nowMin": _round_opt(now_min, 2),
        "scheduledDepartureIst": t0.get("scheduledDepartureIst"),
        "scheduledArrivalIst": t0.get("scheduledArrivalIst"),
        "leadTimeToDepartureMin": t0.get("leadTimeToDepartureMin"),
        "transferCount": len(transfer_predictions),
        "overallState": str(overall_state),
        "overallRiskScore": _round_opt(overall_risk_score, 4),
        "isCalibratedProbability": False,
        "riskScoreKind": "uncalibrated_heuristic_score",
        "transfers": transfer_predictions,
        "dedupHash": dedup_hash,
    }
    assert_snapshot_no_pii_or_leakage(body)
    content_hash = _canonical_sha256(body)
    body["contentSha256"] = content_hash
    body["snapshotId"] = f"{trip_id}#{int(now_epoch * 1000)}#{content_hash[:12]}"
    body["retentionDays"] = eff_days
    body["ttl"] = ttl_epoch
    return body


def verify_snapshot_integrity(snapshot: Mapping[str, Any]) -> bool:
    """Return True iff `contentSha256` matches the canonical digest of the snapshot body."""
    expected = snapshot.get("contentSha256")
    if not isinstance(expected, str) or len(expected) != 64:
        return False
    check = {
        k: v
        for k, v in snapshot.items()
        if k not in ("contentSha256", "snapshotId", "retentionDays", "ttl")
    }
    try:
        return _canonical_sha256(check) == expected
    except (TypeError, ValueError):
        return False


def should_capture_snapshot(
    *,
    trigger: str,
    alert: bool,
    now_epoch: float,
    last_snapshot_epoch: Optional[float],
    dedup_hash: str,
    last_dedup_hash: Optional[str],
    interval_min: Optional[float] = None,
) -> Tuple[bool, str]:
    """Decide whether to write a new immutable snapshot (prevents uncontrolled duplicates)."""
    if str(trigger or "").strip().lower() == "creation":
        return True, "creation"
    if alert:
        return True, "alert"
    if last_snapshot_epoch is None or last_dedup_hash is None:
        return True, "initial"
    if dedup_hash != last_dedup_hash:
        return True, "state_or_observation_changed"
    eff_interval = get_snapshot_interval_min() if interval_min is None else float(interval_min)
    elapsed_s = float(now_epoch) - float(last_snapshot_epoch)
    if elapsed_s >= eff_interval * 60.0:
        return True, "interval_elapsed"
    return False, "duplicate_within_interval"
