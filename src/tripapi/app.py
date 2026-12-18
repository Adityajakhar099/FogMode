"""TripApi Lambda — REST API for creating, inspecting, updating, ticking, and stopping trips."""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from math import isfinite
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from common.explainer import explain_trip
from common.fogmode_risk import (
    ConfidenceLevel,
    DataStatus,
    FOG_PRESETS,
    PROFILE_MULTIPLIERS,
    TrainStatus,
    UncertaintyLevel,
    _validate_rho,
    cautious_eta_delay,
)
from common.providers import SCENARIO_DIR
from common.recommend import RecommendationResult, recommend_services
from common.sns_filters import ensure_email_subscription, remove_trip_from_email_subscription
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
MAX_SNAPSHOTS = 200
MAX_SNAPSHOT_PAGES = 10
USER_ID_INDEX = "UserIdIndex"
RATE_LIMIT_PREFIX = "RATELIMIT#"
MAX_USER_TRIP_PAGES = 10
MAX_RAILRADAR_REQ_PER_MIN = 20
_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_SCENARIO_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_TRAIN_NO_RE = re.compile(r"^[A-Za-z0-9]{3,10}$")
_STATION_RE = re.compile(r"^[A-Z0-9]{2,10}$")
cognito_idp = boto3.client("cognito-idp")


def _auth_required() -> bool:
    return os.environ.get("AUTH_REQUIRED", "true").strip().lower() != "false"


def _max_active_trips_per_user() -> int:
    try:
        return max(1, int(os.environ.get("MAX_ACTIVE_TRIPS_PER_USER", "5")))
    except ValueError:
        return 5


def _max_sns_trips_per_email() -> int:
    try:
        return max(1, int(os.environ.get("MAX_SNS_TRIPS_PER_EMAIL", "5")))
    except ValueError:
        return 5


