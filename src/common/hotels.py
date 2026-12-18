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
FALLBACK_OVERPASS_URLS = (
    "https://overpass.kumi.systems/api/interpreter",
    "https://lz4.overpass-api.de/api/interpreter",
)
CACHE_TTL_S = 21600.0  # 6 hours (respects Overpass Fair Use Policy)
DEFAULT_RADIUS_M = 1500
MIN_RADIUS_M = 200
MAX_RADIUS_M = 3000
DEFAULT_LIMIT = 6
MAX_LIMIT = 10
REQUEST_TIMEOUT_S = 5.0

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
        f"[out:json][timeout:6];("
        f'node["tourism"~"^(hotel|guest_house|hostel|motel)$"](around:{rad},{lat_f:.6f},{lon_f:.6f});'
        f'way["tourism"~"^(hotel|guest_house|hostel|motel)$"](around:{rad},{lat_f:.6f},{lon_f:.6f});'
        f");out center tags;"
    )
    env_url = os.environ.get("OVERPASS_URL", "").strip()
    urls = [env_url] if env_url else [DEFAULT_OVERPASS_URL, *FALLBACK_OVERPASS_URLS]
    body = urllib.parse.urlencode({"data": query}).encode("utf-8")

    payload = None
    for url in urls:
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
                candidate = json.loads(resp.read().decode("utf-8"), parse_constant=_reject_non_finite)
            if isinstance(candidate, dict) and isinstance(candidate.get("elements"), list):
                payload = candidate
                break
        except Exception:
            continue

    if payload is None:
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
    full_res = _base_response(stn, station_name, coords, rad, status, hotels[:MAX_LIMIT])
    _CACHE[cache_key] = (now, full_res)
    out = dict(full_res)
    out["hotels"] = list(full_res["hotels"])[:lim]
    return out
