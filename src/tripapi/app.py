"""TripApi Lambda — REST API for creating, inspecting, updating, ticking, and stopping trips."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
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
from common.observability import (
    categorize_error,
    emit_dynamodb_error,
    emit_metrics,
    extract_request_id,
    log_event,
)
from common.providers import SCENARIO_DIR
from common.recommend import RecommendationResult, clamp_eta_to_now_ist, recommend_services
from common.sns_filters import ensure_email_subscription, remove_trip_from_email_subscription
from common.weather import get_corridor_fog, load_stations

ddb = boto3.resource("dynamodb")
TRIPS = ddb.Table(os.environ["TRIPS_TABLE"])
SNAPS = ddb.Table(os.environ["SNAPSHOTS_TABLE"])
TIMETABLE = ddb.Table(os.environ["TIMETABLE_TABLE"])
USERS = ddb.Table(os.environ["USERS_TABLE"]) if os.environ.get("USERS_TABLE") else None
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
MAX_OVERPASS_REQ_PER_MIN = 10
MAX_TRIP_CREATE_PER_MIN = 10
MAX_TRIP_MUTATE_PER_MIN = 20
MAX_SNS_SUB_PER_MIN = 3
MAX_SNS_EMAIL_PER_MIN = 2
MAX_LEGS = 4
_OVERALL_STATE_RANK = {"SAFE": 0, "UNKNOWN": 1, "WATCH": 2, "AT_RISK": 3, "CRITICAL": 4, "DISRUPTED": 5}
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


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, str(default))))
    except ValueError:
        return default


def _hash_secret(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _extract_source_ip(event: Dict[str, Any]) -> str:
    return str((event.get("requestContext") or {}).get("http", {}).get("sourceIp") or "").strip()


def _extract_rate_key(event: Dict[str, Any], user_id: Optional[str]) -> str:
    """Return authenticated userId or a hashed per-IP key so anonymous callers do not share one bucket."""
    if user_id and str(user_id).strip():
        return str(user_id).strip()
    ip = _extract_source_ip(event)
    if ip:
        return f"ip-{_hash_secret(ip)[:16]}"
    return "anonymous"


def _extract_trip_token(event: Dict[str, Any]) -> Optional[str]:
    headers = event.get("headers") or {}
    if not isinstance(headers, dict):
        return None
    for k, v in headers.items():
        if str(k).lower() == "x-trip-token" and isinstance(v, str) and v.strip():
            return v.strip()
    return None


def _is_owner(trip_item: Dict[str, Any], user_id: Optional[str]) -> bool:
    """Return True if caller is allowed to access `trip_item` (fail-closed when auth required)."""
    if not _auth_required():
        return True
    owner = str(trip_item.get("userId") or "").strip()
    return bool(user_id and owner and owner == user_id)


def _can_mutate_trip(trip_item: Dict[str, Any], user_id: Optional[str], trip_token: Optional[str] = None) -> bool:
    """Authorize PATCH/DELETE/tick: Cognito owner when auth required, or per-trip capability token when anonymous."""
    if _auth_required():
        return _is_owner(trip_item, user_id)
    if user_id and str(trip_item.get("userId") or "").strip() == str(user_id).strip():
        return True
    stored_hash = str(trip_item.get("manageTokenHash") or "").strip()
    if not stored_hash:
        if os.environ.get("REQUIRE_TRIP_TOKEN", "false").strip().lower() == "true":
            return False
        log_event(
            severity="WARN",
            service="fogmode-tripapi",
            operation="trip_mutation_auth",
            outcome="legacy_allowed",
            fields={"tripId": str(trip_item.get("tripId") or ""), "reason": "legacy_trip_mutation_without_token"},
        )
        return True  # Legacy trip created before capability tokens (expires via DynamoDB TTL <= 48h)
    if not trip_token or not isinstance(trip_token, str):
        return False
    return hmac.compare_digest(_hash_secret(trip_token.strip()), stored_hash)


def _rate_limit_key(user_id: Optional[str], epoch_min: int, namespace: str = "railradar") -> str:
    raw = str(user_id or "anonymous").strip() or "anonymous"
    safe_user = re.sub(r"[^A-Za-z0-9._-]", "_", raw)
    safe_ns = re.sub(r"[^A-Za-z0-9_-]", "_", namespace) or "default"
    return f"{RATE_LIMIT_PREFIX}{safe_ns}#{safe_user}#{epoch_min}"


def _check_rate_limit(
    namespace: str,
    user_id: Optional[str],
    limit: int,
    now_s: Optional[float] = None,
) -> bool:
    """Atomic DynamoDB-backed per-user, per-minute rate limit shared across Lambda instances.

    Stores counter rows under `tripId = "RATELIMIT#{namespace}#{user}#{epochMin}"` without
    a `userId` attribute so they are excluded from the sparse `UserIdIndex` GSI and
    expire automatically via `TripsTable` TTL (`expiresAt`). Fails closed on DynamoDB errors.
    """
    now = time.time() if now_s is None else float(now_s)
    epoch_min = int(now // 60)
    pk = _rate_limit_key(user_id, epoch_min, namespace=namespace)
    ttl_epoch = (epoch_min + 2) * 60
    try:
        TRIPS.update_item(
            Key={"tripId": pk},
            UpdateExpression="SET #ttl = if_not_exists(#ttl, :ttl), #rk = :rk ADD #c :one",
            ConditionExpression="attribute_not_exists(#c) OR #c < :limit",
            ExpressionAttributeNames={"#c": "count", "#ttl": "expiresAt", "#rk": "recordKind"},
            ExpressionAttributeValues={
                ":one": 1,
                ":limit": max(1, int(limit)),
                ":ttl": ttl_epoch,
                ":rk": "rate_limit",
            },
        )
        return True
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code == "ConditionalCheckFailedException":
            return False
        emit_dynamodb_error("TripsTable", f"{namespace}_rate_limit", exc, service="fogmode-tripapi")
        return False


def _check_railradar_rate_limit(user_id: Optional[str], now_s: Optional[float] = None) -> bool:
    return _check_rate_limit("railradar", user_id, MAX_RAILRADAR_REQ_PER_MIN, now_s=now_s)


def _check_overpass_rate_limit(user_id: Optional[str], now_s: Optional[float] = None) -> bool:
    return _check_rate_limit("overpass", user_id, MAX_OVERPASS_REQ_PER_MIN, now_s=now_s)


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
        "headers": {
            "Content-Type": "application/json",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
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


def _prevalidate_extra_legs(
    extra_legs_spec: List[Dict[str, Any]],
    extra_transfers_spec: List[Dict[str, Any]],
    first_transfer_stn: str,
    first_dest_stn: str,
    provider: str,
    prev_leg_sched_arr: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Validate all extra legs (index >= 2) and transfers before making any RailRadar calls."""
    prev_board = first_transfer_stn
    prev_arr_fallback = prev_leg_sched_arr
    for idx, (ex_leg, ex_tr) in enumerate(zip(extra_legs_spec, extra_transfers_spec), start=2):
        ex_train = str(ex_leg.get("train") or "").strip()
        if not ex_train:
            return _resp(400, {"error": f"legs[{idx}].train must be a non-empty train identifier."})
        if provider == "railradar" and not _TRAIN_NO_RE.fullmatch(ex_train):
            return _resp(400, {"error": f"legs[{idx}].train must be 3-10 alphanumeric characters for live tracking."})
        tr_stn = str(ex_tr.get("station") or "").strip().upper()
        if not tr_stn or not _STATION_RE.fullmatch(tr_stn):
            return _resp(400, {"error": f"transfers[{idx - 1}].station must be a valid station code."})
        if tr_stn == prev_board:
            return _resp(400, {"error": f"transfers[{idx - 1}].station must differ from the preceding transfer station."})
        next_dest = str(
            ex_tr.get("destStn")
            or (extra_transfers_spec[idx - 1]["station"] if (idx - 1) < len(extra_transfers_spec) else None)
            or ex_leg.get("destStn")
            or first_dest_stn
        ).strip().upper()
        if not next_dest or not _STATION_RE.fullmatch(next_dest) or next_dest == tr_stn:
            return _resp(400, {"error": f"legs[{idx}] must have a valid destination differing from {tr_stn}."})
        raw_arr = ex_tr.get("schedArr") or prev_arr_fallback
        raw_dep = ex_tr.get("schedDep") or ex_leg.get("schedDep")
        if raw_arr and raw_dep:
            try:
                a_min = _parse_hhmm(str(raw_arr).strip())
                d_min = _parse_hhmm(str(raw_dep).strip())
            except ValueError as exc:
                return _resp(400, {"error": f"Invalid time on transfer {idx - 1}: {exc}"})
            gap = (d_min + 1440 - a_min) if d_min < a_min else (d_min - a_min)
            if gap <= 0 or gap > 720:
                return _resp(400, {"error": f"Transfer {idx - 1} gap at {tr_stn} must be between 1 and 720 minutes."})
        if ex_leg.get("date"):
            try:
                date.fromisoformat(str(ex_leg["date"]).strip())
            except ValueError:
                return _resp(400, {"error": f"legs[{idx}].date must be YYYY-MM-DD."})
        prev_board = tr_stn
        prev_arr_fallback = ex_leg.get("schedArr")
    return None


