"""Live Indian Railways data adapter for RailRadar (https://api.railradar.in/v1).

Reads the API key from RAILRADAR_API_KEY or AWS SSM Parameter Store (/fogmode/railradar_api_key)
and caches responses in memory to stay well within the free-tier monthly quota.
"""
from __future__ import annotations

import json
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from math import isfinite
from typing import Any, Dict, List, Optional, Tuple

from common.fogmode_risk import normalize_train_status
from common.http_retry import urlopen_with_retry
from common.observability import categorize_error, emit_metrics, log_event

BASE_URL = "https://api.railradar.in/v1"
LIVE_CACHE_TTL_S = 300.0      # 5 minutes per live train query
STATIC_CACHE_TTL_S = 43200.0  # 12 hours for schedules & trains-between

_API_KEY_CACHE: Optional[str] = None
_RESP_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}


def _reject_non_finite_constant(val: str) -> Any:
    raise ValueError(f"Non-finite JSON constant rejected: {val}")


def _finite_float_opt(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if isfinite(f) else None


def _get_api_key() -> str:
    global _API_KEY_CACHE
    env_key = os.environ.get("RAILRADAR_API_KEY", "").strip()
    if env_key:
        return env_key
    if _API_KEY_CACHE:
        return _API_KEY_CACHE
    param_name = os.environ.get("RAILRADAR_SSM_PARAM", "/fogmode/railradar_api_key")
    try:
        import boto3

        ssm = boto3.client("ssm", region_name=os.environ.get("AWS_REGION", "ap-south-1"))
        val = ssm.get_parameter(Name=param_name, WithDecryption=True)["Parameter"]["Value"].strip()
        _API_KEY_CACHE = val
        return val
    except Exception:
        return ""


def _get_json(path: str, ttl_s: float = LIVE_CACHE_TTL_S, timeout_s: float = 6.0) -> Optional[Dict[str, Any]]:
    now = time.time()
    cached = _RESP_CACHE.get(path)
    if cached and (now - cached[0]) < ttl_s:
        return cached[1]

    key = _get_api_key()
    if not key:
        emit_metrics({"ProviderRequestFailure": 1}, dimensions={"Provider": "railradar"})
        log_event(
            severity="WARN",
            service="fogmode-common",
            operation="railradar_fetch",
            outcome="failure",
            error_category="auth",
            fields={"reason": "missing_api_key"},
        )
        return None

    url = f"{BASE_URL}{path}"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            "User-Agent": "FogMode/1.0",
        },
    )
    t0 = time.monotonic()
    attempts = 1
    try:
        raw_bytes, attempts = urlopen_with_retry(req, timeout_s=timeout_s, max_retries=1)
        payload = json.loads(raw_bytes.decode("utf-8"), parse_constant=_reject_non_finite_constant)
        dur_ms = (time.monotonic() - t0) * 1000.0
        if isinstance(payload, dict) and payload.get("success") and isinstance(payload.get("data"), dict):
            _RESP_CACHE[path] = (now, payload["data"])
            emit_metrics(
                {"ProviderRequestSuccess": 1, "ProviderLatency": dur_ms},
                dimensions={"Provider": "railradar"},
                units={"ProviderRequestSuccess": "Count", "ProviderLatency": "Milliseconds"},
            )
            return payload["data"]
        emit_metrics(
            {"ProviderRequestFailure": 1, "ProviderLatency": dur_ms},
            dimensions={"Provider": "railradar"},
            units={"ProviderRequestFailure": "Count", "ProviderLatency": "Milliseconds"},
        )
        log_event(
            severity="WARN",
            service="fogmode-common",
            operation="railradar_fetch",
            outcome="failure",
            error_category="upstream_error",
            duration_ms=dur_ms,
            fields={"reason": "unsuccessful_payload"},
        )
        return None
    except Exception as exc:
        dur_ms = (time.monotonic() - t0) * 1000.0
        emit_metrics(
            {"ProviderRequestFailure": 1, "ProviderLatency": dur_ms},
            dimensions={"Provider": "railradar"},
            units={"ProviderRequestFailure": "Count", "ProviderLatency": "Milliseconds"},
        )
        log_event(
            severity="WARN",
            service="fogmode-common",
            operation="railradar_fetch",
            outcome="failure",
            error_category=categorize_error(exc),
            duration_ms=dur_ms,
            fields={"errorType": type(exc).__name__, "attempts": getattr(exc, "_http_attempts", attempts)},
        )
        return None


