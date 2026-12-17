"""TripApi Lambda — REST API for creating, inspecting, updating, ticking, and stopping trips."""
from __future__ import annotations

import json
import os
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from math import isfinite
from pathlib import Path
from typing import Any, Dict

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from common.explainer import explain_trip
from common.fogmode_risk import (
    ConfidenceLevel,
    DataStatus,
    PROFILE_MULTIPLIERS,
    TrainStatus,
    UncertaintyLevel,
    _validate_rho,
    cautious_eta_delay,
)
from common.providers import SCENARIO_DIR
from common.recommend import RecommendationResult, recommend_services
from common.weather import get_corridor_fog, load_stations

ddb = boto3.resource("dynamodb")
TRIPS = ddb.Table(os.environ["TRIPS_TABLE"])
SNAPS = ddb.Table(os.environ["SNAPSHOTS_TABLE"])
TIMETABLE = ddb.Table(os.environ["TIMETABLE_TABLE"])
sns = boto3.client("sns")
scheduler = boto3.client("scheduler")
lam = boto3.client("lambda")

EVALUATOR_ARN = os.environ["EVALUATOR_ARN"]
SCHEDULER_ROLE_ARN = os.environ["SCHEDULER_ROLE_ARN"]
ALERT_TOPIC_ARN = os.environ["ALERT_TOPIC_ARN"]
IST = timezone(timedelta(hours=5, minutes=30))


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


