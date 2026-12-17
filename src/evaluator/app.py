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
    assess_connection,
    cautious_eta_delay,
    normalize_train_status,
    should_alert,
)
from common.messages import render_alert
from common.providers import get_provider
from common.recommend import recommend_services
from common.weather import get_corridor_fog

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


def _append_report(
    existing: List[Dict[str, Any]], rep: Dict[str, Any] | None
) -> Tuple[List[Dict[str, Any]], bool]:
    """Insert a report keeping chronological order; return `(items, out_of_order)`.

    `out_of_order` is True when `rep` arrives with a timestamp strictly earlier than
    the latest stored report (either inserted before an existing entry or updating a
    non-latest entry).
    """
    items = list(existing or [])
    if rep is None:
        return items, False
    rep_t = float(rep["t_min"])
    if not isfinite(rep_t):
        return items, False
    for idx, cur in enumerate(items):
        cur_t = float(cur["t_min"])
        if cur_t == rep_t:
            if rep.get("status") != cur.get("status") or rep.get("delay_min") != cur.get("delay_min"):
                items[idx] = rep
                return items[-10:], idx < len(items) - 1
            return items[-10:], False
        if cur_t > rep_t:
            items.insert(idx, rep)
            return items[-10:], True
    items.append(rep)
    return items[-10:], False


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

    raw1, ooo1 = _append_report(t.get("leg1Reports", []), rep1)
    raw2, ooo2 = _append_report(t.get("leg2Reports", []), rep2)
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

    # Route-aware weather (optional live Open-Meteo, or manual/simulator preset)
    weather = get_corridor_fog(
        t["transferStn"],
        fallback_fog=str(t.get("fog", "dense")),
        enable_live=bool(t.get("useLiveWeather", False)),
    )
    fog_level = weather["fogCategory"] if t.get("useLiveWeather") else str(t.get("fog", "dense"))

    trip_model = Trip(
        gap_min=float(t["gapMin"]),
        mct_min=float(t["mctMin"]),
        transfer_stn=str(t["transferStn"]),
        dest_stn=str(t["destStn"]) if t.get("destStn") else None,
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
        transfer_stn=str(t["transferStn"]),
        dest_stn=trip_model.dest_stn,
        leg1_out_of_order=ooo1,
        leg2_out_of_order=ooo2,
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

    primary_report = reports1[-1] if reports1 else reports2[-1]
    score_rounded = _round_opt(p, 4)
    score_range = (
        [round(assessment.risk_score_range[0], 4), round(assessment.risk_score_range[1], 4)]
        if assessment.risk_score_range is not None
        else None
    )
    model_components = {
        "sigmaModel": _round_opt(assessment.leg1.sigma_model, 4),
        "sigmaStale": _round_opt(assessment.leg1.sigma_stale, 4),
        "sigmaModelConn": _round_opt(assessment.leg2.sigma_model, 4),
        "sigmaStaleConn": _round_opt(assessment.leg2.sigma_stale, 4),
        "connSigmaModelUsed": _round_opt(assessment.conn_sigma_model_used, 4),
        "baseSd": _round_opt(assessment.base_sd, 4),
        "staleSd": _round_opt(assessment.stale_sd, 4),
        "shortfallMin": _round_opt(assessment.shortfall_min, 4),
        "mctSd": round(assessment.mct_sd, 4),
        "driftRate": _round_opt(assessment.leg1.drift_rate, 6),
        "driftRateConn": _round_opt(assessment.leg2.drift_rate, 6),
    }
    new_ver = int(t.get("version", 0)) + 1
    finished_sim = t.get("provider", "sim") == "sim" and now_min >= 240.0
    upd: Dict[str, Any] = {
        "state": state,
        "lastP": score_rounded,
        "riskScore": score_rounded,
        "riskScoreRange": score_range,
        "isCalibratedProbability": assessment.is_calibrated_probability,
        "riskScoreKind": assessment.risk_score_kind,
        "uncertaintyLevel": assessment.uncertainty_level,
        "confidence": assessment.confidence,
        "uncertaintyReasons": list(assessment.uncertainty_reasons),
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
        "weather": weather,
        "leg1Reports": raw1,
        "leg2Reports": raw2,
        "dataSource": primary_report.source,
        "dataKind": primary_report.kind,
        "updatedAt": int(now_epoch),
        "version": new_ver,
        **({"status": "ENDED"} if finished_sim else {}),
        **extra,
    }

    alert_event_id = f"{trip_id}#{state}#{new_ver}"
    if alert:
        upd.update(
            {
                "alertedState": state,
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
    leg1_delay_rounded = (
        round(reports1[-1].delay_min, 1)
        if reports1 and reports1[-1].delay_min is not None
        else None
    )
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
                "uncertaintyLevel": assessment.uncertainty_level,
                "confidence": assessment.confidence,
                "uncertaintyReasons": list(assessment.uncertainty_reasons),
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
                "source": primary_report.source,
                "kind": primary_report.kind,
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
            state,
            p,
            why,
            mu1,
            stale_combined,
            opts,
            mu_conn=mu2,
            visibility_m=weather.get("minVisibilityM"),
            disruption_reason=assessment.disruption_reason,
            conditional_on_leg2_schedule=assessment.conditional_on_leg2_schedule,
            uncertainty_level=assessment.uncertainty_level,
            status_unknown=status_unknown,
            recommendation_note=recommendation_note,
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

    # Structured CloudWatch log (and EMF-ready fields)
    print(
        json.dumps(
            {
                "tripId": trip_id,
                "nowMin": round(now_min, 1),
                "p": round(p, 3) if p is not None else None,
                "riskScore": round(p, 3) if p is not None else None,
                "state": state,
                "uncertaintyLevel": assessment.uncertainty_level,
                "confidence": assessment.confidence,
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
        "uncertaintyLevel": assessment.uncertainty_level,
        "confidence": assessment.confidence,
        "disruptionReason": assessment.disruption_reason,
        "staleMin": round(stale_combined, 1) if stale_combined is not None else None,
        "alert": alert,
        "alertDelivered": alert_delivered,
        "why": why,
    }