def _parse_iso_epoch(ts: Optional[str]) -> Optional[float]:
    if not ts or not isinstance(ts, str):
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _hhmm_to_min(val: Optional[str]) -> Optional[int]:
    if not val or not isinstance(val, str) or ":" not in val:
        return None
    try:
        hh, mm = val.strip().split(":")[:2]
        h_i, m_i = int(hh), int(mm)
        if h_i < 0 or h_i >= 24 or m_i < 0 or m_i >= 60:
            return None
        return h_i * 60 + m_i
    except ValueError:
        return None


def fetch_live_train(
    train_no: str,
    date_str: str,
    transfer_stn: str,
    now_min: float,
    now_epoch: float,
    origin_epoch: float,
    leg: str = "leg1",
) -> Optional[Dict[str, Any]]:
    """Fetch real-time train status from RailRadar and normalize into Fog Mode report format."""
    tno = urllib.parse.quote(str(train_no).strip(), safe="")
    qs = f"?date={urllib.parse.quote(str(date_str).strip(), safe='')}" if date_str else ""
    data = _get_json(f"/trains/{tno}/live{qs}", ttl_s=LIVE_CACHE_TTL_S)
    if not data:
        return None

    raw_status = str(data.get("status", "")).lower()
    if "cancel" in raw_status:
        train_status = "CANCELLED"
    elif "short" in raw_status or "terminat" in raw_status:
        train_status = "SHORT_TERMINATED"
    else:
        train_status = None

    updated_epoch = _parse_iso_epoch(data.get("lastUpdatedAt")) or now_epoch
    t_min = max(0.0, (updated_epoch - origin_epoch) / 60.0)

    stn_code = str(transfer_stn).strip().upper()
    route = data.get("route") or []
    halt = next(
        (s for s in route if str(s.get("stationCode", "")).upper() == stn_code),
        None,
    )

    delay: Optional[float] = None
    run_left: Optional[float] = None
    provenance = "observed"
    platform = None
    scheduled_time: Optional[str] = None
    actual_time: Optional[str] = None

    if halt:
        platform = halt.get("platform")
        provenance = str(halt.get("provenance") or ("observed" if data.get("isLive") else "estimated"))
        if leg in ("leg1", "arrival"):
            raw_d = halt.get("delayArrival")
            sched_iso = halt.get("scheduledArrival") or halt.get("scheduledDeparture")
            actual_iso = halt.get("actualArrival") or halt.get("actualDeparture")
        else:
            raw_d = halt.get("delayDeparture") if halt.get("delayDeparture") is not None else halt.get("delayArrival")
            sched_iso = halt.get("scheduledDeparture") or halt.get("scheduledArrival")
            actual_iso = halt.get("actualDeparture") or halt.get("actualArrival")
        scheduled_time = str(sched_iso) if sched_iso else None
        actual_time = str(actual_iso) if actual_iso else None
        if raw_d is not None:
            delay = _finite_float_opt(raw_d)
        sched_epoch = _parse_iso_epoch(sched_iso)
        if sched_epoch is not None:
            run_left = max(0.0, (sched_epoch - updated_epoch) / 60.0)

    if delay is None and data.get("delayMinutes") is not None:
        delay = _finite_float_opt(data["delayMinutes"])
    # Do not fabricate a default run_left (e.g. 60.0) when scheduled arrival is unavailable;
    # leave None so the risk engine marks run_left_missing honestly.

    norm_status = normalize_train_status(train_status, has_delay=delay is not None)
    cur_loc = data.get("currentLocation") or {}
    cur_code = str(cur_loc.get("stationCode") or "").upper()
    cur_lat = _finite_float_opt(cur_loc.get("lat"))
    cur_lon = _finite_float_opt(cur_loc.get("lng") if cur_loc.get("lng") is not None else cur_loc.get("lon"))
    if (cur_lat is None or cur_lon is None) and cur_code:
        # Look up exact GPS from cached full schedule (zero extra API call if already cached)
        sched_cached = _RESP_CACHE.get(f"/trains/{tno}")
        if sched_cached:
            for st_row in sched_cached[1].get("route") or []:
                st_obj = st_row.get("station") or {}
                if str(st_obj.get("code") or "").upper() == cur_code:
                    cur_lat = _finite_float_opt(st_obj.get("lat"))
                    cur_lon = _finite_float_opt(st_obj.get("lng"))
                    break

    return {
        "t_min": round(t_min, 2) if isfinite(t_min) else round(max(0.0, float(now_min)), 2),
        "delay_min": delay,
        "run_left_min": round(run_left, 1) if run_left is not None and isfinite(run_left) else None,
        "status": norm_status,
        "source": "railradar-live",
        "provider": "railradar",
        "is_live": bool(data.get("isLive")),
        "kind": "observed" if provenance == "observed" else "estimated",
        "train_name": data.get("trainName"),
        "platform": platform,
        "platform_source": "railradar-live" if platform is not None else None,
        "scheduled_time": scheduled_time,
        "actual_time": actual_time,
        "current_station": cur_loc.get("stationCode"),
        "current_station_name": cur_loc.get("stationName"),
        "current_lat": cur_lat,
        "current_lon": cur_lon,
        "speed_kmh": _finite_float_opt(cur_loc.get("speedKmh")),
        "last_updated_at": data.get("lastUpdatedAt"),
        "fetched_at": datetime.fromtimestamp(now_epoch, tz=timezone.utc).isoformat(),
    }


