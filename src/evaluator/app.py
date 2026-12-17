"""Evaluator Lambda — periodic two-train connection risk evaluation & claim-before-send alerting."""
from __future__ import annotations

import json
import os
import time
from decimal import Decimal
from typing import Any, Dict, List

import boto3
from botocore.exceptions import ClientError

from common.fogmode_risk import (
    Report,
    Trip,
    cautious_eta_delay,
    estimate_train_delay,
    next_state,
    p_miss,
    should_alert,
)
from common.messages import render_alert
from common.providers import get_provider
from common.recommend import next_services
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
        return Decimal(str(obj))
    if isinstance(obj, dict):
        return {k: _dec(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_dec(v) for v in obj]
    return obj


def _fl(val: Any, default: float | None = None) -> float | None:
    if val is None:
        return default
    return float(val)


def _append_report(existing: List[Dict[str, Any]], rep: Dict[str, Any] | None) -> List[Dict[str, Any]]:
    items = list(existing or [])
    if rep is None:
        return items
    if not items or float(items[-1]["t_min"]) < float(rep["t_min"]):
        items.append(rep)
    return items[-10:]


def _to_reports(raw: List[Dict[str, Any]]) -> List[Report]:
    return [
        Report(
            t_min=float(r["t_min"]),
            delay_min=float(r["delay_min"]),
            run_left_min=float(r["run_left_min"]),
            source=str(r.get("source", "simulator")),
            kind=str(r.get("kind", "simulated")),
        )
        for r in raw
    ]


def _stop_schedule(trip_id: str) -> None:
    try:
        scheduler.delete_schedule(Name=f"fog-{trip_id}", GroupName="default")
    except ClientError:
        pass


def handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    trip_id = event["tripId"]
    t = TRIPS.get_item(Key={"tripId": trip_id}).get("Item")
    if not t or t.get("status") != "ACTIVE":
        _stop_schedule(trip_id)
        return {"tripId": trip_id, "stopped": True}

    prov = get_provider(t)
    now_epoch = time.time()
    now_min, extra = prov.clock(t, now_epoch)

    rep1 = prov.fetch(t["leg1"]["train"], t["leg1"]["date"], t["transferStn"], now_min, t, leg="leg1")
    rep2 = prov.fetch(t["leg2"]["train"], t["leg1"]["date"], t["transferStn"], now_min, t, leg="leg2")

    raw1 = _append_report(t.get("leg1Reports", []), rep1)
    raw2 = _append_report(t.get("leg2Reports", []), rep2)
    reports1 = _to_reports(raw1)
    reports2 = _to_reports(raw2)

    if not reports1:
        return {"tripId": trip_id, "noData": True}

    # Route-aware weather (optional live Open-Meteo, or manual/simulator preset)
    weather = get_corridor_fog(
        t["transferStn"],
        fallback_fog=str(t.get("fog", "dense")),
        enable_live=bool(t.get("useLiveWeather", False)),
    )
    fog_level = weather["fogCategory"] if t.get("useLiveWeather") else str(t.get("fog", "dense"))

    trip_model = Trip(gap_min=float(t["gapMin"]), mct_min=float(t["mctMin"]))
    mu1, sd1, stale1 = estimate_train_delay(now_min, reports1, fog=fog_level)

    if reports2:
        mu2, sd2, _ = estimate_train_delay(now_min, reports2, fog=fog_level)
    else:
        mu2, sd2 = None, 0.0

    p = p_miss(trip_model, mu1, sd1, mu_conn=mu2, sigma_conn=sd2)
    prev_seen = float(t.get("lastSeenMin", -1))
    fresh = reports1[-1].t_min > prev_seen
    state = next_state(str(t.get("state", "SAFE")), p, fresh=fresh)
    eta_left = max(0.0, reports1[-1].run_left_min - stale1)

    alert, why = should_alert(
        alerted_state=str(t.get("alertedState", "SAFE")),
        new_state=state,
        p=p,
        last_alert_p=_fl(t.get("lastAlertP")),
        now_min=now_min,
        last_alert_t=_fl(t.get("lastAlertMin")),
        stale_min=stale1,
        eta_left_min=eta_left,
    )

    new_ver = int(t.get("version", 0)) + 1
    finished_sim = t.get("provider", "sim") == "sim" and now_min >= 240.0
    upd: Dict[str, Any] = {
        "state": state,
        "lastP": round(p, 4),
        "lastSeenMin": reports1[-1].t_min,
        "staleMin": round(stale1, 1),
        "mu": round(mu1, 2),
        "sigma": round(sd1, 2),
        "muConn": round(mu2, 2) if mu2 is not None else 0.0,
        "sigmaConn": round(sd2, 2),
        "effectiveFog": fog_level,
        "weather": weather,
        "leg1Reports": raw1,
        "leg2Reports": raw2,
        "dataSource": reports1[-1].source,
        "dataKind": reports1[-1].kind,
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
                "lastAlertP": round(p, 4),
                "lastAlertMin": now_min,
                "lastAlertWhy": why,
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
    SNAPS.put_item(
        Item=_dec(
            {
                "tripId": trip_id,
                "ts": int(now_epoch * 1000),
                "nowMin": round(now_min, 1),
                "delayMin": round(reports1[-1].delay_min, 1),
                "mu": round(mu1, 1),
                "sigma": round(sd1, 1),
                "muConn": round(mu2, 1) if mu2 is not None else 0.0,
                "p": round(p, 4),
                "state": state,
                "staleMin": round(stale1, 1),
                "alert": alert,
                "why": why,
                "source": reports1[-1].source,
                "kind": reports1[-1].kind,
                "ttl": int(now_epoch) + 3 * 86400,
            }
        )
    )

    alert_delivered = False
    if alert:
        cautious_arr = float(t["arrMinOfDay"]) + cautious_eta_delay(mu1, sd1)
        opts = next_services(
            TIMETABLE,
            t["transferStn"],
            cautious_arr,
            float(t["mctMin"]),
            exclude_train=t["leg2"]["train"],
        )
        subject, body = render_alert(
            t,
            state,
            p,
            why,
            mu1,
            stale1,
            opts,
            mu_conn=mu2,
            visibility_m=weather.get("minVisibilityM"),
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
                "p": round(p, 3),
                "state": state,
                "staleMin": round(stale1, 1),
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
        "p": round(p, 4),
        "state": state,
        "alert": alert,
        "alertDelivered": alert_delivered,
        "why": why,
    }
