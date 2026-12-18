"""Nearby hotel/lodging location lookup via OpenStreetMap Overpass API (zero external deps).

Returns LOCATIONS ONLY. Live room availability, prices, and booking status are NOT
verified and must never be implied.
"""
from __future__ import annotations

import json
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from math import asin, cos, isfinite, radians, sin, sqrt
from typing import Any, Dict, List, Optional, Sequence, Tuple

from common.http_retry import urlopen_with_retry
from common.observability import categorize_error, emit_metrics, log_event

DEFAULT_OVERPASS_URL = "https://overpass-api.de/api/interpreter"
# Open, non-whitelisted, public global Overpass instances documented on the OSM Wiki.
# (Do NOT add whitelist-only mirrors like overpass.openstreetmap.fr unless approved.)
DEFAULT_OVERPASS_URLS: Tuple[str, ...] = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.vk.com/osm/tools/overpass/api/interpreter",
)
CACHE_TTL_S = 21600.0  # 6 hours (respects Overpass Fair Use Policy)
DEFAULT_RADIUS_M = 1500
MIN_RADIUS_M = 200
MAX_RADIUS_M = 3000
DEFAULT_LIMIT = 6
MAX_LIMIT = 10
REQUEST_TIMEOUT_S = 5.0
TOTAL_BUDGET_S = 14.0

DISCLAIMER = "Locations only. Live room availability, prices and booking status are not verified."
ATTRIBUTION = "© OpenStreetMap contributors"
ALLOWED_CATEGORIES = {"hotel", "guest_house", "hostel", "motel"}

_CACHE: Dict[Tuple[str, int, float, float], Tuple[float, Dict[str, Any]]] = {}


def _reject_non_finite(val: str) -> Any:
    raise ValueError(f"Non-finite JSON constant rejected: {val}")


def _valid_coord(val: Any, lo: float, hi: float) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if not isfinite(f) or f < lo or f > hi:
        return None
    return f


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> int:
    r = 6_371_000.0
    dlat = radians(lat2 - lat1)
    dlon = radians(lon2 - lon1)
    a = sin(dlat / 2.0) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon / 2.0) ** 2
    return int(round(2.0 * r * asin(min(1.0, sqrt(max(0.0, a))))))


def _sanitize_http_url(raw: Any) -> Optional[str]:
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s or len(s) > 300:
        return None
    try:
        parsed = urllib.parse.urlsplit(s)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return None
    return s


def _format_address(tags: Dict[str, Any]) -> Optional[str]:
    parts = [
        str(tags.get(k) or "").strip()
        for k in ("addr:housenumber", "addr:street", "addr:suburb", "addr:city")
    ]
    parts = [p for p in parts if p]
    if parts:
        return ", ".join(parts)
    full = str(tags.get("addr:full") or "").strip()
    return full or None


def _resolve_overpass_urls(explicit: Optional[Sequence[str]] = None) -> List[str]:
    """Return an ordered, validated list of Overpass endpoint URLs (server config only)."""
    raw_list: List[str] = []
    if explicit is not None:
        raw_list = [str(u) for u in explicit]
    else:
        multi = os.environ.get("OVERPASS_URLS", "").strip()
        if multi:
            raw_list = multi.split(",")
        else:
            single = os.environ.get("OVERPASS_URL", "").strip()
            if single:
                raw_list = [single]
            else:
                raw_list = list(DEFAULT_OVERPASS_URLS)
    clean: List[str] = []
    seen: set[str] = set()
    for item in raw_list:
        u = _sanitize_http_url(item)
        if u and u not in seen:
            seen.add(u)
            clean.append(u)
    return clean if clean else [DEFAULT_OVERPASS_URL]


def _host_label(url: str) -> str:
    try:
        return urllib.parse.urlsplit(url).hostname or "overpass"
    except ValueError:
        return "overpass"


def _build_overpass_query(lat_f: float, lon_f: float, rad: int, timeout_s: float) -> str:
    """Build an exact-tag-equality Overpass QL query (no regex).

    Exact equality uses direct tag-value indexes and avoids regex scanning.
    """
    q_timeout = max(2, min(15, int(round(timeout_s))))
    clauses = []
    for cat in ("hotel", "guest_house", "hostel", "motel"):
        clauses.append(f'node["tourism"="{cat}"](around:{rad},{lat_f:.6f},{lon_f:.6f});')
        clauses.append(f'way["tourism"="{cat}"](around:{rad},{lat_f:.6f},{lon_f:.6f});')
    return f"[out:json][timeout:{q_timeout}];({''.join(clauses)});out center tags;"