def _live_train_cache_path(train_no: str, date_str: Optional[str]) -> str:
    tno = urllib.parse.quote(str(train_no).strip(), safe="")
    qs = f"?date={urllib.parse.quote(str(date_str).strip(), safe='')}" if date_str else ""
    return f"/trains/{tno}/live{qs}"


def is_live_train_cached(train_no: str, date_str: Optional[str] = None) -> bool:
    """Return True if a live-train payload is currently warm in the local TTL cache."""
    if not str(train_no or "").strip():
        return False
    cached = _RESP_CACHE.get(_live_train_cache_path(train_no, date_str))
    return bool(cached and (time.time() - cached[0]) < LIVE_CACHE_TTL_S)


def get_cached_live_train(
    train_no: str,
    date_str: Optional[str],
    transfer_stn: str,
    *,
    now_epoch: Optional[float] = None,
    leg: str = "leg2",
) -> Optional[Dict[str, Any]]:
    """Return normalized live train status ONLY if already warm in `_RESP_CACHE` (zero API quota).

    Includes explicit `stale_min` computed from `lastUpdatedAt` vs `now_epoch` so callers such as
    `recommend.py` can evaluate staleness and clock skew without requiring a trip `origin_epoch`.
    """
    if not str(train_no or "").strip():
        return None
    path = _live_train_cache_path(train_no, date_str)
    now_ep = time.time() if now_epoch is None else float(now_epoch)
    cached = _RESP_CACHE.get(path)
    if not cached or (now_ep - cached[0]) >= LIVE_CACHE_TTL_S or (time.time() - cached[0]) >= LIVE_CACHE_TTL_S:
        return None
    rep = fetch_live_train(
        train_no=str(train_no).strip(),
        date_str=str(date_str or "").strip(),
        transfer_stn=transfer_stn,
        now_min=0.0,
        now_epoch=now_ep,
        origin_epoch=now_ep,
        leg=leg,
    )
    if rep is None:
        return None
    updated_ep = _parse_iso_epoch(rep.get("last_updated_at"))
    if updated_ep is not None:
        rep["stale_min"] = round((now_ep - updated_ep) / 60.0, 2)
    else:
        rep["stale_min"] = round(max(0.0, (now_ep - cached[0]) / 60.0), 2)
    return rep