def _enrich_extra_leg_railradar(train_no: str, board_stn: str, end_stn: str, user_id: Optional[str]) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Fetch RailRadar schedule for an extra leg (index >= 2) if within rate limit."""
    if not _check_railradar_rate_limit(user_id):
        return None, _resp(429, {"error": "Too many live train requests. Please wait a minute."})
    from common.railradar import fetch_train_schedule

    sched = fetch_train_schedule(train_no)
    if not sched or not sched.get("halts"):
        return {}, None
    halts = sched["halts"]
    out: Dict[str, Any] = {
        "trainName": sched.get("name", ""),
        "origin": str(sched.get("source") or "").strip().upper(),
    }
    h_board = next((h for h in halts if str(h.get("code", "")).upper() == board_stn), None)
    h_end = next((h for h in halts if str(h.get("code", "")).upper() == end_stn), None)
    if h_board:
        if h_board.get("departure") or h_board.get("arrival"):
            out["schedDep"] = str(h_board.get("departure") or h_board.get("arrival"))[:5]
        if h_board.get("platform"):
            out["platform"] = str(h_board["platform"])
    if h_end and (h_end.get("arrival") or h_end.get("departure")):
        out["schedArr"] = str(h_end.get("arrival") or h_end.get("departure"))[:5]
    if h_board and h_end:
        ib, ie = halts.index(h_board), halts.index(h_end)
        if ib < ie:
            seg = halts[ib : ie + 1]
            out["routeCoords"] = {
                str(h["code"]).upper(): {"name": h.get("name", h["code"]), "lat": h["lat"], "lon": h["lon"]}
                for h in seg
                if h.get("code") and h.get("lat") is not None and h.get("lon") is not None
            }
            out["mapStops"] = [
                {
                    "code": str(h["code"]).upper(),
                    "name": h.get("name", h["code"]),
                    "lat": h["lat"],
                    "lon": h["lon"],
                    "arrival": str(h.get("arrival") or "")[:5],
                    "departure": str(h.get("departure") or "")[:5],
                    "platform": str(h.get("platform") or ""),
                }
                for h in seg
                if h.get("code") and h.get("lat") is not None and h.get("lon") is not None
            ]
    return out, None


def _create_trip(
    body: Dict[str, Any],
    user_id: Optional[str] = None,
    claim_email: Optional[str] = None,
    access_token: Optional[str] = None,
    rate_key: Optional[str] = None,
) -> Dict[str, Any]:
    rl_key = rate_key or user_id
    if not user_id and not _check_rate_limit("trip_create", rl_key, _env_int("MAX_TRIP_CREATE_PER_MIN", MAX_TRIP_CREATE_PER_MIN)):
        return _resp(429, {"error": "Too many journey creation requests. Please wait a minute."})
    stations = load_stations()
    trip_id = uuid.uuid4().hex

    # Normalize optional multi-leg `legs[]` / `transfers[]` payload (2..MAX_LEGS legs)
    raw_legs_in = body.get("legs")
    raw_transfers_in = body.get("transfers")
    extra_legs_spec: List[Dict[str, Any]] = []
    extra_transfers_spec: List[Dict[str, Any]] = []
    if raw_legs_in is not None:
        if not isinstance(raw_legs_in, list) or not (2 <= len(raw_legs_in) <= MAX_LEGS):
            return _resp(400, {"error": f"legs must be an array of 2 to {MAX_LEGS} leg objects."})
        for idx, lg in enumerate(raw_legs_in):
            if not isinstance(lg, dict) or not str(lg.get("train") or "").strip():
                return _resp(400, {"error": f"legs[{idx}].train must be a non-empty train identifier."})
        if raw_transfers_in is not None:
            if not isinstance(raw_transfers_in, list) or len(raw_transfers_in) != len(raw_legs_in) - 1:
                return _resp(400, {"error": f"transfers must be an array of {len(raw_legs_in) - 1} objects."})
            for idx, tr in enumerate(raw_transfers_in):
                if not isinstance(tr, dict):
                    return _resp(400, {"error": f"transfers[{idx}] must be an object."})
                st_code = str(tr.get("station") or "").strip().upper()
                if not st_code or not _STATION_RE.fullmatch(st_code):
                    return _resp(400, {"error": f"transfers[{idx}].station must be a valid station code."})
            t0 = raw_transfers_in[0]
            t0_stn = str(t0["station"]).strip().upper()
            t0_dest = str(
                t0.get("destStn")
                or (raw_transfers_in[1]["station"] if len(raw_transfers_in) > 1 else None)
                or raw_legs_in[1].get("destStn")
                or body.get("destStn")
                or ""
            ).strip().upper()
            extra_transfers_spec = list(raw_transfers_in[1:])
        else:
            t0_stn = str(raw_legs_in[0].get("destStn") or raw_legs_in[0].get("transferStn") or body.get("transferStn") or "").strip().upper()
            t0_dest = str(raw_legs_in[1].get("destStn") or body.get("destStn") or "").strip().upper()
            for idx in range(1, len(raw_legs_in) - 1):
                st_code = str(raw_legs_in[idx].get("destStn") or raw_legs_in[idx].get("transferStn") or "").strip().upper()
                if not st_code or not _STATION_RE.fullmatch(st_code):
                    return _resp(400, {"error": f"legs[{idx}].destStn must be a valid transfer station code."})
                extra_transfers_spec.append({"station": st_code})
        if not t0_stn or not _STATION_RE.fullmatch(t0_stn):
            return _resp(400, {"error": "First transfer station must be a valid station code."})
        if not t0_dest or not _STATION_RE.fullmatch(t0_dest):
            return _resp(400, {"error": "Destination station must be a valid station code."})
        body = {
            **body,
            "leg1": dict(raw_legs_in[0]),
            "leg2": dict(raw_legs_in[1]),
            "transferStn": t0_stn,
            "destStn": t0_dest,
        }
        extra_legs_spec = [dict(x) for x in raw_legs_in[2:]]

    provider = str(body.get("provider", "sim")).strip().lower()
    if provider not in ("sim", "http", "railradar"):
        return _resp(400, {"error": "provider must be 'sim', 'http', or 'railradar'."})
    is_sim = provider == "sim"

    transfer_stn = str(body.get("transferStn", "CNB" if is_sim else "")).strip().upper()
    dest_stn = str(body.get("destStn", "PRYJ" if is_sim else "")).strip().upper()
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

    leg1_train = str(leg1.get("train", "12424" if is_sim else "")).strip()
    leg2_train = str(leg2.get("train", "12418" if is_sim else "")).strip()
    if not leg1_train or not leg2_train:
        return _resp(400, {"error": "leg1.train and leg2.train must be non-empty."})

    if extra_legs_spec:
        pre_err = _prevalidate_extra_legs(
            extra_legs_spec,
            extra_transfers_spec,
            transfer_stn,
            dest_stn,
            provider,
            prev_leg_sched_arr=leg2.get("schedArr"),
        )
        if pre_err is not None:
            return pre_err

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
        if not _check_railradar_rate_limit(rl_key):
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
    if email and not user_id:
        if not _check_rate_limit("sns_sub", rl_key, _env_int("MAX_SNS_SUB_PER_MIN", MAX_SNS_SUB_PER_MIN)):
            return _resp(429, {"error": "Too many email alert subscription requests. Please wait a minute."})
        email_key = f"em-{_hash_secret(email.lower())[:16]}"
        if not _check_rate_limit("sns_email", email_key, _env_int("MAX_SNS_EMAIL_PER_MIN", MAX_SNS_EMAIL_PER_MIN)):
            return _resp(429, {"error": "Too many alert subscription requests for this email address. Please wait a minute."})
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

    transfer0: Dict[str, Any] = {
        "index": 0,
        "fromLeg": 0,
        "toLeg": 1,
        "station": transfer_stn,
        "destStn": dest_stn,
        "arrMinOfDay": arr_min,
        "depMinOfDay": dep_min,
        "gapMin": gap_min,
        "mctMin": mct_min,
        "crossesMidnight": crosses_midnight,
        "state": "UNKNOWN",
        "riskScore": None,
        "riskScoreRange": None,
        "uncertaintyLevel": UncertaintyLevel.INSUFFICIENT_DATA.value,
        "confidence": ConfidenceLevel.UNAVAILABLE.value,
        "disrupted": False,
        "isCalibratedProbability": False,
    }
    legs_list: List[Dict[str, Any]] = [leg1_item, leg2_item]
    transfers_list: List[Dict[str, Any]] = [transfer0]

    prev_dep_min = dep_min
    prev_date_obj = date.fromisoformat(leg2_date_str)
    prev_board_stn = transfer_stn
    for idx, (ex_leg, ex_tr) in enumerate(zip(extra_legs_spec, extra_transfers_spec), start=2):
        ex_train = str(ex_leg.get("train") or "").strip()
        if provider == "railradar" and not _TRAIN_NO_RE.fullmatch(ex_train):
            return _resp(400, {"error": f"legs[{idx}].train must be 3-10 alphanumeric characters for live tracking."})
        tr_stn = str(ex_tr.get("station") or "").strip().upper()
        if not tr_stn or not _STATION_RE.fullmatch(tr_stn):
            return _resp(400, {"error": f"transfers[{idx - 1}].station must be a valid station code."})
        if tr_stn == prev_board_stn:
            return _resp(400, {"error": f"transfers[{idx - 1}].station must differ from the preceding transfer station."})
        next_dest = str(
            ex_tr.get("destStn")
            or (extra_transfers_spec[idx - 1]["station"] if (idx - 1) < len(extra_transfers_spec) else None)
            or ex_leg.get("destStn")
            or dest_stn
        ).strip().upper()
        if not next_dest or not _STATION_RE.fullmatch(next_dest) or next_dest == tr_stn:
            return _resp(400, {"error": f"legs[{idx}] must have a valid destination differing from {tr_stn}."})
        auto_ex: Dict[str, Any] = {}
        if provider == "railradar":
            auto_ex, err_resp = _enrich_extra_leg_railradar(ex_train, tr_stn, next_dest, user_id)
            if err_resp is not None:
                return err_resp
            auto_ex = auto_ex or {}
        raw_arr = str(ex_tr.get("schedArr") or legs_list[-1].get("schedArr") or "16:00").strip()
        raw_dep = str(ex_tr.get("schedDep") or ex_leg.get("schedDep") or auto_ex.get("schedDep") or "16:45").strip()
        try:
            ex_arr_min = _parse_hhmm(raw_arr)
            ex_dep_min = _parse_hhmm(raw_dep)
        except ValueError as exc:
            return _resp(400, {"error": f"Invalid time on transfer {idx - 1}: {exc}"})
        if ex_arr_min < prev_dep_min:
            prev_date_obj = prev_date_obj + timedelta(days=1)
        ex_crosses = ex_dep_min < ex_arr_min
        ex_gap = (ex_dep_min + 1440 - ex_arr_min) if ex_crosses else (ex_dep_min - ex_arr_min)
        if ex_gap <= 0 or ex_gap > 720:
            return _resp(400, {"error": f"Transfer {idx - 1} gap at {tr_stn} must be between 1 and 720 minutes."})
        ex_leg_date_obj = prev_date_obj + timedelta(days=1) if ex_crosses else prev_date_obj
        if ex_leg.get("date"):
            try:
                ex_leg_date_obj = date.fromisoformat(str(ex_leg["date"]).strip())
            except ValueError:
                return _resp(400, {"error": f"legs[{idx}].date must be YYYY-MM-DD."})
        ex_mct = round(float(stations.get(tr_stn, {}).get("mctMin", 20)) * PROFILE_MULTIPLIERS[profile], 1)
        ex_item: Dict[str, Any] = {
            **auto_ex,
            "train": ex_train,
            "date": ex_leg_date_obj.isoformat(),
            "schedDep": raw_dep,
            "destStn": next_dest,
        }
        if ex_leg.get("schedArr") or auto_ex.get("schedArr"):
            ex_item["schedArr"] = str(ex_leg.get("schedArr") or auto_ex.get("schedArr"))[:5]
        if ex_leg.get("origin"):
            ex_item["origin"] = str(ex_leg["origin"]).strip().upper()
        if isinstance(ex_leg.get("routeStations"), list) and ex_leg["routeStations"]:
            ex_item["routeStations"] = [str(s).strip().upper() for s in ex_leg["routeStations"] if str(s).strip()]
        legs_list[-1]["schedArr"] = raw_arr
        legs_list[-1]["destStn"] = tr_stn
        legs_list.append(ex_item)
        transfers_list.append(
            {
                "index": idx - 1,
                "fromLeg": idx - 1,
                "toLeg": idx,
                "station": tr_stn,
                "destStn": next_dest,
                "arrMinOfDay": ex_arr_min,
                "depMinOfDay": ex_dep_min,
                "gapMin": ex_gap,
                "mctMin": ex_mct,
                "crossesMidnight": ex_crosses,
                "state": "UNKNOWN",
                "riskScore": None,
                "riskScoreRange": None,
                "uncertaintyLevel": UncertaintyLevel.INSUFFICIENT_DATA.value,
                "confidence": ConfidenceLevel.UNAVAILABLE.value,
                "disrupted": False,
                "isCalibratedProbability": False,
            }
        )
        prev_dep_min = ex_dep_min
        prev_date_obj = ex_leg_date_obj
        prev_board_stn = tr_stn

    item = {
        "tripId": trip_id,
        **({"userId": user_id} if user_id else {}),
        "email": email,
        "leg1": leg1_item,
        "leg2": leg2_item,
        "legs": legs_list,
        "transfers": transfers_list,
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
        "overallState": "UNKNOWN",
        "overallRiskScore": None,
        "overallRiskKind": "worst_transfer_heuristic",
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

    last_leg_date = str(legs_list[-1].get("date") or leg2_date_str)
    last_dep_min = int(transfers_list[-1].get("depMinOfDay", dep_min))
    end_utc = _compute_schedule_end_utc(now_utc, provider, last_leg_date, last_dep_min)
    expires_utc = max(now_utc + timedelta(days=1), end_utc + timedelta(hours=12))
    item["expiresAt"] = int(expires_utc.timestamp())

    manage_token: Optional[str] = None
    if not user_id and not _auth_required():
        manage_token = secrets.token_urlsafe(24)
        item["manageTokenHash"] = _hash_secret(manage_token)

    try:
        TRIPS.put_item(Item=_dec(item), ConditionExpression="attribute_not_exists(tripId)")
    except ClientError as exc:
        emit_dynamodb_error("TripsTable", "create_trip_put", exc, service="fogmode-tripapi")
        raise

    if user_id:
        _record_search_history(
            user_id,
            claim_email or email,
            {
                "kind": "journey",
                "mode": "sim" if provider == "sim" else "live",
                "leg1Train": leg1_train,
                "leg1Name": leg1_item.get("trainName", ""),
                "boardingStn": leg1_item.get("boardingStn", ""),
                "transferStn": transfer_stn,
                "leg2Train": leg2_train,
                "leg2Name": leg2_item.get("trainName", ""),
                "destStn": dest_stn,
                "schedArr": eff_sched_arr,
                "schedDep": eff_sched_dep,
                "scenario": scenario if provider == "sim" else "",
                "tripId": trip_id,
            },
        )

    # Create per-trip EventBridge Scheduler heartbeat (auto-deletes on completion)
    if provider == "sim":
        rate_expr = "rate(1 minute)"
    elif provider == "railradar":
        rate_expr = "rate(10 minutes)"
    else:
        rate_expr = "rate(5 minutes)"
    try:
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
                "Input": json.dumps({"tripId": trip_id, "trigger": "scheduled"}),
                "RetryPolicy": {"MaximumRetryAttempts": 2},
            },
        )
    except Exception as exc:
        code = (
            exc.response.get("Error", {}).get("Code", type(exc).__name__)
            if isinstance(exc, ClientError)
            else type(exc).__name__
        )
        emit_metrics({"SchedulerOperationFailure": 1}, dimensions={"Service": "fogmode-tripapi"})
        log_event(
            severity="ERROR",
            service="fogmode-tripapi",
            operation="scheduler_create",
            outcome="failure",
            error_category=categorize_error(exc),
            fields={"tripId": trip_id, "errorCode": code},
        )
        # Prevent orphaned ACTIVE trip (which would have no heartbeat and consume user quota).
        try:
            TRIPS.update_item(
                Key={"tripId": trip_id},
                UpdateExpression="SET #s = :s, #e = :e",
                ExpressionAttributeNames={"#s": "status", "#e": "scheduleError"},
                ExpressionAttributeValues={":s": "FAILED_TO_SCHEDULE", ":e": code},
            )
        except Exception:
            pass
        raise

    sub_status = "none"
    if email:
        sub_status = _ensure_email_subscription(email, trip_id)
        if sub_status == "error":
            emit_metrics({"SnsSubscriptionFailure": 1}, dimensions={"Service": "fogmode-tripapi"})
        try:
            TRIPS.update_item(
                Key={"tripId": trip_id},
                UpdateExpression="SET subscriptionStatus = :st",
                ExpressionAttributeValues={":st": sub_status},
            )
        except Exception:
            pass

    # Run initial evaluation immediately so the UI gets its first risk number right away
    first_eval = _invoke_evaluator(trip_id, trigger="creation")
    emit_metrics({"TripCreateSuccess": 1}, dimensions={"Service": "fogmode-tripapi"})
    log_event(
        severity="INFO",
        service="fogmode-tripapi",
        operation="create_trip",
        outcome="success",
        fields={"tripId": trip_id, "provider": provider, "transferCount": len(transfers_list)},
    )
    resp_body: Dict[str, Any] = {"tripId": trip_id, "subscriptionStatus": sub_status, "initial": first_eval}
    if manage_token is not None:
        resp_body["manageToken"] = manage_token
    return _resp(201, resp_body)


def _is_trip_active_in_db(tid: str) -> bool:
    """Check whether a tripId currently exists and is ACTIVE in TripsTable (fail-open on DB errors)."""
    try:
        item = TRIPS.get_item(Key={"tripId": tid}).get("Item")
    except Exception:
        return True
    if not item:
        return False
    return str(item.get("status", "")).upper() == "ACTIVE"


def _ensure_email_subscription(email: str, trip_id: str) -> str:
    """Subscribe email or append trip_id to an existing confirmed email subscription's FilterPolicy."""
    return ensure_email_subscription(
        sns,
        ALERT_TOPIC_ARN,
        email,
        trip_id,
        _max_sns_trips_per_email(),
        is_active_fn=_is_trip_active_in_db,
    )


