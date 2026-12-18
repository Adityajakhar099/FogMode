"""Route-aware fog & visibility intelligence powered by Open-Meteo (zero external deps)."""
from __future__ import annotations

import json
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from math import isfinite
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from common.fogmode_risk import classify_visibility_m
from common.http_retry import urlopen_with_retry
from common.observability import categorize_error, emit_metrics, log_event

STATIONS_PATH = Path(__file__).resolve().parents[1] / "data" / "stations.json"
IST = timezone(timedelta(hours=5, minutes=30))
DEFAULT_WINDOW_HOURS = 6

# Request 2 forecast days in Asia/Kolkata so evening/midnight windows always cover the next 6 hours.
OPEN_METEO_URL = (
    "https://api.open-meteo.com/v1/forecast"
    "?latitude={lat}&longitude={lon}"
    "&hourly=visibility,relative_humidity_2m,temperature_2m,wind_speed_10m"
    "&forecast_days=2&timezone=Asia%2FKolkata"
)

# Ordered northern-India fog corridor for route-segment lookup
DEMO_CORRIDOR = ["NDLS", "GZB", "ALJN", "TDL", "ETW", "CNB", "LKO", "PRYJ", "BSB", "DDU", "PNBE"]


def _reject_non_finite_constant(val: str) -> Any:
    raise ValueError(f"Non-finite JSON constant rejected: {val}")


def _to_ist(dt: Optional[datetime]) -> datetime:
    if dt is None:
        return datetime.now(IST)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=IST)
    return dt.astimezone(IST)


def _finite_nonneg(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if not isfinite(f) or f < 0.0:
        return None
    return f


def _finite_opt(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if isfinite(f) else None


def load_stations() -> Dict[str, Dict[str, Any]]:
    with STATIONS_PATH.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def fetch_station_visibility(
    lat: float,
    lon: float,
    timeout_s: float = 2.5,
    now_ist: Optional[datetime] = None,
    window_hours: int = DEFAULT_WINDOW_HOURS,
) -> Optional[Dict[str, Any]]:
    """Fetch near-term worst visibility (next `window_hours` from `now_ist`) from Open-Meteo.

    Uses Open-Meteo's `hourly.time` timestamps in IST rather than slicing from index 0,
    so afternoon, evening, and midnight queries evaluate upcoming hours across midnight.
    Returns `None` on malformed JSON, non-finite constants (`NaN`/`Infinity`), missing
    timestamps, or empty forecast windows so callers degrade cleanly to fallback presets.
    """
    if window_hours <= 0:
        return None
    current_ist = _to_ist(now_ist)
    window_start = current_ist.replace(minute=0, second=0, microsecond=0)
    # Include the boundary hour when queried mid-hour so a full `window_hours` ahead is covered.
    is_sub_hour = current_ist > window_start
    expected_hours = int(window_hours) + (1 if is_sub_hour else 0)
    window_end = window_start + timedelta(hours=expected_hours)

    url = OPEN_METEO_URL.format(lat=lat, lon=lon)
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "FogMode/1.0"})
    t0 = time.monotonic()

    def _fail(cat: str, reason: str) -> None:
        dur_ms = (time.monotonic() - t0) * 1000.0
        emit_metrics(
            {"ProviderRequestFailure": 1, "ProviderLatency": dur_ms},
            dimensions={"Provider": "open-meteo"},
            units={"ProviderRequestFailure": "Count", "ProviderLatency": "Milliseconds"},
        )
        log_event(
            severity="WARN",
            service="fogmode-common",
            operation="open_meteo_fetch",
            outcome="failure",
            error_category=cat,
            duration_ms=dur_ms,
            fields={"reason": reason},
        )

    try:
        raw_bytes, _ = urlopen_with_retry(req, timeout_s=timeout_s, max_retries=1)
        data = json.loads(raw_bytes.decode("utf-8"), parse_constant=_reject_non_finite_constant)
        if not isinstance(data, dict):
            _fail("upstream_error", "invalid_payload")
            return None
        hourly = data.get("hourly")
        if not isinstance(hourly, dict):
            _fail("upstream_error", "missing_hourly")
            return None
        times = hourly.get("time")
        vis_raw = hourly.get("visibility")
        if not isinstance(times, list) or not isinstance(vis_raw, list) or not times or not vis_raw:
            _fail("upstream_error", "empty_hourly")
            return None

        # Deduplicate into distinct hourly buckets; keep conservative minimum visibility per hour.
        by_hour: Dict[datetime, Tuple[int, float]] = {}
        for idx, ts_str in enumerate(times):
            if idx >= len(vis_raw):
                break
            if not isinstance(ts_str, str):
                continue
            try:
                ts = datetime.fromisoformat(ts_str)
            except ValueError:
                continue
            ts_ist = _to_ist(ts)
            if not (window_start <= ts_ist < window_end):
                continue
            vis_val = _finite_nonneg(vis_raw[idx])
            if vis_val is None:
                continue
            hour_key = ts_ist.replace(minute=0, second=0, microsecond=0)
            prev = by_hour.get(hour_key)
            if prev is None or vis_val < prev[1]:
                by_hour[hour_key] = (idx, vis_val)

        if not by_hour:
            _fail("upstream_error", "no_matching_hours")
            return None

        min_vis = min(v for _, v in by_hour.values())
        matched_hours = len(by_hour)
        is_partial = matched_hours < expected_hours

        # Only report currentVisibilityM (and hum/temp) when the current hour bucket exists.
        cur_entry = by_hour.get(window_start)
        hum_list = hourly.get("relative_humidity_2m")
        temp_list = hourly.get("temperature_2m")
        if cur_entry is not None:
            cur_idx, cur_vis = cur_entry
            hum = _finite_opt(hum_list[cur_idx]) if isinstance(hum_list, list) and cur_idx < len(hum_list) else None
            temp = _finite_opt(temp_list[cur_idx]) if isinstance(temp_list, list) and cur_idx < len(temp_list) else None
            cur_available = True
        else:
            cur_vis = None
            hum = None
            temp = None
            cur_available = False

        dur_ms = (time.monotonic() - t0) * 1000.0
        emit_metrics(
            {"ProviderRequestSuccess": 1, "ProviderLatency": dur_ms},
            dimensions={"Provider": "open-meteo"},
            units={"ProviderRequestSuccess": "Count", "ProviderLatency": "Milliseconds"},
        )
        return {
            "currentVisibilityM": cur_vis,
            "currentObservationAvailable": cur_available,
            "minVisibilityM": min_vis,
            "humidityPct": hum,
            "tempC": temp,
            "fogCategory": classify_visibility_m(min_vis),
            "windowStartIst": window_start.isoformat(),
            "windowEndIst": window_end.isoformat(),
            "windowHoursRequested": expected_hours,
            "windowHoursMatched": matched_hours,
            "isPartial": is_partial,
            "source": "open-meteo",
            "kind": "forecast",
        }
    except Exception as exc:
        _fail(categorize_error(exc), type(exc).__name__)
        return None


