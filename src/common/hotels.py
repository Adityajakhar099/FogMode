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
IRCTC_RETIRING_ROOMS_URL = "https://www.rr.irctc.co.in/home"

# Curated fallback waiting-room & station-area lodging directory for major Indian railway junctions
# Used alongside live Overpass results (and as a reliable fallback when Overpass mirrors rate-limit).
CURATED_STATION_STAYS: Dict[str, List[Dict[str, Any]]] = {
    "CNB": [
        {"name": "IRCTC Retiring Rooms & Dormitory (Kanpur Central)", "category": "retiring_room", "distanceM": 50, "address": "Platform 1 / Cantt Side, Kanpur Central", "hourly": True},
        {"name": "Hotel Landmark Towers", "category": "hotel", "distanceM": 1400, "address": "10 The Mall, Naveen Market, Kanpur", "hourly": False},
        {"name": "Hotel Royal Cliff", "category": "hotel", "distanceM": 1200, "address": "Mall Road, Near Kanpur Central", "hourly": True},
        {"name": "Hotel Deep Mayur", "category": "hotel", "distanceM": 450, "address": "Cantt Side, Near Kanpur Central", "hourly": True},
    ],
    "NDLS": [
        {"name": "IRCTC Executive Lounge & Retiring Rooms (New Delhi)", "category": "retiring_room", "distanceM": 50, "address": "Platform 1 & 16, New Delhi Railway Station", "hourly": True},
        {"name": "Ginger Rail Yatri Niwas (New Delhi)", "category": "hotel", "distanceM": 120, "address": "Ajmeri Gate Side, New Delhi Station", "hourly": True},
        {"name": "Bloomrooms @ New Delhi Railway Station", "category": "hotel", "distanceM": 350, "address": "8591 Arakashan Road, Paharganj", "hourly": False},
    ],
    "PRYJ": [
        {"name": "IRCTC Retiring Rooms & Dormitory (Prayagraj Jn)", "category": "retiring_room", "distanceM": 50, "address": "Platform 1, Prayagraj Junction", "hourly": True},
        {"name": "Hotel Kanha Shyam", "category": "hotel", "distanceM": 1300, "address": "Civil Lines, Prayagraj", "hourly": False},
        {"name": "Hotel Prayag Inn", "category": "hotel", "distanceM": 500, "address": "Leader Road, Near Prayagraj Junction", "hourly": True},
    ],
    "LKO": [
        {"name": "IRCTC Retiring Rooms & AC Waiting Hall (Charbagh)", "category": "retiring_room", "distanceM": 50, "address": "Platform 1, Lucknow Charbagh", "hourly": True},
        {"name": "Hotel Clarks Avadh", "category": "hotel", "distanceM": 2100, "address": "Mahatma Gandhi Marg, Lucknow", "hourly": False},
        {"name": "Hotel Charans Plaza", "category": "hotel", "distanceM": 400, "address": "Station Road, Charbagh, Lucknow", "hourly": True},
    ],
    "PNBE": [
        {"name": "IRCTC Retiring Rooms & Dormitory (Patna Junction)", "category": "retiring_room", "distanceM": 50, "address": "Platform 1, Patna Junction", "hourly": True},
        {"name": "Hotel Maurya Patna", "category": "hotel", "distanceM": 1400, "address": "South Gandhi Maidan, Patna", "hourly": False},
        {"name": "Hotel Republic Patna", "category": "hotel", "distanceM": 650, "address": "Exhibition Road, Near Patna Jn", "hourly": True},
    ],
    "GZB": [
        {"name": "IRCTC Waiting Hall & Retiring Rooms (Ghaziabad Jn)", "category": "retiring_room", "distanceM": 50, "address": "Platform 1, Ghaziabad Junction", "hourly": True},
        {"name": "Hotel Mela Plaza", "category": "hotel", "distanceM": 1200, "address": "Ambedkar Road, Ghaziabad", "hourly": True},
    ],
    "TDL": [
        {"name": "IRCTC Waiting Room & Retiring Rooms (Tundla Jn)", "category": "retiring_room", "distanceM": 50, "address": "Platform 2, Tundla Junction", "hourly": True},
        {"name": "Station Road Guest House (Tundla)", "category": "guest_house", "distanceM": 300, "address": "Station Road, Tundla", "hourly": True},
    ],
    "DDU": [
        {"name": "IRCTC Retiring Rooms & Dormitory (Pt. DD Upadhyaya Jn)", "category": "retiring_room", "distanceM": 50, "address": "Platform 1, DDU / Mughalsarai Junction", "hourly": True},
        {"name": "Hotel Mughalsarai Plaza", "category": "hotel", "distanceM": 400, "address": "GT Road, Near DDU Junction", "hourly": True},
    ],
    "HWH": [
        {"name": "IRCTC Retiring Rooms & Yatri Niwas (Howrah Jn)", "category": "retiring_room", "distanceM": 50, "address": "Old & New Complex, Howrah Junction", "hourly": True},
        {"name": "Hotel Howrah Bridge View", "category": "hotel", "distanceM": 500, "address": "Station Road, Howrah", "hourly": True},
    ],
}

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