def fetch_train_schedule(train_no: str) -> Optional[Dict[str, Any]]:
    """Fetch real train schedule & stops from RailRadar (12-hour cache)."""
    tno = urllib.parse.quote(str(train_no).strip(), safe="")
    data = _get_json(f"/trains/{tno}", ttl_s=STATIC_CACHE_TTL_S)
    if not data:
        return None
    train_info = data.get("train") or {}
    halts = []
    all_points = []
    for stop in data.get("route") or []:
        st = stop.get("station") or {}
        if st.get("code") and st.get("lat") is not None and st.get("lng") is not None:
            all_points.append({"code": str(st["code"]).upper(), "lat": float(st["lat"]), "lon": float(st["lng"])})
        if not stop.get("isHalt"):
            continue
        halts.append(
            {
                "code": st.get("code"),
                "name": st.get("name"),
                "lat": st.get("lat"),
                "lon": st.get("lng"),
                "arrival": stop.get("arrival"),
                "departure": stop.get("departure"),
                "day": stop.get("arrivalDay") or stop.get("departureDay") or 1,
                "platform": stop.get("platform"),
            }
        )
    return {
        "number": train_info.get("number", train_no),
        "name": train_info.get("name", ""),
        "type": train_info.get("type", ""),
        "source": (train_info.get("source") or {}).get("code"),
        "destination": (train_info.get("destination") or {}).get("code"),
        "halts": halts,
        "routePoints": all_points,
    }


def is_trains_between_cached(from_stn: str, to_stn: str) -> bool:
    """Return True if the RailRadar trains-between response is warm in the local TTL cache."""
    f_code = urllib.parse.quote(str(from_stn or "").strip().upper(), safe="")
    t_code = urllib.parse.quote(str(to_stn or "").strip().upper(), safe="")
    if not f_code or not t_code:
        return False
    cached = _RESP_CACHE.get(f"/trains/between/{f_code}/{t_code}")
    return bool(cached and (time.time() - cached[0]) < STATIC_CACHE_TTL_S)


