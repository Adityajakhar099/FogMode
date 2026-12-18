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
from math import asin, cos, isfinite, radians, sin, sqrt
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_OVERPASS_URL = "https://overpass-api.de/api/interpreter"
CACHE_TTL_S = 21600.0  # 6 hours (respects Overpass Fair Use Policy)
DEFAULT_RADIUS_M = 1500
MIN_RADIUS_M = 200
MAX_RADIUS_M = 3000
DEFAULT_LIMIT = 6
MAX_LIMIT = 10
REQUEST_TIMEOUT_S = 8.0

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


def _base_response(
    station: str,
    station_name: Optional[str],
    coords: Optional[Dict[str, float]],
    radius_m: int,
    status: str,
    hotels: List[Dict[str, Any]],
) -> Dict[str, Any]:
    return {
        "station": station,
        "stationName": station_name or station,
        "coordinates": coords,
        "radiusM": radius_m,
        "source": "openstreetmap-overpass",
        "attribution": ATTRIBUTION,
        "availabilityVerified": False,
        "bookingStatusVerified": False,
        "pricingVerified": False,
        "disclaimer": DISCLAIMER,
        "status": status,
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
) -> Dict[str, Any]:
    """Query OpenStreetMap Overpass for nearby lodging locations around `(lat, lon)`."""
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

    query = (
        f"[out:json][timeout:8];("
        f'node["tourism"~"^(hotel|guest_house|hostel|motel)$"](around:{rad},{lat_f:.6f},{lon_f:.6f});'
        f'way["tourism"~"^(hotel|guest_house|hostel|motel)$"](around:{rad},{lat_f:.6f},{lon_f:.6f});'
        f");out center tags;"
    )
    url = os.environ.get("OVERPASS_URL", DEFAULT_OVERPASS_URL).strip() or DEFAULT_OVERPASS_URL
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

    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            payload = json.loads(resp.read().decode("utf-8"), parse_constant=_reject_non_finite)
    except Exception:
        return _base_response(stn, station_name, coords, rad, "UNAVAILABLE", [])

    if not isinstance(payload, dict) or not isinstance(payload.get("elements"), list):
        return _base_response(stn, station_name, coords, rad, "UNAVAILABLE", [])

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
    full_res = _base_response(stn, station_name, coords, rad, status, hotels[:MAX_LIMIT])
    _CACHE[cache_key] = (now, full_res)
    out = dict(full_res)
    out["hotels"] = list(full_res["hotels"])[:lim]
    return out