def _invoke_evaluator(trip_id: str, trigger: str = "scheduled") -> Dict[str, Any]:
    res = lam.invoke(
        FunctionName=EVALUATOR_ARN,
        InvocationType="RequestResponse",
        Payload=json.dumps({"tripId": trip_id, "trigger": trigger}).encode("utf-8"),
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
    prov_name = str(t.get("provider", "sim")).strip().lower()
    base_date_str = str(t["leg1"]["date"]) if t.get("leg1", {}).get("date") else None
    if prov_name != "sim":
        cautious_arr = clamp_eta_to_now_ist(cautious_arr, base_date_str)
    if prov_name == "railradar" and dest:
        from common.railradar import get_cached_live_train, is_trains_between_cached, recommend_trains_between

        def _cached_backup_status(train_no: str, dep_date: Optional[str], station: str) -> Optional[Dict[str, Any]]:
            # Zero extra RailRadar API quota: only reuse live payloads already warm in cache.
            return get_cached_live_train(train_no, dep_date, station, leg="leg2")

        if not is_trains_between_cached(stn, dest) and not _check_railradar_rate_limit(user_id):
            fallback = recommend_services(
                TIMETABLE,
                stn,
                cautious_arr,
                float(t["mctMin"]),
                destination=dest,
                exclude_train=str(t["leg2"]["train"]),
                base_date=str(t["leg1"]["date"]) if t.get("leg1", {}).get("date") else None,
                feeder_eta_uncertain=uncertain,
                allow_demo_fallback=False,
                suppress_next_day_if_same_day=True,
            )
            fallback.warnings = list(fallback.warnings) + [
                "Live backup-train lookup was temporarily rate-limited; static demo trains are not shown for live journeys."
            ]
            return fallback

        live_res = recommend_trains_between(
            stn,
            dest,
            eta_min_of_day=cautious_arr,
            mct_min=float(t["mctMin"]),
            exclude_train=str(t["leg2"]["train"]),
            k=6,
            base_date=str(t["leg1"]["date"]) if t.get("leg1", {}).get("date") else None,
            status_lookup=_cached_backup_status,
            feeder_eta_uncertain=uncertain,
            suppress_next_day_if_same_day=True,
        )
        if live_res.options:
            return live_res
        fallback = recommend_services(
            TIMETABLE,
            stn,
            cautious_arr,
            float(t["mctMin"]),
            destination=dest,
            exclude_train=str(t["leg2"]["train"]),
            base_date=str(t["leg1"]["date"]) if t.get("leg1", {}).get("date") else None,
            feeder_eta_uncertain=uncertain,
            allow_demo_fallback=False,
            suppress_next_day_if_same_day=True,
        )
        if fallback.options:
            return fallback
        return live_res
    return recommend_services(
        TIMETABLE,
        stn,
        cautious_arr,
        float(t["mctMin"]),
        destination=dest,
        exclude_train=str(t["leg2"]["train"]),
        k=6,
        base_date=str(t["leg1"]["date"]) if t.get("leg1", {}).get("date") else None,
        feeder_eta_uncertain=uncertain,
        allow_demo_fallback=(prov_name == "sim"),
        suppress_next_day_if_same_day=True,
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
    # Defense-in-depth: never expose internal pseudonymous ownerIdHash in HTTP snapshot payloads.
    for s in snaps:
        if isinstance(s, dict):
            s.pop("ownerIdHash", None)
            if isinstance(s.get("prospective"), dict):
                s["prospective"] = {k: v for k, v in s["prospective"].items() if k != "ownerIdHash"}
    return snaps


def _list_trips(user_id: Optional[str]) -> Dict[str, Any]:
    if not user_id:
        return _resp(200, {"trips": []})
    items = [{k: v for k, v in row.items() if k != "manageTokenHash"} for row in _query_user_trips(user_id)]
    items.sort(key=lambda r: float(r.get("originEpoch") or 0), reverse=True)
    return _resp(200, {"trips": items})


def _upsert_user_profile(
    user_id: Optional[str],
    email: Optional[str] = None,
    display_name: Optional[str] = None,
    default_pace: Optional[str] = None,
) -> Dict[str, Any]:
    """Create or update a persistent user record in UsersTable and return it."""
    now_iso = datetime.now(timezone.utc).isoformat()
    fallback_name = (email or "").split("@")[0] if email else "Passenger"
    if not USERS or not user_id:
        return {
            "userId": user_id or "",
            "email": email or "",
            "displayName": display_name or fallback_name,
            "defaultPace": default_pace or "normal",
            "createdAt": now_iso,
            "lastLoginAt": now_iso,
            "searchHistory": [],
        }
    try:
        existing = USERS.get_item(Key={"userId": user_id}).get("Item")
        if not existing:
            item = {
                "userId": user_id,
                "email": (email or "").strip(),
                "displayName": (display_name or fallback_name).strip()[:80],
                "defaultPace": default_pace if default_pace in PROFILE_MULTIPLIERS else "normal",
                "createdAt": now_iso,
                "lastLoginAt": now_iso,
                "searchHistory": [],
            }
            USERS.put_item(Item=_dec(item))
            return item

        updates: Dict[str, Any] = {"lastLoginAt": now_iso}
        if email and not existing.get("email"):
            updates["email"] = email.strip()
        if display_name is not None:
            cleaned = str(display_name).strip()[:80]
            if cleaned:
                updates["displayName"] = cleaned
        if default_pace is not None and default_pace in PROFILE_MULTIPLIERS:
            updates["defaultPace"] = default_pace

        USERS.update_item(
            Key={"userId": user_id},
            UpdateExpression="SET " + ", ".join(f"#{k} = :{k}" for k in updates),
            ExpressionAttributeNames={f"#{k}": k for k in updates},
            ExpressionAttributeValues=_dec({f":{k}": v for k, v in updates.items()}),
        )
        return {**existing, **updates}
    except Exception:
        return {
            "userId": user_id,
            "email": email or "",
            "displayName": display_name or fallback_name,
            "defaultPace": default_pace or "normal",
            "createdAt": now_iso,
            "lastLoginAt": now_iso,
            "searchHistory": [],
        }


def _record_search_history(user_id: Optional[str], email: Optional[str], entry: Dict[str, Any]) -> None:
    """Append a deduplicated search/journey entry (max 30) to UsersTable.searchHistory."""
    if not USERS or not user_id:
        return
    try:
        prof = _upsert_user_profile(user_id, email=email)
        hist = list(prof.get("searchHistory") or [])
        now_iso = datetime.now(timezone.utc).isoformat()
        clean_entry = {
            "id": uuid.uuid4().hex[:10],
            "searchedAt": now_iso,
            **{k: v for k, v in entry.items() if v is not None and v != ""},
        }
        sig = (
            clean_entry.get("kind"),
            clean_entry.get("leg1Train"),
            clean_entry.get("transferStn"),
            clean_entry.get("leg2Train"),
            clean_entry.get("destStn"),
            clean_entry.get("scenario"),
        )
        deduped = [
            h
            for h in hist
            if (
                h.get("kind"),
                h.get("leg1Train"),
                h.get("transferStn"),
                h.get("leg2Train"),
                h.get("destStn"),
                h.get("scenario"),
            )
            != sig
        ]
        new_hist = ([clean_entry] + deduped)[:30]
        USERS.update_item(
            Key={"userId": user_id},
            UpdateExpression="SET #h = :h, #u = :u",
            ExpressionAttributeNames={"#h": "searchHistory", "#u": "lastLoginAt"},
            ExpressionAttributeValues=_dec({":h": new_hist, ":u": now_iso}),
        )
    except Exception:
        pass


def _get_me(user_id: Optional[str], claim_email: Optional[str]) -> Dict[str, Any]:
    if not user_id:
        return _resp(401, {"error": "Unauthorized"})
    prof = _upsert_user_profile(user_id, email=claim_email)
    trips = _query_user_trips(user_id)
    trips.sort(key=lambda r: float(r.get("originEpoch") or 0), reverse=True)
    return _resp(
        200,
        {
            "profile": {
                "userId": prof.get("userId"),
                "email": prof.get("email") or claim_email or "",
                "displayName": prof.get("displayName") or "",
                "defaultPace": prof.get("defaultPace") or "normal",
                "createdAt": prof.get("createdAt"),
                "lastLoginAt": prof.get("lastLoginAt"),
            },
            "searchHistory": list(prof.get("searchHistory") or []),
            "trips": trips,
        },
    )


def _patch_me(user_id: Optional[str], claim_email: Optional[str], body: Dict[str, Any]) -> Dict[str, Any]:
    if not user_id:
        return _resp(401, {"error": "Unauthorized"})
    display_name = body.get("displayName")
    default_pace = body.get("defaultPace")
    if default_pace is not None and str(default_pace).strip().lower() not in PROFILE_MULTIPLIERS:
        return _resp(400, {"error": f"defaultPace must be one of: {', '.join(sorted(PROFILE_MULTIPLIERS))}."})
    prof = _upsert_user_profile(
        user_id,
        email=claim_email,
        display_name=str(display_name) if display_name is not None else None,
        default_pace=str(default_pace).strip().lower() if default_pace is not None else None,
    )
    return _resp(200, {"profile": prof})


def _post_me_history(user_id: Optional[str], claim_email: Optional[str], body: Dict[str, Any]) -> Dict[str, Any]:
    if not user_id:
        return _resp(401, {"error": "Unauthorized"})
    entry = {
        "kind": str(body.get("kind") or "journey")[:24],
        "mode": str(body.get("mode") or "live")[:16],
        "leg1Train": str(body.get("leg1Train") or "")[:16],
        "leg1Name": str(body.get("leg1Name") or "")[:80],
        "boardingStn": str(body.get("boardingStn") or "").upper()[:10],
        "transferStn": str(body.get("transferStn") or "").upper()[:10],
        "leg2Train": str(body.get("leg2Train") or "")[:16],
        "leg2Name": str(body.get("leg2Name") or "")[:80],
        "destStn": str(body.get("destStn") or "").upper()[:10],
        "scenario": str(body.get("scenario") or "")[:40],
        "tripId": str(body.get("tripId") or "")[:40],
    }
    _record_search_history(user_id, claim_email, entry)
    return _get_me(user_id, claim_email)


def _delete_me_history(user_id: Optional[str]) -> Dict[str, Any]:
    if not user_id:
        return _resp(401, {"error": "Unauthorized"})
    if USERS:
        try:
            USERS.update_item(
                Key={"userId": user_id},
                UpdateExpression="SET #h = :empty",
                ExpressionAttributeNames={"#h": "searchHistory"},
                ExpressionAttributeValues={":empty": []},
            )
        except Exception:
            pass
    return _resp(200, {"cleared": True, "searchHistory": []})


def _get_trip(
    trip_id: str,
    user_id: Optional[str] = None,
    transfer_index: Optional[int] = None,
    rate_key: Optional[str] = None,
) -> Dict[str, Any]:
    raw_t = TRIPS.get_item(Key={"tripId": trip_id}).get("Item")
    if not raw_t:
        return _resp(404, {"error": "Trip not found"})
    if not _is_owner(raw_t, user_id):
        return _resp(403, {"error": "Forbidden"})
    t = {k: v for k, v in raw_t.items() if k != "manageTokenHash"}
    rl_key = rate_key or user_id

    snaps = _fetch_latest_snapshots(trip_id)
    alerts = [s for s in snaps if s.get("alert")]
    transfers = t.get("transfers") if isinstance(t.get("transfers"), list) else []
    legs = t.get("legs") if isinstance(t.get("legs"), list) else []

    if len(transfers) > 1 and len(legs) >= len(transfers) + 1:
        transfer_recs: List[Dict[str, Any]] = []
        for idx, tr in enumerate(transfers):
            view = {
                **t,
                "transferStn": tr.get("station", t["transferStn"]),
                "destStn": tr.get("destStn", t.get("destStn")),
                "arrMinOfDay": tr.get("arrMinOfDay", t["arrMinOfDay"]),
                "mctMin": tr.get("mctMin", t["mctMin"]),
                "leg1": legs[idx],
                "leg2": legs[idx + 1],
                "mu": tr.get("mu") if idx > 0 else t.get("mu"),
                "sigma": tr.get("sigma") if idx > 0 else t.get("sigma"),
                "uncertaintyLevel": tr.get("uncertaintyLevel", t.get("uncertaintyLevel")),
                "leg1DataStatus": tr.get("leg1DataStatus", t.get("leg1DataStatus")),
            }
            transfer_recs.append(_lookup_recommendations(view, user_id=rl_key).to_dict())
        if transfer_index is not None and 0 <= transfer_index < len(transfers):
            sel_idx = transfer_index
        else:
            sel_idx = max(
                range(len(transfers)),
                key=lambda i: (
                    _OVERALL_STATE_RANK.get(str(transfers[i].get("state", "UNKNOWN")), 0),
                    float(transfers[i]["riskScore"]) if transfers[i].get("riskScore") is not None else -1.0,
                ),
            )
        sel_rec = transfer_recs[sel_idx]
        return _resp(
            200,
            {
                "trip": t,
                "snapshots": snaps,
                "alerts": alerts,
                "options": sel_rec.get("options", []),
                "recommendations": sel_rec,
                "transferRecommendations": transfer_recs,
                "selectedTransferIndex": sel_idx,
            },
        )

    rec = _lookup_recommendations(t, user_id=rl_key)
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


def _explain_trip_route(
    trip_id: str,
    body: Dict[str, Any],
    user_id: Optional[str] = None,
    rate_key: Optional[str] = None,
) -> Dict[str, Any]:
    t = TRIPS.get_item(Key={"tripId": trip_id}).get("Item")
    if not t:
        return _resp(404, {"error": "Trip not found"})
    if not _is_owner(t, user_id):
        return _resp(403, {"error": "Forbidden"})
    rl_key = rate_key or user_id
    rec = _lookup_recommendations(t, user_id=rl_key)
    question = str(body.get("question") or "")[:500]
    raw_history = body.get("history")
    history = []
    if isinstance(raw_history, list):
        for m in raw_history[-6:]:
            if isinstance(m, dict) and m.get("text"):
                history.append(
                    {
                        "role": "assistant" if str(m.get("role")) == "assistant" else "user",
                        "text": str(m.get("text"))[:300],
                    }
                )
    return _resp(
        200,
        explain_trip(
            _clean(t),
            rec.options,
            question=question,
            recommendations=rec.to_dict(),
            history=history or None,
        ),
    )


def _tick_trip_route(
    trip_id: str,
    user_id: Optional[str] = None,
    trip_token: Optional[str] = None,
    rate_key: Optional[str] = None,
) -> Dict[str, Any]:
    if not user_id and not _check_rate_limit("trip_mutate", rate_key or user_id, _env_int("MAX_TRIP_MUTATE_PER_MIN", MAX_TRIP_MUTATE_PER_MIN)):
        return _resp(429, {"error": "Too many trip update requests. Please wait a minute."})
    t = TRIPS.get_item(Key={"tripId": trip_id}).get("Item")
    if not t:
        return _resp(404, {"error": "Trip not found"})
    if not _can_mutate_trip(t, user_id, trip_token):
        return _resp(403, {"error": "Forbidden"})
    res = _invoke_evaluator(trip_id, trigger="manual")
    return _resp(200, res)


def _patch_trip(
    trip_id: str,
    body: Dict[str, Any],
    user_id: Optional[str] = None,
    trip_token: Optional[str] = None,
    rate_key: Optional[str] = None,
) -> Dict[str, Any]:
    if not user_id and not _check_rate_limit("trip_mutate", rate_key or user_id, _env_int("MAX_TRIP_MUTATE_PER_MIN", MAX_TRIP_MUTATE_PER_MIN)):
        return _resp(429, {"error": "Too many trip update requests. Please wait a minute."})
    existing = TRIPS.get_item(Key={"tripId": trip_id}).get("Item")
    if not existing:
        return _resp(404, {"error": "Trip not found"})
    if not _can_mutate_trip(existing, user_id, trip_token):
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
        emit_dynamodb_error("TripsTable", "patch_trip_update", exc, service="fogmode-tripapi")
        raise
    return _resp(200, {"tripId": trip_id, "updated": allowed})


def _delete_trip(
    trip_id: str,
    user_id: Optional[str] = None,
    trip_token: Optional[str] = None,
    rate_key: Optional[str] = None,
) -> Dict[str, Any]:
    if not user_id and not _check_rate_limit("trip_mutate", rate_key or user_id, _env_int("MAX_TRIP_MUTATE_PER_MIN", MAX_TRIP_MUTATE_PER_MIN)):
        return _resp(429, {"error": "Too many trip update requests. Please wait a minute."})
    existing = TRIPS.get_item(Key={"tripId": trip_id}).get("Item")
    if not existing:
        return _resp(404, {"error": "Trip not found"})
    if not _can_mutate_trip(existing, user_id, trip_token):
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
        emit_dynamodb_error("TripsTable", "delete_trip_update", exc, service="fogmode-tripapi")
        raise
    try:
        scheduler.delete_schedule(Name=f"fog-{trip_id}", GroupName="default")
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code != "ResourceNotFoundException":
            emit_metrics({"SchedulerOperationFailure": 1}, dimensions={"Service": "fogmode-tripapi"})
            log_event(
                severity="WARN",
                service="fogmode-tripapi",
                operation="scheduler_delete",
                outcome="failure",
                error_category=categorize_error(exc),
                fields={"tripId": trip_id, "errorCode": code},
            )
    if existing.get("email"):
        rm_status = remove_trip_from_email_subscription(sns, ALERT_TOPIC_ARN, str(existing["email"]), trip_id)
        if rm_status == "error":
            emit_metrics({"SnsCleanupFailure": 1}, dimensions={"Service": "fogmode-tripapi"})
    return _resp(200, {"tripId": trip_id, "status": "ENDED"})


def _resolve_station_coords_from_trip(trip: Dict[str, Any], stn: str) -> Tuple[Optional[float], Optional[float], Optional[str]]:
    """Extract `(lat, lon, name)` for `stn` from a trip's leg routeCoords or mapStops."""
    leg_objs: List[Any] = []
    for k in ("leg1", "leg2"):
        if isinstance(trip.get(k), dict):
            leg_objs.append(trip[k])
    if isinstance(trip.get("legs"), list):
        leg_objs.extend(trip["legs"])
    for leg in leg_objs:
        if not isinstance(leg, dict):
            continue
        rc = leg.get("routeCoords")
        if isinstance(rc, dict) and isinstance(rc.get(stn), dict):
            entry = rc[stn]
            if entry.get("lat") is not None and entry.get("lon") is not None:
                return float(entry["lat"]), float(entry["lon"]), str(entry.get("name") or stn)
        for st in leg.get("mapStops") or []:
            if isinstance(st, dict) and str(st.get("code", "")).upper() == stn:
                if st.get("lat") is not None and st.get("lon") is not None:
                    return float(st["lat"]), float(st["lon"]), str(st.get("name") or stn)
    return None, None, None


def _hotels_route(event: Dict[str, Any], user_id: Optional[str], rate_key: Optional[str] = None) -> Dict[str, Any]:
    from common.hotels import DEFAULT_LIMIT, DEFAULT_RADIUS_M, find_nearby_hotels

    path_params = event.get("pathParameters") or {}
    qs = event.get("queryStringParameters") or {}
    stn = str(path_params.get("station", "")).strip().upper()
    if not stn or not _STATION_RE.fullmatch(stn):
        return _resp(400, {"error": "Valid station code is required (2-10 alphanumeric characters)."})

    radius = DEFAULT_RADIUS_M
    if "radius" in qs and qs["radius"] is not None and str(qs["radius"]).strip() != "":
        try:
            radius = int(str(qs["radius"]).strip())
        except ValueError:
            return _resp(400, {"error": "radius must be an integer (meters)."})
    limit = DEFAULT_LIMIT
    if "limit" in qs and qs["limit"] is not None and str(qs["limit"]).strip() != "":
        try:
            limit = int(str(qs["limit"]).strip())
        except ValueError:
            return _resp(400, {"error": "limit must be an integer."})

    # Never accept arbitrary client-supplied lat/lon (prevents open Overpass proxy abuse).
    stations = load_stations()
    lat: Optional[float] = None
    lon: Optional[float] = None
    stn_name: Optional[str] = None
    if stn in stations:
        lat = float(stations[stn]["lat"])
        lon = float(stations[stn]["lon"])
        stn_name = str(stations[stn].get("name") or stn)
    else:
        trip_id = str(qs.get("tripId") or "").strip()
        if trip_id:
            if trip_id.startswith(RATE_LIMIT_PREFIX):
                return _resp(404, {"error": "Trip not found"})
            trip_item = TRIPS.get_item(Key={"tripId": trip_id}).get("Item")
            if not trip_item:
                return _resp(404, {"error": "Trip not found"})
            if not _is_owner(trip_item, user_id):
                return _resp(403, {"error": "Forbidden"})
            lat, lon, stn_name = _resolve_station_coords_from_trip(_clean(trip_item), stn)

    if lat is None or lon is None:
        return _resp(200, find_nearby_hotels(stn, None, None, station_name=stn_name, radius_m=radius, limit=limit))

    if not _check_overpass_rate_limit(rate_key or user_id):
        return _resp(429, {"error": "Too many nearby hotel lookup requests. Please wait a minute."})

    return _resp(200, find_nearby_hotels(stn, lat, lon, station_name=stn_name, radius_m=radius, limit=limit))


def _list_scenarios() -> Dict[str, Any]:
    items = []
    for p in sorted(SCENARIO_DIR.glob("*.json")):
        with p.open("r", encoding="utf-8") as fh:
            d = json.load(fh)
        items.append({"name": d["name"], "title": d.get("title", d["name"]), "description": d.get("description", "")})
    return _resp(200, {"scenarios": items, "stations": load_stations()})


def handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    start_mono = time.monotonic()
    req_id = extract_request_id(event, context)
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
        rate_key = _extract_rate_key(event, user_id)
        trip_token = _extract_trip_token(event)

        raw_body = event.get("body")
        if raw_body:
            if isinstance(raw_body, str) and len(raw_body.encode("utf-8")) > 65_536:
                return _resp(413, {"error": "Request body too large (max 64 KB)."})
            try:
                body = json.loads(raw_body)
            except (ValueError, TypeError):
                return _resp(400, {"error": "Request body must be valid JSON."})
            if not isinstance(body, dict):
                return _resp(400, {"error": "Request body must be a JSON object."})
        else:
            body = {}

        if method == "GET" and path.startswith("/weather/"):
            stn = str(path_params.get("station", "")).strip().upper()
            if not _STATION_RE.fullmatch(stn):
                return _resp(400, {"error": "Valid station code is required (2-10 alphanumeric characters)."})
            return _resp(200, get_corridor_fog(stn, enable_live=True))
        if method == "GET" and path.startswith("/hotels/"):
            return _hotels_route(event, user_id=user_id, rate_key=rate_key)
        if method == "GET" and path.startswith("/railradar/train/"):
            from common.railradar import fetch_live_train, fetch_train_schedule

            tno = str(path_params.get("number", "")).strip()
            if not tno or not _TRAIN_NO_RE.fullmatch(tno):
                return _resp(400, {"error": "Valid train number is required (3-10 alphanumeric characters)."})
            if not _check_railradar_rate_limit(rate_key):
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
            if user_id:
                _record_search_history(
                    user_id,
                    claim_email,
                    {
                        "kind": "train_lookup",
                        "mode": "live",
                        "leg1Train": str(sched.get("number") or tno),
                        "leg1Name": str(sched.get("name") or ""),
                        "boardingStn": str(sched.get("source") or ""),
                        "destStn": str(sched.get("destination") or ""),
                    },
                )
            return _resp(200, sched)
        if method == "GET" and path == "/me":
            return _get_me(user_id, claim_email)
        if method == "PATCH" and path == "/me":
            return _patch_me(user_id, claim_email, body)
        if method == "POST" and path == "/me/history":
            return _post_me_history(user_id, claim_email, body)
        if method == "DELETE" and path == "/me/history":
            return _delete_me_history(user_id)
        if method == "GET" and path == "/trips":
            return _list_trips(user_id)
        if method == "POST" and path == "/trips":
            return _create_trip(
                body,
                user_id=user_id,
                claim_email=claim_email,
                access_token=_extract_bearer_token(event),
                rate_key=rate_key,
            )
        if "id" in path_params and str(path_params["id"]).startswith(RATE_LIMIT_PREFIX):
            return _resp(404, {"error": "Trip not found"})
        if method == "GET" and "id" in path_params and not path.endswith("/tick"):
            qs = event.get("queryStringParameters") or {}
            ti = None
            if qs.get("transferIndex") not in (None, ""):
                try:
                    ti = int(str(qs["transferIndex"]).strip())
                except ValueError:
                    return _resp(400, {"error": "transferIndex must be an integer."})
            return _get_trip(path_params["id"], user_id=user_id, transfer_index=ti, rate_key=rate_key)
        if method == "PATCH" and "id" in path_params:
            return _patch_trip(path_params["id"], body, user_id=user_id, trip_token=trip_token, rate_key=rate_key)
        if method == "DELETE" and "id" in path_params:
            return _delete_trip(path_params["id"], user_id=user_id, trip_token=trip_token, rate_key=rate_key)
        if method == "POST" and "id" in path_params and path.endswith("/tick"):
            return _tick_trip_route(path_params["id"], user_id=user_id, trip_token=trip_token, rate_key=rate_key)
        if method == "POST" and "id" in path_params and path.endswith("/explain"):
            return _explain_trip_route(path_params["id"], body, user_id=user_id, rate_key=rate_key)
        return _resp(404, {"error": f"Unknown route {method} {path}"})
    except Exception as exc:
        dur_ms = (time.monotonic() - start_mono) * 1000.0
        if method == "POST" and path == "/trips":
            emit_metrics({"TripCreateFailure": 1}, dimensions={"Service": "fogmode-tripapi"})
        # Log only non-sensitive metadata (never headers, tokens, or raw request body)
        log_event(
            severity="ERROR",
            service="fogmode-tripapi",
            operation="http_request",
            request_id=req_id,
            outcome="failure",
            error_category=categorize_error(exc),
            duration_ms=dur_ms,
            fields={"msg": "tripapi_unhandled_error", "method": method, "path": path, "errType": type(exc).__name__},
        )
        return _resp(500, {"error": "Internal server error"})