def _get_auth_user(event: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
    """Extract `(user_id, email)` from API Gateway HTTP API Cognito JWT authorizer claims."""
    claims = (
        (event.get("requestContext") or {})
        .get("authorizer", {})
        .get("jwt", {})
        .get("claims")
    )
    if not isinstance(claims, dict):
        return None, None
    sub = str(claims.get("sub") or "").strip() or None
    email = str(claims.get("email") or "").strip().lower() or None
    return sub, email


def _extract_bearer_token(event: Dict[str, Any]) -> Optional[str]:
    headers = event.get("headers") or {}
    if not isinstance(headers, dict):
        return None
    for k, v in headers.items():
        if str(k).lower() == "authorization" and isinstance(v, str):
            val = v.strip()
            if val.lower().startswith("bearer "):
                tok = val[7:].strip()
                return tok or None
    return None


def _resolve_cognito_verified_email(access_token: Optional[str]) -> Optional[str]:
    """Look up verified account email via Cognito GetUser when access token lacks `email` claim."""
    if not access_token:
        return None
    try:
        res = cognito_idp.get_user(AccessToken=access_token)
    except (ClientError, Exception):
        return None
    attrs = {a.get("Name"): a.get("Value") for a in res.get("UserAttributes", []) if isinstance(a, dict)}
    email = str(attrs.get("email") or "").strip().lower()
    if email and str(attrs.get("email_verified", "true")).lower() == "true":
        return email
    return None


def _query_user_trips(user_id: str) -> List[Dict[str, Any]]:
    """Query all trips for `user_id` via `UserIdIndex` with bounded pagination."""
    items: List[Dict[str, Any]] = []
    seen_keys: set[str] = set()
    last_key = None
    for _ in range(MAX_USER_TRIP_PAGES):
        kwargs: Dict[str, Any] = {
            "IndexName": USER_ID_INDEX,
            "KeyConditionExpression": Key("userId").eq(user_id),
            "Limit": 50,
        }
        if last_key is not None:
            kwargs["ExclusiveStartKey"] = last_key
        page = TRIPS.query(**kwargs)
        items.extend(
            row
            for row in page.get("Items", [])
            if row.get("recordKind") != "rate_limit" and not str(row.get("tripId", "")).startswith(RATE_LIMIT_PREFIX)
        )
        last_key = page.get("LastEvaluatedKey")
        if not last_key:
            break
        sig = json.dumps(_clean(last_key), sort_keys=True)
        if sig in seen_keys:
            break
        seen_keys.add(sig)
    return items


def _is_owner(trip_item: Dict[str, Any], user_id: Optional[str]) -> bool:
    """Return True if caller is allowed to access `trip_item` (fail-closed when auth required)."""
    if not _auth_required():
        return True
    owner = str(trip_item.get("userId") or "").strip()
    return bool(user_id and owner and owner == user_id)


def _rate_limit_key(user_id: Optional[str], epoch_min: int) -> str:
    raw = str(user_id or "anonymous").strip() or "anonymous"
    safe_user = re.sub(r"[^A-Za-z0-9._-]", "_", raw)
    return f"{RATE_LIMIT_PREFIX}railradar#{safe_user}#{epoch_min}"


def _check_railradar_rate_limit(user_id: Optional[str], now_s: Optional[float] = None) -> bool:
    """Atomic DynamoDB-backed per-user, per-minute rate limit for RailRadar lookups.

    Stores counter rows under `tripId = "RATELIMIT#railradar#{user}#{epochMin}"` without
    a `userId` attribute so they are excluded from the sparse `UserIdIndex` GSI and
    expire automatically via `TripsTable` TTL (`expiresAt`). Fails closed on DynamoDB errors.
    """
    now = time.time() if now_s is None else float(now_s)
    epoch_min = int(now // 60)
    pk = _rate_limit_key(user_id, epoch_min)
    ttl_epoch = (epoch_min + 2) * 60
    try:
        TRIPS.update_item(
            Key={"tripId": pk},
            UpdateExpression="SET #ttl = if_not_exists(#ttl, :ttl), #rk = :rk ADD #c :one",
            ConditionExpression="attribute_not_exists(#c) OR #c < :limit",
            ExpressionAttributeNames={"#c": "count", "#ttl": "expiresAt", "#rk": "recordKind"},
            ExpressionAttributeValues={
                ":one": 1,
                ":limit": MAX_RAILRADAR_REQ_PER_MIN,
                ":ttl": ttl_epoch,
                ":rk": "rate_limit",
            },
        )
        return True
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code == "ConditionalCheckFailedException":
            return False
        print(json.dumps({"level": "WARN", "msg": "railradar_rate_limit_ddb_error", "errCode": code}))
        return False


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
    if not isinstance(val, str) or not val.strip():
        raise ValueError("Time value must be HH:MM")
    s = val.strip()
    if "T" in s:
        dt = datetime.fromisoformat(s)
        return dt.hour * 60 + dt.minute
    parts = s.split(":")
    if len(parts) != 2:
        raise ValueError("Time value must be HH:MM")
    hh, mm = int(parts[0]), int(parts[1])
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ValueError("Hour must be 00-23 and minute 00-59")
    return hh * 60 + mm


def _compute_schedule_end_utc(now_utc: datetime, provider: str, leg2_date_str: str, dep_min: int) -> datetime:
    """Compute bounded EventBridge schedule EndDate in UTC.

    Simulator runs stay at +6h. Live providers extend to scheduled leg-2 departure + 6h
    buffer so heavily delayed or advance-created journeys are not dropped early, clamped
    to `[now_utc + 6h, now_utc + 36h]`.
    """
    min_end = now_utc + timedelta(hours=6)
    if provider == "sim":
        return min_end
    max_end = now_utc + timedelta(hours=36)
    try:
        d = date.fromisoformat(leg2_date_str)
        dep_ist = datetime(d.year, d.month, d.day, dep_min // 60, dep_min % 60, tzinfo=IST)
        target = dep_ist.astimezone(timezone.utc) + timedelta(hours=6)
        return max(min_end, min(max_end, target))
    except (ValueError, TypeError):
        return min_end


def _create_trip(
    body: Dict[str, Any],
    user_id: Optional[str] = None,
    claim_email: Optional[str] = None,
    access_token: Optional[str] = None,
) -> Dict[str, Any]:
    stations = load_stations()
    trip_id = uuid.uuid4().hex

    transfer_stn = str(body.get("transferStn", "CNB")).strip().upper()
    dest_stn = str(body.get("destStn", "PRYJ")).strip().upper()
    if not transfer_stn or not dest_stn:
        return _resp(400, {"error": "transferStn and destStn must be non-empty station codes."})
    if transfer_stn == dest_stn:
        return _resp(400, {"error": "destStn must be different from transferStn."})

    raw_leg1 = body.get("leg1")
    raw_leg2 = body.get("leg2")
    if raw_leg1 is not None and not isinstance(raw_leg1, dict):
        return _resp(400, {"error": "leg1 must be an object."})
    if raw_leg2 is not None and not isinstance(raw_leg2, dict):
        return _resp(400, {"error": "leg2 must be an object."})
    leg1 = raw_leg1 or {}
    leg2 = raw_leg2 or {}

    leg1_train = str(leg1.get("train", "12424")).strip()
    leg2_train = str(leg2.get("train", "12418")).strip()
    if not leg1_train or not leg2_train:
        return _resp(400, {"error": "leg1.train and leg2.train must be non-empty."})

    provider = str(body.get("provider", "sim")).strip().lower()
    if provider not in ("sim", "http", "railradar"):
        return _resp(400, {"error": "provider must be 'sim', 'http', or 'railradar'."})

    # In live RailRadar mode, automatically resolve schedules, platforms, and real route GPS coordinates
    auto_leg1: Dict[str, Any] = {}
    auto_leg2: Dict[str, Any] = {}
    if provider == "railradar":
        if not _TRAIN_NO_RE.fullmatch(leg1_train) or not _TRAIN_NO_RE.fullmatch(leg2_train):
            return _resp(400, {"error": "Valid train numbers are required for live tracking (3-10 alphanumeric characters)."})
        if _auth_required() and user_id:
            existing_user_trips = _query_user_trips(user_id)
            if sum(1 for row in existing_user_trips if row.get("status") == "ACTIVE") >= _max_active_trips_per_user():
                return _resp(429, {"error": "Active trip limit reached. End an existing trip before creating a new one."})
        if not _check_railradar_rate_limit(user_id):
            return _resp(429, {"error": "Too many live train requests. Please wait a minute."})
        from common.railradar import fetch_train_schedule

        s1 = fetch_train_schedule(leg1_train)
        s2 = fetch_train_schedule(leg2_train)
        if s1 and s1.get("halts"):
            h1_list = s1["halts"]
            auto_leg1["trainName"] = s1.get("name", "")
            auto_leg1["origin"] = str(leg1.get("boardingStn") or s1.get("source") or "").strip().upper()
            h1_trans = next((h for h in h1_list if str(h.get("code", "")).upper() == transfer_stn), None)
            if h1_trans:
                if not leg1.get("schedArr") and (h1_trans.get("arrival") or h1_trans.get("departure")):
                    auto_leg1["schedArr"] = str(h1_trans.get("arrival") or h1_trans.get("departure"))[:5]
                if h1_trans.get("platform"):
                    auto_leg1["platform"] = str(h1_trans["platform"])
                idx_t = h1_list.index(h1_trans)
                boarding = str(leg1.get("boardingStn") or "").strip().upper()
                idx_b = next((i for i, h in enumerate(h1_list) if str(h.get("code", "")).upper() == boarding), 0)
                if idx_b < idx_t:
                    auto_leg1["boardingStn"] = boarding
                    auto_leg1["boardingName"] = h1_list[idx_b].get("name", boarding)
                    auto_leg1["boardingDep"] = str(h1_list[idx_b].get("departure") or h1_list[idx_b].get("arrival") or "")[:5]
                span1 = h1_list[max(idx_b, idx_t - 3) : idx_t + 1]
                auto_leg1["routeStations"] = [str(h["code"]).upper() for h in span1 if h.get("code")]
                auto_leg1["routeCoords"] = {
                    str(h["code"]).upper(): {"name": h.get("name", h["code"]), "lat": h["lat"], "lon": h["lon"]}
                    for h in span1
                    if h.get("code") and h.get("lat") is not None and h.get("lon") is not None
                }
                # Full passenger segment stops & sampled railway polyline for live map
                seg1_halts = h1_list[idx_b : idx_t + 1] if idx_b <= idx_t else h1_list[: idx_t + 1]
                auto_leg1["mapStops"] = [
                    {
                        "code": str(h["code"]).upper(),
                        "name": h.get("name", h["code"]),
                        "lat": h["lat"],
                        "lon": h["lon"],
                        "arrival": str(h.get("arrival") or "")[:5],
                        "departure": str(h.get("departure") or "")[:5],
                        "platform": str(h.get("platform") or ""),
                    }
                    for h in seg1_halts
                    if h.get("code") and h.get("lat") is not None and h.get("lon") is not None
                ]
                pts1 = s1.get("routePoints") or []
                p1_start = next((i for i, p in enumerate(pts1) if p["code"] == (boarding or auto_leg1["origin"])), 0)
                p1_end = next((i for i, p in enumerate(pts1) if p["code"] == transfer_stn), len(pts1) - 1)
                if pts1 and p1_start <= p1_end:
                    sl1 = pts1[p1_start : p1_end + 1]
                    step1 = max(1, len(sl1) // 35)
                    sampled1 = sl1[::step1]
                    if sampled1[-1] != sl1[-1]:
                        sampled1.append(sl1[-1])
                    auto_leg1["mapPath"] = [[round(p["lat"], 4), round(p["lon"], 4)] for p in sampled1]
        if s2 and s2.get("halts"):
            h2_list = s2["halts"]
            auto_leg2["trainName"] = s2.get("name", "")
            auto_leg2["origin"] = str(s2.get("source") or "").strip().upper()
            h2_trans = next((h for h in h2_list if str(h.get("code", "")).upper() == transfer_stn), None)
            h2_dest = next((h for h in h2_list if str(h.get("code", "")).upper() == dest_stn), None)
            if h2_trans:
                if not leg2.get("schedDep") and (h2_trans.get("departure") or h2_trans.get("arrival")):
                    auto_leg2["schedDep"] = str(h2_trans.get("departure") or h2_trans.get("arrival"))[:5]
                if h2_trans.get("platform"):
                    auto_leg2["platform"] = str(h2_trans["platform"])
                idx_t2 = h2_list.index(h2_trans)
                if idx_t2 == 0:
                    auto_leg2["originatesAtTransfer"] = True
                span2 = h2_list[max(0, idx_t2 - 2) : idx_t2 + 1]
                auto_leg2["routeStations"] = [str(h["code"]).upper() for h in span2 if h.get("code")]
                auto_leg2["routeCoords"] = {
                    str(h["code"]).upper(): {"name": h.get("name", h["code"]), "lat": h["lat"], "lon": h["lon"]}
                    for h in span2
                    if h.get("code") and h.get("lat") is not None and h.get("lon") is not None
                }
                idx_d2 = h2_list.index(h2_dest) if h2_dest else len(h2_list) - 1
                seg2_halts = h2_list[idx_t2 : idx_d2 + 1] if idx_t2 <= idx_d2 else h2_list[idx_t2:]
                auto_leg2["mapStops"] = [
                    {
                        "code": str(h["code"]).upper(),
                        "name": h.get("name", h["code"]),
                        "lat": h["lat"],
                        "lon": h["lon"],
                        "arrival": str(h.get("arrival") or "")[:5],
                        "departure": str(h.get("departure") or "")[:5],
                        "platform": str(h.get("platform") or ""),
                    }
                    for h in seg2_halts
                    if h.get("code") and h.get("lat") is not None and h.get("lon") is not None
                ]
                pts2 = s2.get("routePoints") or []
                p2_start = next((i for i, p in enumerate(pts2) if p["code"] == transfer_stn), 0)
                p2_end = next((i for i, p in enumerate(pts2) if p["code"] == dest_stn), len(pts2) - 1)
                if pts2 and p2_start > 0:
                    in2 = pts2[: p2_start + 1]
                    in_step = max(1, len(in2) // 25)
                    in_sampled = in2[::in_step]
                    if in_sampled[-1] != in2[-1]:
                        in_sampled.append(in2[-1])
                    auto_leg2["inboundPath"] = [[round(p["lat"], 4), round(p["lon"], 4)] for p in in_sampled]
                if pts2 and p2_start <= p2_end:
                    sl2 = pts2[p2_start : p2_end + 1]
                    step2 = max(1, len(sl2) // 35)
                    sampled2 = sl2[::step2]
                    if sampled2[-1] != sl2[-1]:
                        sampled2.append(sl2[-1])
                    auto_leg2["mapPath"] = [[round(p["lat"], 4), round(p["lon"], 4)] for p in sampled2]
            if h2_dest:
                auto_leg2["destName"] = h2_dest.get("name", dest_stn)
                auto_leg2["destArr"] = str(h2_dest.get("arrival") or h2_dest.get("departure") or "")[:5]

    eff_sched_arr = str(leg1.get("schedArr") or auto_leg1.get("schedArr") or "14:00").strip()
    eff_sched_dep = str(leg2.get("schedDep") or auto_leg2.get("schedDep") or "14:45").strip()
    try:
        arr_min = _parse_hhmm(eff_sched_arr)
        dep_min = _parse_hhmm(eff_sched_dep)
    except (ValueError, TypeError):
        return _resp(400, {"error": "schedArr and schedDep must be valid HH:MM times (00:00-23:59)."})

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

    profile = str(body.get("profile", "normal")).strip().lower()
    if profile not in PROFILE_MULTIPLIERS:
        return _resp(400, {"error": f"profile must be one of: {', '.join(sorted(PROFILE_MULTIPLIERS))}."})
    mult = PROFILE_MULTIPLIERS[profile]
    base_mct = float(stations.get(transfer_stn, {}).get("mctMin", 20))
    if "mctMin" in body and body["mctMin"] is not None:
        raw_mct = body["mctMin"]
        if isinstance(raw_mct, bool):
            return _resp(400, {"error": "mctMin must be a finite non-negative number."})
        try:
            mct_val = float(raw_mct)
        except (TypeError, ValueError):
            return _resp(400, {"error": "mctMin must be a finite non-negative number."})
        if not isfinite(mct_val) or mct_val < 0.0:
            return _resp(400, {"error": "mctMin must be a finite non-negative number."})
        mct_min = round(mct_val, 1)
    else:
        mct_min = round(base_mct * mult, 1)

    fog = str(body.get("fog", "dense")).strip().lower()
    if fog not in FOG_PRESETS:
        return _resp(400, {"error": f"fog must be one of: {', '.join(sorted(FOG_PRESETS))}."})
    raw_scenario = body.get("scenario", "fog_patch")
    if not isinstance(raw_scenario, str) or not _SCENARIO_RE.fullmatch(raw_scenario):
        return _resp(400, {"error": "scenario must contain only letters, digits, underscores, or hyphens."})
    scenario = raw_scenario
    email = str(body.get("email", "")).strip()
    if email and not _EMAIL_RE.fullmatch(email):
        return _resp(400, {"error": "email must be a valid email address."})
    if email and _auth_required():
        verified_email = claim_email
        if not verified_email and os.environ.get("COGNITO_USER_POOL_ID", "").strip():
            verified_email = _resolve_cognito_verified_email(access_token)
            if not verified_email:
                return _resp(403, {"error": "Unable to verify your authenticated account email for alert subscription."})
        if verified_email and email.lower() != verified_email:
            return _resp(403, {"error": "Alert email must match your authenticated account email."})
    if _auth_required() and user_id:
        existing_user_trips = _query_user_trips(user_id)
        active_count = sum(1 for row in existing_user_trips if row.get("status") == "ACTIVE")
        if active_count >= _max_active_trips_per_user():
            return _resp(429, {"error": "Active trip limit reached. End an existing trip before creating a new one."})
    if "useLiveWeather" in body and not isinstance(body["useLiveWeather"], bool):
        return _resp(400, {"error": "useLiveWeather must be a boolean."})
    use_live_weather = bool(body.get("useLiveWeather", False))
    delay_correlation = None
    if "delayCorrelation" in body and body["delayCorrelation"] is not None:
        try:
            delay_correlation = _validate_rho(body["delayCorrelation"])
        except ValueError:
            return _resp(400, {"error": "delayCorrelation must be a finite number in [-1, 1]."})

    leg1_item: Dict[str, Any] = {
        **auto_leg1,
        "train": leg1_train,
        "date": leg1_date_str,
        "schedArr": eff_sched_arr,
    }
    if leg1.get("origin"):
        leg1_item["origin"] = str(leg1["origin"]).strip().upper()
    if leg1.get("boardingStn"):
        leg1_item["boardingStn"] = str(leg1["boardingStn"]).strip().upper()
    if isinstance(leg1.get("routeStations"), list) and leg1["routeStations"]:
        leg1_item["routeStations"] = [str(s).strip().upper() for s in leg1["routeStations"] if str(s).strip()]

    leg2_item: Dict[str, Any] = {
        **auto_leg2,
        "train": leg2_train,
        "date": leg2_date_str,
        "schedDep": eff_sched_dep,
    }
    if leg2.get("origin"):
        leg2_item["origin"] = str(leg2["origin"]).strip().upper()
    if isinstance(leg2.get("routeStations"), list) and leg2["routeStations"]:
        leg2_item["routeStations"] = [str(s).strip().upper() for s in leg2["routeStations"] if str(s).strip()]
    if "originatesAtTransfer" in leg2:
        leg2_item["originatesAtTransfer"] = bool(leg2["originatesAtTransfer"])

    item = {
        "tripId": trip_id,
        **({"userId": user_id} if user_id else {}),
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

    end_utc = _compute_schedule_end_utc(now_utc, provider, leg2_date_str, dep_min)
    expires_utc = max(now_utc + timedelta(days=1), end_utc + timedelta(hours=12))
    item["expiresAt"] = int(expires_utc.timestamp())

    TRIPS.put_item(Item=_dec(item), ConditionExpression="attribute_not_exists(tripId)")

    # Create per-trip EventBridge Scheduler heartbeat (auto-deletes on completion)
    if provider == "sim":
        rate_expr = "rate(1 minute)"
    elif provider == "railradar":
        rate_expr = "rate(10 minutes)"
    else:
        rate_expr = "rate(5 minutes)"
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
    return ensure_email_subscription(sns, ALERT_TOPIC_ARN, email, trip_id, _max_sns_trips_per_email())


def _invoke_evaluator(trip_id: str) -> Dict[str, Any]:
    res = lam.invoke(
        FunctionName=EVALUATOR_ARN,
        InvocationType="RequestResponse",
        Payload=json.dumps({"tripId": trip_id}).encode("utf-8"),
    )
    payload = res["Payload"].read().decode("utf-8")
    return json.loads(payload) if payload else {}


def _lookup_recommendations(t: Dict[str, Any], user_id: Optional[str] = None) -> RecommendationResult:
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
    if str(t.get("provider", "sim")) == "railradar" and dest:
        if not _check_railradar_rate_limit(user_id):
            fallback = recommend_services(
                TIMETABLE,
                stn,
                cautious_arr,
                float(t["mctMin"]),
                destination=dest,
                exclude_train=str(t["leg2"]["train"]),
                base_date=str(t["leg1"]["date"]) if t.get("leg1", {}).get("date") else None,
                feeder_eta_uncertain=uncertain,
            )
            fallback.warnings = list(fallback.warnings) + [
                "Live backup-train lookup was temporarily rate-limited; showing fallback timetable data if available."
            ]
            return fallback
        from common.railradar import fetch_trains_between

        live_opts = fetch_trains_between(
            stn,
            dest,
            eta_min_of_day=cautious_arr,
            mct_min=float(t["mctMin"]),
            exclude_train=str(t["leg2"]["train"]),
            k=3,
        )
        if live_opts:
            return RecommendationResult(
                options=live_opts,
                station=stn,
                destination=dest,
                coverageStatus="LIVE_RAILRADAR",
                explanation=f"Real connecting trains from {stn} to {dest} via RailRadar schedule.",
                warnings=["Verify live seat availability and platform changes on official IRCTC/NTES channels."],
            )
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


def _fetch_latest_snapshots(trip_id: str) -> list:
    """Fetch up to `MAX_SNAPSHOTS` most recent snapshots with pagination, returned chronologically."""
    snaps: list = []
    seen_keys: set[str] = set()
    last_key = None
    for _ in range(MAX_SNAPSHOT_PAGES):
        remaining = MAX_SNAPSHOTS - len(snaps)
        if remaining <= 0:
            break
        kwargs: Dict[str, Any] = {
            "KeyConditionExpression": Key("tripId").eq(trip_id),
            "ScanIndexForward": False,
            "Limit": remaining,
        }
        if last_key is not None:
            kwargs["ExclusiveStartKey"] = last_key
        page = SNAPS.query(**kwargs)
        snaps.extend(page.get("Items", []))
        last_key = page.get("LastEvaluatedKey")
        if not last_key:
            break
        key_sig = json.dumps(_clean(last_key), sort_keys=True)
        if key_sig in seen_keys:
            break
        seen_keys.add(key_sig)
    snaps.reverse()
    return snaps


def _list_trips(user_id: Optional[str]) -> Dict[str, Any]:
    if not user_id:
        return _resp(200, {"trips": []})
    items = _query_user_trips(user_id)
    items.sort(key=lambda r: float(r.get("originEpoch") or 0), reverse=True)
    return _resp(200, {"trips": items})


def _get_trip(trip_id: str, user_id: Optional[str] = None) -> Dict[str, Any]:
    t = TRIPS.get_item(Key={"tripId": trip_id}).get("Item")
    if not t:
        return _resp(404, {"error": "Trip not found"})
    if not _is_owner(t, user_id):
        return _resp(403, {"error": "Forbidden"})

    snaps = _fetch_latest_snapshots(trip_id)

    rec = _lookup_recommendations(t, user_id=user_id)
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


def _explain_trip_route(trip_id: str, body: Dict[str, Any], user_id: Optional[str] = None) -> Dict[str, Any]:
    t = TRIPS.get_item(Key={"tripId": trip_id}).get("Item")
    if not t:
        return _resp(404, {"error": "Trip not found"})
    if not _is_owner(t, user_id):
        return _resp(403, {"error": "Forbidden"})
    rec = _lookup_recommendations(t, user_id=user_id)
    question = str(body.get("question", ""))
    return _resp(200, explain_trip(_clean(t), rec.options, question=question, recommendations=rec.to_dict()))


def _tick_trip_route(trip_id: str, user_id: Optional[str] = None) -> Dict[str, Any]:
    t = TRIPS.get_item(Key={"tripId": trip_id}).get("Item")
    if not t:
        return _resp(404, {"error": "Trip not found"})
    if not _is_owner(t, user_id):
        return _resp(403, {"error": "Forbidden"})
    res = _invoke_evaluator(trip_id)
    return _resp(200, res)


def _patch_trip(trip_id: str, body: Dict[str, Any], user_id: Optional[str] = None) -> Dict[str, Any]:
    existing = TRIPS.get_item(Key={"tripId": trip_id}).get("Item")
    if not existing:
        return _resp(404, {"error": "Trip not found"})
    if not _is_owner(existing, user_id):
        return _resp(403, {"error": "Forbidden"})
    allowed: Dict[str, Any] = {}
    if "fog" in body:
        if not isinstance(body["fog"], str) or body["fog"].strip().lower() not in FOG_PRESETS:
            return _resp(400, {"error": f"fog must be one of: {', '.join(sorted(FOG_PRESETS))}."})
        allowed["fog"] = body["fog"].strip().lower()
    for bkey in ("dropFeed", "dropFeedLeg2", "useLiveWeather"):
        if bkey in body:
            if not isinstance(body[bkey], bool):
                return _resp(400, {"error": f"{bkey} must be a boolean."})
            allowed[bkey] = body[bkey]
    if "scenario" in body:
        if not isinstance(body["scenario"], str) or not _SCENARIO_RE.fullmatch(body["scenario"]):
            return _resp(400, {"error": "scenario must contain only letters, digits, underscores, or hyphens."})
        allowed["scenario"] = body["scenario"]
    if not allowed:
        return _resp(400, {"error": "No updatable fields provided"})
    cond = "attribute_exists(tripId)"
    attr_names = {f"#{k}": k for k in allowed}
    attr_vals = {f":{k}": v for k, v in allowed.items()}
    if _auth_required():
        cond += " AND #uid = :uid"
        attr_names["#uid"] = "userId"
        attr_vals[":uid"] = user_id
    try:
        TRIPS.update_item(
            Key={"tripId": trip_id},
            UpdateExpression="SET " + ", ".join(f"#{k} = :{k}" for k in allowed),
            ConditionExpression=cond,
            ExpressionAttributeNames=attr_names,
            ExpressionAttributeValues=_dec(attr_vals),
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return _resp(404, {"error": "Trip not found"})
        raise
    return _resp(200, {"tripId": trip_id, "updated": allowed})


def _delete_trip(trip_id: str, user_id: Optional[str] = None) -> Dict[str, Any]:
    existing = TRIPS.get_item(Key={"tripId": trip_id}).get("Item")
    if not existing:
        return _resp(404, {"error": "Trip not found"})
    if not _is_owner(existing, user_id):
        return _resp(403, {"error": "Forbidden"})
    cond = "attribute_exists(tripId)"
    attr_names = {"#s": "status"}
    attr_vals: Dict[str, Any] = {":ended": "ENDED"}
    if _auth_required():
        cond += " AND #uid = :uid"
        attr_names["#uid"] = "userId"
        attr_vals[":uid"] = user_id
    try:
        TRIPS.update_item(
            Key={"tripId": trip_id},
            UpdateExpression="SET #s = :ended",
            ConditionExpression=cond,
            ExpressionAttributeNames=attr_names,
            ExpressionAttributeValues=attr_vals,
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return _resp(404, {"error": "Trip not found"})
        raise
    try:
        scheduler.delete_schedule(Name=f"fog-{trip_id}", GroupName="default")
    except ClientError:
        pass
    if existing.get("email"):
        remove_trip_from_email_subscription(sns, ALERT_TOPIC_ARN, str(existing["email"]), trip_id)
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

    try:
        # Public routes (no authentication required)
        if method == "GET" and path == "/health":
            return _resp(200, {"ok": True, "service": "fogmode"})
        if method == "GET" and path == "/scenarios":
            return _list_scenarios()

        # Fail-closed authentication gate for all private/quota-sensitive routes (before parsing body)
        user_id, claim_email = _get_auth_user(event)
        if _auth_required() and not user_id:
            return _resp(401, {"error": "Unauthorized: valid authentication token required."})

        raw_body = event.get("body")
        if raw_body:
            try:
                body = json.loads(raw_body)
            except (ValueError, TypeError):
                return _resp(400, {"error": "Request body must be valid JSON."})
            if not isinstance(body, dict):
                return _resp(400, {"error": "Request body must be a JSON object."})
        else:
            body = {}

        if method == "GET" and path.startswith("/weather/"):
            stn = str(path_params.get("station", "CNB")).strip().upper()
            if not _STATION_RE.fullmatch(stn):
                return _resp(400, {"error": "Valid station code is required (2-10 alphanumeric characters)."})
            return _resp(200, get_corridor_fog(stn, enable_live=True))
        if method == "GET" and path.startswith("/railradar/train/"):
            from common.railradar import fetch_live_train, fetch_train_schedule

            tno = str(path_params.get("number", "")).strip()
            if not tno or not _TRAIN_NO_RE.fullmatch(tno):
                return _resp(400, {"error": "Valid train number is required (3-10 alphanumeric characters)."})
            if not _check_railradar_rate_limit(user_id):
                return _resp(429, {"error": "Too many train lookup requests. Please wait a minute."})
            sched = fetch_train_schedule(tno)
            if not sched:
                return _resp(404, {"error": f"Could not fetch live schedule for train {tno}."})
            qs_params = event.get("queryStringParameters") or {}
            if str(qs_params.get("live", "")) in ("1", "true"):
                now_ep = time.time()
                now_d = datetime.now(timezone.utc).astimezone(IST).strftime("%Y-%m-%d")
                live = fetch_live_train(tno, now_d, sched.get("destination") or "", 0.0, now_ep, now_ep, leg="leg1")
                if live:
                    sched = {
                        **sched,
                        "liveSummary": {
                            "delayMin": live.get("delay_min"),
                            "status": live.get("status"),
                            "currentStation": live.get("current_station"),
                            "currentStationName": live.get("current_station_name"),
                            "speedKmh": live.get("speed_kmh"),
                            "lastUpdatedAt": live.get("last_updated_at"),
                        },
                    }
            return _resp(200, sched)
        if method == "GET" and path == "/trips":
            return _list_trips(user_id)
        if method == "POST" and path == "/trips":
            return _create_trip(body, user_id=user_id, claim_email=claim_email, access_token=_extract_bearer_token(event))
        if "id" in path_params and str(path_params["id"]).startswith(RATE_LIMIT_PREFIX):
            return _resp(404, {"error": "Trip not found"})
        if method == "GET" and "id" in path_params and not path.endswith("/tick"):
            return _get_trip(path_params["id"], user_id=user_id)
        if method == "PATCH" and "id" in path_params:
            return _patch_trip(path_params["id"], body, user_id=user_id)
        if method == "DELETE" and "id" in path_params:
            return _delete_trip(path_params["id"], user_id=user_id)
        if method == "POST" and "id" in path_params and path.endswith("/tick"):
            return _tick_trip_route(path_params["id"], user_id=user_id)
        if method == "POST" and "id" in path_params and path.endswith("/explain"):
            return _explain_trip_route(path_params["id"], body, user_id=user_id)
        return _resp(404, {"error": f"Unknown route {method} {path}"})
    except Exception as exc:
        # Log only non-sensitive metadata (never headers, tokens, or raw request body)
        print(json.dumps({"level": "ERROR", "msg": "tripapi_unhandled_error", "method": method, "path": path, "errType": type(exc).__name__}))
        return _resp(500, {"error": "Internal server error"})