def recommend_trains_between(
    from_stn: str,
    to_stn: str,
    eta_min_of_day: float,
    mct_min: float,
    exclude_train: Optional[str] = None,
    k: int = 3,
    base_date: Optional[str] = None,
    status_lookup: Optional[Any] = None,
    now_min: Optional[float] = None,
    feeder_eta_uncertain: bool = False,
    rank_weights: Optional[Dict[str, float]] = None,
    suppress_next_day_if_same_day: bool = False,
):
    """Fetch and normalize RailRadar trains-between through `common.recommend`.

    Returns a `RecommendationResult` with full schema parity, deduplication,
    malformed-row counting, midnight/multi-day rollover, and composite ranking.
    Never fetches live status for every candidate; unverified candidates stay
    explicitly unverified (`statusVerified=False`, `operationalStatus="UNKNOWN"`).
    """
    from common.recommend import DEFAULT_SAFETY_MARGIN_MIN, RecommendationResult, normalize_and_recommend_rows

    f_code_raw = str(from_stn or "").strip().upper()
    t_code_raw = str(to_stn or "").strip().upper()
    eta_f = _finite_float_opt(eta_min_of_day)
    mct_f = _finite_float_opt(mct_min)
    if eta_f is None or mct_f is None or mct_f < 0.0:
        return RecommendationResult(
            station=f_code_raw,
            destination=t_code_raw or None,
            coverageStatus="UNAVAILABLE",
            source="railradar-live",
            isDemoTimetable=False,
            emptyReason="invalid_eta_or_mct",
            explanation="Backup train recommendations could not be calculated because arrival ETA or transfer time is invalid.",
            warnings=["Invalid arrival ETA or minimum connection time."],
        )

    f_code = urllib.parse.quote(f_code_raw, safe="")
    t_code = urllib.parse.quote(t_code_raw, safe="")
    data = _get_json(f"/trains/between/{f_code}/{t_code}", ttl_s=STATIC_CACHE_TTL_S)
    if not data or not isinstance(data.get("trains"), list):
        return RecommendationResult(
            station=f_code_raw,
            destination=t_code_raw or None,
            coverageStatus="UNAVAILABLE",
            source="railradar-live",
            isDemoTimetable=False,
            emptyReason="railradar_unavailable",
            explanation=f"Live schedule lookup from {f_code_raw} to {t_code_raw} is currently unavailable.",
            warnings=["RailRadar trains-between endpoint returned no data."],
        )

    raw_rows: List[Dict[str, Any]] = []
    pre_malformed = 0
    for row in data["trains"]:
        if not isinstance(row, dict):
            pre_malformed += 1
            continue
        tr = row.get("train")
        frm = row.get("from")
        to = row.get("to")
        if not isinstance(tr, dict) or not isinstance(frm, dict):
            pre_malformed += 1
            continue
        to = to if isinstance(to, dict) else {}
        tno = str(tr.get("number", "")).strip()
        dep_min = _hhmm_to_min(frm.get("departure"))
        if not tno or dep_min is None or dep_min < 0 or dep_min >= 1440:
            pre_malformed += 1
            continue
        name = str(tr.get("name") or tno).strip() or tno
        dest_code = str(to.get("code") or t_code_raw).strip().upper()
        raw_rows.append(
            {
                "station": f_code_raw,
                "train": tno,
                "name": name,
                "depMin": dep_min,
                "destination": dest_code,
                "stops": [t_code_raw] if t_code_raw and dest_code != t_code_raw else [],
                "isDemo": False,
                "arrLabel": str(to.get("arrival") or ""),
                "durationMin": row.get("duration"),
                "runningDays": row.get("runningDays") or row.get("runDays") or tr.get("runningDays") or tr.get("runDays") or tr.get("daysOfRun"),
            }
        )

    return normalize_and_recommend_rows(
        raw_rows=raw_rows,
        station=f_code_raw,
        eta_min_of_day=eta_f,
        mct_min=mct_f,
        destination=t_code_raw or None,
        exclude_train=exclude_train,
        k=k,
        safety_margin_min=DEFAULT_SAFETY_MARGIN_MIN,
        status_lookup=status_lookup,
        now_min=now_min,
        base_date=base_date,
        source="railradar-live",
        is_demo_timetable=False,
        feeder_eta_uncertain=feeder_eta_uncertain,
        pre_malformed_count=pre_malformed,
        rank_weights=rank_weights,
        suppress_next_day_if_same_day=suppress_next_day_if_same_day,
        coverage_status_override="LIVE_RAILRADAR",
        kind_override="live-timetable",
        include_legacy_flags=True,
        extra_warnings=["Verify live seat availability and platform changes on official IRCTC/NTES channels."],
    )


def fetch_trains_between(
    from_stn: str,
    to_stn: str,
    eta_min_of_day: float,
    mct_min: float,
    exclude_train: Optional[str] = None,
    k: int = 3,
    base_date: Optional[str] = None,
    status_lookup: Optional[Any] = None,
    now_min: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Backward-compatible list wrapper around `recommend_trains_between`."""
    return recommend_trains_between(
        from_stn=from_stn,
        to_stn=to_stn,
        eta_min_of_day=eta_min_of_day,
        mct_min=mct_min,
        exclude_train=exclude_train,
        k=k,
        base_date=base_date,
        status_lookup=status_lookup,
        now_min=now_min,
    ).options