def _build_booking_links(station: str, station_name: Optional[str]) -> List[Dict[str, str]]:
    label = (station_name or station or "railway station").strip()
    q_hotels = urllib.parse.quote_plus(f"hotels near {label} railway station")
    q_hourly = urllib.parse.quote_plus(f"hourly rooms near {label} railway station")
    return [
        {
            "label": "IRCTC Retiring Rooms (Station Hourly/Day)",
            "url": IRCTC_RETIRING_ROOMS_URL,
            "kind": "irctc",
        },
        {
            "label": f"Google Hotels near {label}",
            "url": f"https://www.google.com/travel/hotels?q={q_hotels}",
            "kind": "hotels",
        },
        {
            "label": f"Hourly Rooms near {label}",
            "url": f"https://www.google.com/search?q={q_hourly}",
            "kind": "hourly",
        },
        {
            "label": f"Open {label} Hotels in Maps",
            "url": f"https://www.google.com/maps/search/?api=1&query={q_hotels}",
            "kind": "maps",
        },
    ]


def _build_waiting_rooms(station: str, station_name: Optional[str]) -> List[Dict[str, Any]]:
    stn = str(station or "").strip().upper()
    label = (station_name or stn or "Interchange").strip()
    curated = CURATED_STATION_STAYS.get(stn)
    if not curated:
        curated = [
            {
                "name": f"IRCTC Retiring Rooms & Waiting Hall ({label})",
                "category": "retiring_room",
                "distanceM": 50,
                "address": f"Inside {label} Railway Station (PNR required for IRCTC Retiring Room)",
                "hourly": True,
            }
        ]
    out: List[Dict[str, Any]] = []
    for idx, item in enumerate(curated):
        is_rr = item.get("category") == "retiring_room"
        q = urllib.parse.quote_plus(f"{item['name']} {label}")
        booking_url = IRCTC_RETIRING_ROOMS_URL if is_rr else f"https://www.google.com/travel/hotels?q={q}"
        out.append(
            {
                "id": f"curated/{stn}/{idx}",
                "name": item["name"],
                "category": item["category"],
                "distanceM": item["distanceM"],
                "address": item["address"],
                "hourly": bool(item.get("hourly", False)),
                "bookingUrl": booking_url,
                "mapsUrl": f"https://www.google.com/maps/search/?api=1&query={q}",
                "source": "curated-station-directory",
                "isCurated": True,
                "availabilityVerified": False,
            }
        )
    return out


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
        "waitingRooms": _build_waiting_rooms(station, station_name),
        "bookingLinks": _build_booking_links(station, station_name),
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
        q_name = urllib.parse.quote_plus(f"{name[:100]} {station_name or stn}")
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
                "bookingUrl": website or f"https://www.google.com/travel/hotels?q={q_name}",
                "mapsUrl": f"https://www.google.com/maps/search/?api=1&query={round(e_lat, 6)},{round(e_lon, 6)}",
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
