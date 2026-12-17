"""Route-aware fog & visibility intelligence powered by Open-Meteo (zero external deps)."""
from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from common.fogmode_risk import classify_visibility_m

STATIONS_PATH = Path(__file__).resolve().parents[1] / "data" / "stations.json"
OPEN_METEO_URL = (
    "https://api.open-meteo.com/v1/forecast"
    "?latitude={lat}&longitude={lon}"
    "&hourly=visibility,relative_humidity_2m,temperature_2m,wind_speed_10m"
    "&forecast_days=1&timezone=Asia%2FKolkata"
)

# Ordered northern-India fog corridor for route-segment lookup
DEMO_CORRIDOR = ["NDLS", "GZB", "ALJN", "TDL", "ETW", "CNB", "LKO", "PRYJ", "BSB", "DDU", "PNBE"]


def load_stations() -> Dict[str, Dict[str, Any]]:
    with STATIONS_PATH.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def fetch_station_visibility(lat: float, lon: float, timeout_s: float = 2.5) -> Optional[Dict[str, Any]]:
    """Fetch near-term worst visibility (next 4 hours) from Open-Meteo."""
    url = OPEN_METEO_URL.format(lat=lat, lon=lon)
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "FogMode/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        hourly = data.get("hourly", {})
        vis_list = [v for v in hourly.get("visibility", [])[:6] if v is not None]
        if not vis_list:
            return None
        min_vis = float(min(vis_list))
        cur_vis = float(vis_list[0])
        hum = hourly.get("relative_humidity_2m", [None])[0]
        temp = hourly.get("temperature_2m", [None])[0]
        return {
            "currentVisibilityM": cur_vis,
            "minVisibilityM": min_vis,
            "humidityPct": hum,
            "tempC": temp,
            "fogCategory": classify_visibility_m(min_vis),
            "source": "open-meteo",
            "kind": "forecast",
        }
    except Exception:
        return None


def get_corridor_fog(transfer_stn: str, fallback_fog: str = "dense", enable_live: bool = True) -> Dict[str, Any]:
    """Inspect up to 3 stations leading into `transfer_stn` and return the worst-case fog profile."""
    stations = load_stations()
    if not enable_live or transfer_stn not in stations:
        return {
            "fogCategory": fallback_fog,
            "minVisibilityM": None,
            "segments": [],
            "source": "manual-preset",
            "kind": "estimated",
        }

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
        obs = fetch_station_visibility(info["lat"], info["lon"])
        if obs:
            segments.append({"station": code, "name": info["name"], **obs})
            if worst_vis is None or obs["minVisibilityM"] < worst_vis:
                worst_vis = obs["minVisibilityM"]

    if not segments:
        return {
            "fogCategory": fallback_fog,
            "minVisibilityM": None,
            "segments": [],
            "source": "manual-preset",
            "kind": "estimated",
        }

    return {
        "fogCategory": classify_visibility_m(worst_vis),
        "minVisibilityM": worst_vis,
        "segments": segments,
        "source": "open-meteo",
        "kind": "forecast",
    }
