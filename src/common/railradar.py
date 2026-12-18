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
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            payload = json.loads(resp.read().decode("utf-8"), parse_constant=_reject_non_finite_constant)
        if isinstance(payload, dict) and payload.get("success") and isinstance(payload.get("data"), dict):
            _RESP_CACHE[path] = (now, payload["data"])
            return payload["data"]
        return None
    except Exception:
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
    if not val or ":" not in val:
        return None
    try:
        hh, mm = val.strip().split(":")[:2]
        return int(hh) * 60 + int(mm)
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

    if halt:
        platform = halt.get("platform")
        provenance = str(halt.get("provenance") or ("observed" if data.get("isLive") else "estimated"))
        if leg == "leg1":
            raw_d = halt.get("delayArrival")
            sched_iso = halt.get("scheduledArrival") or halt.get("scheduledDeparture")
        else:
            raw_d = halt.get("delayDeparture") if halt.get("delayDeparture") is not None else halt.get("delayArrival")
            sched_iso = halt.get("scheduledDeparture") or halt.get("scheduledArrival")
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
        "kind": "observed" if provenance == "observed" else "estimated",
        "train_name": data.get("trainName"),
        "platform": platform,
        "current_station": cur_loc.get("stationCode"),
        "current_station_name": cur_loc.get("stationName"),
        "current_lat": cur_lat,
        "current_lon": cur_lon,
        "speed_kmh": _finite_float_opt(cur_loc.get("speedKmh")),
        "last_updated_at": data.get("lastUpdatedAt"),
    }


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


def fetch_trains_between(
    from_stn: str,
    to_stn: str,
    eta_min_of_day: float,
    mct_min: float,
    exclude_train: Optional[str] = None,
    k: int = 3,
) -> List[Dict[str, Any]]:
    """Fetch real catchable connecting trains between two stations from RailRadar.

    Handles midnight and multi-day delays (`eta_min_of_day >= 1440`) and emits keys
    compatible with `common.recommend` (`isDemoData`, `statusVerified`,
    `isConfirmedService`, `dayOffset`) while retaining legacy `isDemo`/`verified`.
    """
    eta_f = _finite_float_opt(eta_min_of_day)
    mct_f = _finite_float_opt(mct_min)
    if eta_f is None or mct_f is None or mct_f < 0.0:
        return []
    f_code = urllib.parse.quote(str(from_stn).strip().upper(), safe="")
    t_code = urllib.parse.quote(str(to_stn).strip().upper(), safe="")
    data = _get_json(f"/trains/between/{f_code}/{t_code}", ttl_s=STATIC_CACHE_TTL_S)
    if not data:
        return []

    eta_int = int(eta_f)
    earliest = int(eta_f + mct_f)
    base_day = earliest // 1440
    excl = str(exclude_train).strip() if exclude_train else None
    candidates: List[Dict[str, Any]] = []
    safety_margin = 15.0

    for row in data.get("trains") or []:
        tr = row.get("train") or {}
        frm = row.get("from") or {}
        to = row.get("to") or {}
        tno = str(tr.get("number", "")).strip()
        if not tno or (excl and tno == excl):
            continue
        dep_min = _hhmm_to_min(frm.get("departure"))
        if dep_min is None:
            continue
        # Handle midnight and multi-day rollover within the next 18 hours
        adj_dep = base_day * 1440 + dep_min
        if adj_dep < earliest:
            adj_dep += 1440
        day_offset = adj_dep // 1440
        wait = adj_dep - eta_int
        margin = adj_dep - earliest
        if margin < 0 or wait > 1080:
            continue
        dep_str = str(frm.get("departure") or "")
        dep_label = f"{dep_str} (+{day_offset}d)" if day_offset > 0 and dep_str else dep_str
        candidates.append(
            {
                "train": tno,
                "name": tr.get("name", tno),
                "destination": to.get("code", to_stn),
                "depMin": dep_min,
                "depLabel": dep_label,
                "arrLabel": to.get("arrival", ""),
                "dayOffset": day_offset,
                "nextDay": day_offset > 0,
                "durationMin": row.get("duration"),
                "waitMin": wait,
                "marginOverMctMin": margin,
                "mctMin": round(mct_f, 1),
                "recommendedSafetyMarginMin": safety_margin,
                "marginStatus": "COMFORTABLE" if margin >= safety_margin else "TIGHT",
                "isDemo": False,
                "isDemoData": False,
                "verified": False,
                "statusVerified": False,
                "statusStale": False,
                "statusClockSkew": False,
                "isConfirmedService": False,
                "dataConfidence": "LOW",
                "uncertaintyLabels": ["live_backup_status_unverified"],
                "source": "railradar-live",
                "kind": "live-timetable",
                "advisory": "RailRadar schedule — live running status, seat availability & platform not verified here.",
            }
        )

    candidates.sort(key=lambda x: x["waitMin"])
    return candidates[:k]