def _base_response(
    station: str,
    station_name: Optional[str],
    coords: Optional[Dict[str, float]],
    radius_m: int,
    status: str,
    hotels: List[Dict[str, Any]],
    *,
    provider_endpoint: Optional[str] = None,
    endpoints_tried: int = 0,
    failure_reason: Optional[str] = None,
) -> Dict[str, Any]:
    return {
        "station": station,
        "stationName": station_name or station,
        "coordinates": coords,
        "radiusM": radius_m,
        "source": "openstreetmap-overpass",
        "providerEndpoint": provider_endpoint,
        "endpointsTried": endpoints_tried,
        "failureReason": failure_reason,
        "attribution": ATTRIBUTION,
        "availabilityVerified": False,
        "bookingStatusVerified": False,
        "pricingVerified": False,
        "disclaimer": DISCLAIMER,
        "status": status,
        "fetchedAt": datetime.now(timezone.utc).isoformat(),
        "hotels": hotels,
    }


def find_nearby_hotels(
    station: str,
    lat: Any,
    lon: Any,
    station_name: Optional[str] = None,
    radius_m: int = DEFAULT_RADIUS_M,
    limit: int = DEFAULT_LIMIT,
    timeout_s: float = REQUEST_TIMEOUT_S,
    urls: Optional[Sequence[str]] = None,
    total_budget_s: float = TOTAL_BUDGET_S,
) -> Dict[str, Any]:
    """Query OpenStreetMap Overpass (with ordered mirror failover) for nearby lodging locations."""
    stn = str(station or "").strip().upper()
    try:
        rad = max(MIN_RADIUS_M, min(MAX_RADIUS_M, int(radius_m)))
    except (TypeError, ValueError):
        rad = DEFAULT_RADIUS_M
    try:
        lim = max(1, min(MAX_LIMIT, int(limit)))
    except (TypeError, ValueError):
        lim = DEFAULT_LIMIT

    lat_f = _valid_coord(lat, -90.0, 90.0)
    lon_f = _valid_coord(lon, -180.0, 180.0)
    if lat_f is None or lon_f is None:
        return _base_response(stn, station_name, None, rad, "COORDINATES_UNAVAILABLE", [])

    coords = {"lat": round(lat_f, 5), "lon": round(lon_f, 5)}
    cache_key = (stn, rad, round(lat_f, 4), round(lon_f, 4))
    now = time.time()
    cached = _CACHE.get(cache_key)
    if cached and (now - cached[0]) < CACHE_TTL_S:
        res = dict(cached[1])
        res["hotels"] = list(cached[1].get("hotels", []))[:lim]
        return res

    endpoints = _resolve_overpass_urls(urls)
    # Retry once on transient errors when only a single endpoint is configured;
    # with multiple endpoints, fail over immediately to avoid hammering an overloaded mirror.
    per_endpoint_retries = 1 if len(endpoints) == 1 else 0
    overall_start = time.monotonic()
    deadline = overall_start + max(float(timeout_s), float(total_budget_s))

    payload: Optional[Dict[str, Any]] = None
    winning_host: Optional[str] = None
    endpoints_tried = 0
    last_reason = "upstream_error"

    for url in endpoints:
        remaining = deadline - time.monotonic()
        if endpoints_tried > 0 and remaining < 1.5:
            break
        req_timeout = max(1.5, min(float(timeout_s), remaining))
        query = _build_overpass_query(lat_f, lon_f, rad, req_timeout)
        body = urllib.parse.urlencode({"data": query}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
                "Accept": "application/json",
                "User-Agent": "FogMode/1.0 (railway connection advisory; non-commercial)",
            },
        )
        host = _host_label(url)
        endpoints_tried += 1
        t0 = time.monotonic()
        try:
            raw_bytes, attempts = urlopen_with_retry(
                req, timeout_s=req_timeout, max_retries=per_endpoint_retries, base_backoff_s=0.3
            )
            parsed = json.loads(raw_bytes.decode("utf-8"), parse_constant=_reject_non_finite)
        except Exception as exc:
            dur_ms = (time.monotonic() - t0) * 1000.0
            cat = "invalid_response" if isinstance(exc, (ValueError, UnicodeDecodeError)) else categorize_error(exc)
            last_reason = cat
            http_status = getattr(exc, "code", None)
            emit_metrics(
                {"ProviderRequestFailure": 1, "ProviderLatency": dur_ms},
                dimensions={"Provider": "overpass"},
                units={"ProviderRequestFailure": "Count", "ProviderLatency": "Milliseconds"},
            )
            log_event(
                severity="WARN",
                service="fogmode-common",
                operation="overpass_fetch",
                outcome="failure",
                error_category=cat,
                duration_ms=dur_ms,
                fields={
                    "endpoint": host,
                    "httpStatus": http_status if isinstance(http_status, int) else None,
                    "errorType": type(exc).__name__,
                    "attempts": getattr(exc, "_http_attempts", 1),
                },
            )
            continue

        dur_ms = (time.monotonic() - t0) * 1000.0
        remark = str(parsed.get("remark") or "").lower() if isinstance(parsed, dict) else ""
        has_remark_err = bool(remark and ("error" in remark or "timed out" in remark or "timeout" in remark))
        elements = parsed.get("elements") if isinstance(parsed, dict) else None
        if not isinstance(parsed, dict) or not isinstance(elements, list) or (has_remark_err and not elements):
            last_reason = "timeout" if ("timeout" in remark or "timed out" in remark) else "invalid_response"
            emit_metrics(
                {"ProviderRequestFailure": 1, "ProviderLatency": dur_ms},
                dimensions={"Provider": "overpass"},
                units={"ProviderRequestFailure": "Count", "ProviderLatency": "Milliseconds"},
            )
            log_event(
                severity="WARN",
                service="fogmode-common",
                operation="overpass_fetch",
                outcome="failure",
                error_category=last_reason,
                duration_ms=dur_ms,
                fields={"endpoint": host, "reason": "overpass_remark_error" if has_remark_err else "invalid_payload"},
            )
            continue

        emit_metrics(
            {"ProviderRequestSuccess": 1, "ProviderLatency": dur_ms},
            dimensions={"Provider": "overpass"},
            units={"ProviderRequestSuccess": "Count", "ProviderLatency": "Milliseconds"},
        )
        payload = parsed
        winning_host = host
        break

    if payload is None:
        return _base_response(
            stn,
            station_name,
            coords,
            rad,
            "UNAVAILABLE",
            [],
            endpoints_tried=endpoints_tried,
            failure_reason=last_reason,
        )

    seen = set()
    hotels: List[Dict[str, Any]] = []
    for el in payload["elements"]:
        if not isinstance(el, dict):
            continue
        tags = el.get("tags")
        if not isinstance(tags, dict):
            continue
        name = str(tags.get("name") or "").strip()
        if not name:
            continue
        category = str(tags.get("tourism") or "").strip().lower()
        if category not in ALLOWED_CATEGORIES:
            continue
        el_type = str(el.get("type") or "node")
        el_id = el.get("id")
        if el_type == "way" and isinstance(el.get("center"), dict):
            e_lat = _valid_coord(el["center"].get("lat"), -90.0, 90.0)
            e_lon = _valid_coord(el["center"].get("lon"), -180.0, 180.0)
        else:
            e_lat = _valid_coord(el.get("lat"), -90.0, 90.0)
            e_lon = _valid_coord(el.get("lon"), -180.0, 180.0)
        if e_lat is None or e_lon is None:
            continue
        dedup_key = (name.lower(), round(e_lat, 4), round(e_lon, 4))
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        phone_raw = str(tags.get("phone") or tags.get("contact:phone") or "").strip()
        website = _sanitize_http_url(tags.get("website") or tags.get("contact:website"))
        hotels.append(
            {
                "id": f"{el_type}/{el_id}",
                "name": name[:160],
                "category": category,
                "lat": round(e_lat, 6),
                "lon": round(e_lon, 6),
                "distanceM": _haversine_m(lat_f, lon_f, e_lat, e_lon),
                "address": _format_address(tags),
                "phone": phone_raw[:40] if phone_raw else None,
                "website": website,
            }
        )

    hotels.sort(key=lambda h: (h["distanceM"], h["name"].lower()))
    status = "OK" if hotels else "NO_RESULTS"
    full_res = _base_response(
        stn,
        station_name,
        coords,
        rad,
        status,
        hotels[:MAX_LIMIT],
        provider_endpoint=winning_host,
        endpoints_tried=endpoints_tried,
    )
    _CACHE[cache_key] = (now, full_res)
    out = dict(full_res)
    out["hotels"] = list(full_res["hotels"])[:lim]
    return out