def _clean(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return int(obj) if obj % 1 == 0 else float(obj)
    if isinstance(obj, dict):
        return {k: _clean(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_clean(v) for v in obj]
    return obj


def _resp(status: int, body: Any) -> Dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(_clean(body)),
    }


def _parse_hhmm(val: str) -> int:
    """Accept 'HH:MM' or full ISO datetime string and return minutes after midnight."""
    if "T" in val:
        dt = datetime.fromisoformat(val)
        return dt.hour * 60 + dt.minute
    hh, mm = val.split(":")
    return int(hh) * 60 + int(mm)


def _create_trip(body: Dict[str, Any]) -> Dict[str, Any]:
    stations = load_stations()
    trip_id = uuid.uuid4().hex[:10]

    transfer_stn = str(body.get("transferStn", "CNB")).upper()
    dest_stn = str(body.get("destStn", "PRYJ")).upper()
    leg1 = body.get("leg1") or {}
    leg2 = body.get("leg2") or {}

    arr_min = _parse_hhmm(str(leg1.get("schedArr", "14:00")))
    dep_min = _parse_hhmm(str(leg2.get("schedDep", "14:45")))
    raw_gap = dep_min - arr_min
    crosses_midnight = raw_gap <= 0
    gap_min = raw_gap + 1440 if crosses_midnight else raw_gap
    if gap_min <= 0 or gap_min > 720:
        return _resp(400, {"error": "Leg 2 departure must be after Leg 1 arrival (within 12 hours)."})

    now_utc = datetime.now(timezone.utc)
    now_ist = now_utc.astimezone(IST)
    leg1_date_str = str(leg1.get("date") or now_ist.strftime("%Y-%m-%d"))
    try:
        leg1_date_obj = date.fromisoformat(leg1_date_str)
    except ValueError:
        return _resp(400, {"error": "leg1.date must be YYYY-MM-DD."})

    if leg2.get("date"):
        leg2_date_str = str(leg2["date"])
        try:
            date.fromisoformat(leg2_date_str)
        except ValueError:
            return _resp(400, {"error": "leg2.date must be YYYY-MM-DD."})
    else:
        leg2_date_str = (leg1_date_obj + timedelta(days=1)).isoformat() if crosses_midnight else leg1_date_str

    profile = str(body.get("profile", "normal")).lower()
    mult = PROFILE_MULTIPLIERS.get(profile, 1.0)
    base_mct = float(stations.get(transfer_stn, {}).get("mctMin", 20))
    mct_min = round(float(body.get("mctMin", base_mct * mult)), 1)

    fog = str(body.get("fog", "dense")).lower()
    provider = str(body.get("provider", "sim")).lower()
    scenario = str(body.get("scenario", "fog_patch"))
    email = str(body.get("email", "")).strip()
    use_live_weather = bool(body.get("useLiveWeather", False))
    delay_correlation = None
    if "delayCorrelation" in body and body["delayCorrelation"] is not None:
        try:
            delay_correlation = _validate_rho(body["delayCorrelation"])
        except ValueError:
            return _resp(400, {"error": "delayCorrelation must be a finite number in [-1, 1]."})

    leg1_item: Dict[str, Any] = {
        "train": str(leg1.get("train", "12424")),
        "date": leg1_date_str,
        "schedArr": str(leg1.get("schedArr", "14:00")),
    }
    if leg1.get("origin"):
        leg1_item["origin"] = str(leg1["origin"]).strip().upper()
    if isinstance(leg1.get("routeStations"), list) and leg1["routeStations"]:
        leg1_item["routeStations"] = [str(s).strip().upper() for s in leg1["routeStations"] if str(s).strip()]

    leg2_item: Dict[str, Any] = {
        "train": str(leg2.get("train", "12418")),
        "date": leg2_date_str,
        "schedDep": str(leg2.get("schedDep", "14:45")),
    }
    if leg2.get("origin"):
        leg2_item["origin"] = str(leg2["origin"]).strip().upper()
    if isinstance(leg2.get("routeStations"), list) and leg2["routeStations"]:
        leg2_item["routeStations"] = [str(s).strip().upper() for s in leg2["routeStations"] if str(s).strip()]
    if "originatesAtTransfer" in leg2:
        leg2_item["originatesAtTransfer"] = bool(leg2["originatesAtTransfer"])

    item = {
        "tripId": trip_id,
        "email": email,
        "leg1": leg1_item,
        "leg2": leg2_item,
        **({"delayCorrelation": delay_correlation} if delay_correlation is not None else {}),
        "crossesMidnight": crosses_midnight,
        "transferStn": transfer_stn,
        "destStn": dest_stn,
        "arrMinOfDay": arr_min,
        "depMinOfDay": dep_min,
        "gapMin": gap_min,
        "mctMin": mct_min,
        "profile": profile,
        "fog": fog,
        "effectiveFog": fog,
        "useLiveWeather": use_live_weather,
        "provider": provider,
        "scenario": scenario,
        "dropFeed": False,
        "dropFeedLeg2": False,
        "status": "ACTIVE",
        "state": "UNKNOWN",
        "alertedState": "UNKNOWN",
        "lastP": None,
        "riskScore": None,
        "riskScoreRange": None,
        "isCalibratedProbability": False,
        "riskScoreKind": "uncalibrated_heuristic_score",
        "uncertaintyLevel": UncertaintyLevel.INSUFFICIENT_DATA.value,
        "confidence": ConfidenceLevel.UNAVAILABLE.value,
        "uncertaintyReasons": [],
        "dataSufficient": False,
        "conditionalOnLeg2Schedule": False,
        "disrupted": False,
        "disruptionReason": None,
        "leg1Status": TrainStatus.UNKNOWN.value,
        "leg2Status": TrainStatus.UNKNOWN.value,
        "leg1DataStatus": DataStatus.MISSING.value,
        "leg2DataStatus": DataStatus.MISSING.value,
        "staleMin": None,
        "staleMinLeg1": None,
        "staleMinLeg2": None,
        "mu": None,
        "sigma": None,
        "muConn": None,
        "sigmaConn": None,
        "version": 0,
        "simNowMin": 0,
        "simStep": 10,
        "originEpoch": int(time.time()),
        "expiresAt": int((now_utc + timedelta(days=1)).timestamp()),
    }

    TRIPS.put_item(Item=_dec(item), ConditionExpression="attribute_not_exists(tripId)")

    # Create per-trip EventBridge Scheduler heartbeat (auto-deletes on completion)
    end_utc = now_utc + timedelta(hours=6)
    rate_expr = "rate(1 minute)" if provider == "sim" else "rate(5 minutes)"
    scheduler.create_schedule(
        Name=f"fog-{trip_id}",
        GroupName="default",
        ScheduleExpression=rate_expr,
        StartDate=now_utc,
        EndDate=end_utc,
        FlexibleTimeWindow={"Mode": "OFF"},
        ActionAfterCompletion="DELETE",
        Target={
            "Arn": EVALUATOR_ARN,
            "RoleArn": SCHEDULER_ROLE_ARN,
            "Input": json.dumps({"tripId": trip_id}),
            "RetryPolicy": {"MaximumRetryAttempts": 2},
        },
    )

    sub_status = "none"
    if email:
        sub_status = _ensure_email_subscription(email, trip_id)

    # Run initial evaluation immediately so the UI gets its first risk number right away
    first_eval = _invoke_evaluator(trip_id)
    return _resp(201, {"tripId": trip_id, "subscriptionStatus": sub_status, "initial": first_eval})


def _ensure_email_subscription(email: str, trip_id: str) -> str:
    """Subscribe email or append trip_id to an existing confirmed email subscription's FilterPolicy."""
    target = email.strip().lower()
    try:
        paginator = sns.get_paginator("list_subscriptions_by_topic")
        for page in paginator.paginate(TopicArn=ALERT_TOPIC_ARN):
            for sub in page.get("Subscriptions", []):
                if sub.get("Protocol") == "email" and sub.get("Endpoint", "").lower() == target:
                    arn = sub.get("SubscriptionArn", "")
                    if arn.startswith("arn:aws:sns:"):
                        attrs = sns.get_subscription_attributes(SubscriptionArn=arn).get("Attributes", {})
                        policy = json.loads(attrs.get("FilterPolicy") or "{}")
                        ids = list(policy.get("tripId", []))
                        if trip_id not in ids:
                            ids = (ids + [trip_id])[-20:]
                            sns.set_subscription_attributes(
                                SubscriptionArn=arn,
                                AttributeName="FilterPolicy",
                                AttributeValue=json.dumps({"tripId": ids}),
                            )
                        return "active"
                    return "pending_confirmation"
        sns.subscribe(
            TopicArn=ALERT_TOPIC_ARN,
            Protocol="email",
            Endpoint=email,
            Attributes={"FilterPolicy": json.dumps({"tripId": [trip_id]})},
        )
        return "pending_confirmation"
    except ClientError:
        return "error"


def _invoke_evaluator(trip_id: str) -> Dict[str, Any]:
    res = lam.invoke(
        FunctionName=EVALUATOR_ARN,
        InvocationType="RequestResponse",
        Payload=json.dumps({"tripId": trip_id}).encode("utf-8"),
    )
    payload = res["Payload"].read().decode("utf-8")
    return json.loads(payload) if payload else {}


def _lookup_recommendations(t: Dict[str, Any]) -> RecommendationResult:
    stn = str(t["transferStn"]).upper()
    dest = str(t["destStn"]).upper() if t.get("destStn") else None
    if t.get("leg1DataStatus") == DataStatus.DISRUPTED.value:
        return RecommendationResult(
            station=stn,
            destination=dest,
            coverageStatus="WITHHELD",
            emptyReason="feeder_train_disrupted",
            explanation=(
                f"Feeder train {t['leg1']['train']} is disrupted and may not reach {stn}; "
                "onward backup options from the transfer station are withheld."
            ),
            warnings=["Onward recommendations are withheld because the feeder train is disrupted."],
        )
    mu = t.get("mu")
    sd = t.get("sigma")
    if mu is None or sd is None:
        return RecommendationResult(
            station=stn,
            destination=dest,
            coverageStatus="WITHHELD",
            emptyReason="feeder_eta_unavailable",
            explanation=(
                f"Backup options from {stn} cannot be calculated because the feeder train arrival "
                "estimate is currently unavailable."
            ),
            warnings=["Feeder arrival ETA is unavailable."],
        )
    cautious_arr = float(t["arrMinOfDay"]) + cautious_eta_delay(float(mu), float(sd))
    uncertain = str(t.get("uncertaintyLevel", "")) in ("HIGH", "INSUFFICIENT_DATA")
    return recommend_services(
        TIMETABLE,
        stn,
        cautious_arr,
        float(t["mctMin"]),
        destination=dest,
        exclude_train=str(t["leg2"]["train"]),
        base_date=str(t["leg1"]["date"]) if t.get("leg1", {}).get("date") else None,
        feeder_eta_uncertain=uncertain,
    )


def _lookup_options(t: Dict[str, Any]) -> list:
    return _lookup_recommendations(t).options


def _get_trip(trip_id: str) -> Dict[str, Any]:
    t = TRIPS.get_item(Key={"tripId": trip_id}).get("Item")
    if not t:
        return _resp(404, {"error": "Trip not found"})

    snaps = SNAPS.query(
        KeyConditionExpression=Key("tripId").eq(trip_id),
        ScanIndexForward=True,
        Limit=50,
    ).get("Items", [])

    rec = _lookup_recommendations(t)
    alerts = [s for s in snaps if s.get("alert")]
    return _resp(
        200,
        {
            "trip": t,
            "snapshots": snaps,
            "alerts": alerts,
            "options": rec.options,
            "recommendations": rec.to_dict(),
        },
    )


def _explain_trip_route(trip_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    t = TRIPS.get_item(Key={"tripId": trip_id}).get("Item")
    if not t:
        return _resp(404, {"error": "Trip not found"})
    rec = _lookup_recommendations(t)
    question = str(body.get("question", ""))
    return _resp(200, explain_trip(_clean(t), rec.options, question=question, recommendations=rec.to_dict()))


def _patch_trip(trip_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    allowed = {
        k: body[k]
        for k in ("fog", "dropFeed", "dropFeedLeg2", "useLiveWeather", "scenario")
        if k in body
    }
    if not allowed:
        return _resp(400, {"error": "No updatable fields provided"})
    TRIPS.update_item(
        Key={"tripId": trip_id},
        UpdateExpression="SET " + ", ".join(f"#{k} = :{k}" for k in allowed),
        ExpressionAttributeNames={f"#{k}": k for k in allowed},
        ExpressionAttributeValues=_dec({f":{k}": v for k, v in allowed.items()}),
    )
    return _resp(200, {"tripId": trip_id, "updated": allowed})


def _delete_trip(trip_id: str) -> Dict[str, Any]:
    TRIPS.update_item(
        Key={"tripId": trip_id},
        UpdateExpression="SET #s = :ended",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":ended": "ENDED"},
    )
    try:
        scheduler.delete_schedule(Name=f"fog-{trip_id}", GroupName="default")
    except ClientError:
        pass
    return _resp(200, {"tripId": trip_id, "status": "ENDED"})


def _list_scenarios() -> Dict[str, Any]:
    items = []
    for p in sorted(SCENARIO_DIR.glob("*.json")):
        with p.open("r", encoding="utf-8") as fh:
            d = json.load(fh)
        items.append({"name": d["name"], "title": d.get("title", d["name"]), "description": d.get("description", "")})
    return _resp(200, {"scenarios": items, "stations": load_stations()})


def handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    method = event.get("requestContext", {}).get("http", {}).get("method", "GET")
    path = event.get("rawPath", "/")
    path_params = event.get("pathParameters") or {}
    body = json.loads(event.get("body") or "{}") if event.get("body") else {}

    if method == "GET" and path == "/health":
        return _resp(200, {"ok": True, "service": "fogmode"})
    if method == "GET" and path == "/scenarios":
        return _list_scenarios()
    if method == "GET" and path.startswith("/weather/"):
        stn = path_params.get("station", "CNB").upper()
        return _resp(200, get_corridor_fog(stn, enable_live=True))
    if method == "POST" and path == "/trips":
        return _create_trip(body)
    if method == "GET" and "id" in path_params and not path.endswith("/tick"):
        return _get_trip(path_params["id"])
    if method == "PATCH" and "id" in path_params:
        return _patch_trip(path_params["id"], body)
    if method == "DELETE" and "id" in path_params:
        return _delete_trip(path_params["id"])
    if method == "POST" and "id" in path_params and path.endswith("/tick"):
        res = _invoke_evaluator(path_params["id"])
        return _resp(200, res)
    if method == "POST" and "id" in path_params and path.endswith("/explain"):
        return _explain_trip_route(path_params["id"], body)

    return _resp(404, {"error": f"Unknown route {method} {path}"})