def _fallback_weather(fallback_fog: str, reason: str, stations_requested: int = 0) -> Dict[str, Any]:
    return {
        "fogCategory": fallback_fog,
        "minVisibilityM": None,
        "segments": [],
        "stationsRequested": stations_requested,
        "stationsMatched": 0,
        "isPartial": True,
        "coverageWarning": f"Using fallback preset ({reason.replace('_', ' ')}); live forecast unavailable.",
        "source": "manual-preset",
        "kind": "estimated",
        "fallbackReason": reason,
    }


def get_corridor_fog(
    transfer_stn: str,
    fallback_fog: str = "dense",
    enable_live: bool = True,
    now_ist: Optional[datetime] = None,
    station_coords: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Inspect up to 3 stations leading into `transfer_stn` and return the worst-case fog profile."""
    stations = dict(load_stations())
    if isinstance(station_coords, dict):
        for scode, sinfo in station_coords.items():
            if isinstance(sinfo, dict) and sinfo.get("lat") is not None and sinfo.get("lon") is not None:
                stations[str(scode).strip().upper()] = {
                    "name": sinfo.get("name") or str(scode).strip().upper(),
                    "lat": float(sinfo["lat"]),
                    "lon": float(sinfo["lon"]),
                }
    if not enable_live:
        return _fallback_weather(fallback_fog, "live_disabled")
    if transfer_stn not in stations:
        return _fallback_weather(fallback_fog, "unknown_station")

    # Pick transfer station + up to 2 preceding stations on the demo corridor
    if transfer_stn in DEMO_CORRIDOR:
        idx = DEMO_CORRIDOR.index(transfer_stn)
        codes = DEMO_CORRIDOR[max(0, idx - 2) : idx + 1]
    else:
        codes = [transfer_stn]

    segments: List[Dict[str, Any]] = []
    worst_vis: Optional[float] = None
    for code in codes:
        info = stations.get(code)
        if not info:
            continue
        obs = fetch_station_visibility(info["lat"], info["lon"], now_ist=now_ist)
        if obs:
            segments.append({"station": code, "name": info["name"], **obs})
            if worst_vis is None or obs["minVisibilityM"] < worst_vis:
                worst_vis = obs["minVisibilityM"]

    if not segments:
        return _fallback_weather(fallback_fog, "forecast_unavailable", stations_requested=len(codes))

    stations_requested = len(codes)
    stations_matched = len(segments)
    any_seg_partial = any(bool(seg.get("isPartial")) for seg in segments)
    is_partial = (stations_matched < stations_requested) or any_seg_partial
    warning_parts: List[str] = []
    if stations_matched < stations_requested:
        warning_parts.append(f"{stations_matched}/{stations_requested} corridor stations matched")
    if any_seg_partial:
        warning_parts.append("one or more stations have incomplete hourly windows")
    coverage_warning = f"Partial weather coverage: {'; '.join(warning_parts)}." if warning_parts else None

    return {
        "fogCategory": classify_visibility_m(worst_vis),
        "minVisibilityM": worst_vis,
        "segments": segments,
        "stationsRequested": stations_requested,
        "stationsMatched": stations_matched,
        "isPartial": is_partial,
        "coverageWarning": coverage_warning,
        "source": "open-meteo",
        "kind": "forecast",
    }


def _resolve_route_codes(
    transfer_stn: str,
    *,
    leg: str = "leg1",
    origin_stn: Optional[str] = None,
    route_stations: Optional[Sequence[str]] = None,
    originates_at_transfer: bool = False,
) -> Tuple[List[str], str, bool]:
    """Return `(station_codes, route_basis, is_route_specific)` without fabricating routes.

    - If a train originates at `transfer_stn`, only `[transfer_stn]` is inspected.
    - If explicit `route_stations` are supplied, up to the last 3 stations ending at
      `transfer_stn` are inspected.
    - If `origin_stn` is supplied and both stations lie on `DEMO_CORRIDOR`, the slice
      between them is used and explicitly labeled `demo_corridor_approximation`
      (`is_route_specific=False`).
    - For `leg2` with unknown origin/route, feeder-corridor stations are NOT reused;
      only `[transfer_stn]` is inspected (`is_route_specific=False`).
    """
    stn = str(transfer_stn).strip().upper()
    orig = str(origin_stn).strip().upper() if origin_stn else None

    if originates_at_transfer or (orig is not None and orig == stn):
        return [stn], "origin_at_transfer", True

    if route_stations:
        cleaned = [str(s).strip().upper() for s in route_stations if str(s).strip()]
        if stn in cleaned:
            idx = cleaned.index(stn)
            return cleaned[max(0, idx - 2) : idx + 1], "explicit_route", True
        if cleaned:
            return cleaned[-3:], "explicit_route_missing_transfer", True

    if orig is not None and orig != stn and orig in DEMO_CORRIDOR and stn in DEMO_CORRIDOR:
        i_orig = DEMO_CORRIDOR.index(orig)
        i_stn = DEMO_CORRIDOR.index(stn)
        step = 1 if i_stn >= i_orig else -1
        end = i_stn + step
        span = DEMO_CORRIDOR[i_orig : (None if end < 0 else end) : step]
        return span[-3:], "demo_corridor_approximation", False

    if leg == "leg1":
        if stn in DEMO_CORRIDOR:
            idx = DEMO_CORRIDOR.index(stn)
            return DEMO_CORRIDOR[max(0, idx - 2) : idx + 1], "demo_corridor_inbound", False
        return [stn], "transfer_station_only", False

    if orig is not None:
        return [stn], "transfer_station_only_unmapped_origin", False
    return [stn], "transfer_station_only_unknown_origin", False


def get_route_weather(
    transfer_stn: str,
    fallback_fog: str = "dense",
    enable_live: bool = True,
    now_ist: Optional[datetime] = None,
    *,
    leg: str = "leg1",
    origin_stn: Optional[str] = None,
    route_stations: Optional[Sequence[str]] = None,
    originates_at_transfer: bool = False,
    prefetched_weather: Optional[Dict[str, Any]] = None,
    station_coords: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Evaluate route-specific worst-case fog/visibility for a single leg (`leg1` or `leg2`).

    Reuses matching station segments from `prefetched_weather` (when supplied) to avoid
    duplicate Open-Meteo calls. Never fabricates routes or copies feeder-route stations
    onto `leg2` when `leg2`'s inbound route is unknown.
    """
    stn = str(transfer_stn).strip().upper()
    codes, route_basis, route_specific = _resolve_route_codes(
        stn,
        leg=leg,
        origin_stn=origin_stn,
        route_stations=route_stations,
        originates_at_transfer=originates_at_transfer,
    )
    if not enable_live:
        return {
            **_fallback_weather(fallback_fog, "live_disabled"),
            "leg": leg,
            "routeBasis": route_basis,
            "routeSpecific": route_specific,
            "stationsUnknown": [],
        }

    stations = dict(load_stations())
    if isinstance(station_coords, dict):
        for scode, sinfo in station_coords.items():
            if isinstance(sinfo, dict) and sinfo.get("lat") is not None and sinfo.get("lon") is not None:
                stations[str(scode).strip().upper()] = {
                    "name": sinfo.get("name") or str(scode).strip().upper(),
                    "lat": float(sinfo["lat"]),
                    "lon": float(sinfo["lon"]),
                }
    prefetched_by_stn: Dict[str, Dict[str, Any]] = {}
    prefetched_seen: set[str] = set()
    prefetched_is_fallback = False
    prefetched_top_vis: Optional[float] = None
    if isinstance(prefetched_weather, dict):
        prefetched_is_fallback = prefetched_weather.get("source") == "manual-preset"
        prefetched_top_vis = _finite_nonneg(prefetched_weather.get("minVisibilityM"))
        for seg in prefetched_weather.get("segments") or []:
            if isinstance(seg, dict) and seg.get("station"):
                code_key = str(seg["station"]).strip().upper()
                prefetched_seen.add(code_key)
                if _finite_nonneg(seg.get("minVisibilityM")) is not None:
                    prefetched_by_stn[code_key] = seg

    segments: List[Dict[str, Any]] = []
    unknown_stations: List[str] = []
    worst_vis: Optional[float] = None

    for code in codes:
        if code in prefetched_by_stn:
            seg = dict(prefetched_by_stn[code])
            segments.append(seg)
            v = float(seg["minVisibilityM"])
            if worst_vis is None or v < worst_vis:
                worst_vis = v
            continue
        if code in prefetched_seen:
            # Prefetched payload (e.g. partial mock) listed this station without per-segment visibility.
            # Only reuse top-level minVisibilityM when no other station is in the payload, so a
            # worse feeder station's visibility never leaks into the connecting leg's station.
            if prefetched_top_vis is not None and not prefetched_is_fallback and len(prefetched_seen) == 1:
                seg_stub = {
                    "station": code,
                    "minVisibilityM": prefetched_top_vis,
                    "fogCategory": classify_visibility_m(prefetched_top_vis),
                    "isPartial": bool(prefetched_weather.get("isPartial", False)),
                    "source": prefetched_weather.get("source", "open-meteo"),
                    "kind": prefetched_weather.get("kind", "forecast"),
                }
                segments.append(seg_stub)
                if worst_vis is None or prefetched_top_vis < worst_vis:
                    worst_vis = prefetched_top_vis
            continue
        info = stations.get(code)
        if not info:
            unknown_stations.append(code)
            continue
        if prefetched_is_fallback and code == stn:
            continue
        obs = fetch_station_visibility(info["lat"], info["lon"], now_ist=now_ist)
        if obs:
            segments.append({"station": code, "name": info["name"], **obs})
            v = float(obs["minVisibilityM"])
            if worst_vis is None or v < worst_vis:
                worst_vis = v

    stations_requested = len(codes)
    if not segments:
        reason = "unknown_station" if (unknown_stations and len(unknown_stations) == stations_requested) else "forecast_unavailable"
        return {
            **_fallback_weather(fallback_fog, reason, stations_requested=stations_requested),
            "leg": leg,
            "routeBasis": route_basis,
            "routeSpecific": route_specific,
            "stationsUnknown": unknown_stations,
        }

    stations_matched = len(segments)
    any_seg_partial = any(bool(seg.get("isPartial")) for seg in segments)
    unknown_route_basis = route_basis in (
        "transfer_station_only_unknown_origin",
        "transfer_station_only_unmapped_origin",
        "explicit_route_missing_transfer",
    )
    is_partial = (stations_matched < stations_requested) or any_seg_partial or unknown_route_basis

    warning_parts: List[str] = []
    if route_basis == "transfer_station_only_unknown_origin":
        warning_parts.append("connecting-train inbound route unavailable; evaluated at transfer station only")
    elif route_basis == "transfer_station_only_unmapped_origin":
        warning_parts.append("connecting-train origin is outside mapped demo corridor; evaluated at transfer station only")
    elif route_basis == "explicit_route_missing_transfer":
        warning_parts.append(f"supplied route does not include transfer station {stn}")
    elif route_basis == "demo_corridor_approximation":
        warning_parts.append("using demo corridor approximation (not verified train route)")
    if stations_matched < stations_requested:
        warning_parts.append(f"{stations_matched}/{stations_requested} route stations matched")
    if unknown_stations:
        warning_parts.append(f"unmapped stations: {', '.join(unknown_stations)}")
    if any_seg_partial:
        warning_parts.append("one or more stations have incomplete hourly windows")
    coverage_warning = f"Route weather notice ({leg}): {'; '.join(warning_parts)}." if warning_parts else None

    return {
        "fogCategory": classify_visibility_m(worst_vis),
        "minVisibilityM": worst_vis,
        "segments": segments,
        "stationsRequested": stations_requested,
        "stationsMatched": stations_matched,
        "stationsUnknown": unknown_stations,
        "isPartial": is_partial,
        "coverageWarning": coverage_warning,
        "routeBasis": route_basis,
        "routeSpecific": route_specific,
        "leg": leg,
        "source": "open-meteo",
        "kind": "forecast",
    }
