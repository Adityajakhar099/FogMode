"""Train status providers with explicit provenance tagging."""
from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

SCENARIO_DIR = Path(__file__).resolve().parents[1] / "scenarios"


def load_scenario(name: str) -> Dict[str, Any]:
    path = SCENARIO_DIR / f"{name}.json"
    if not path.exists():
        path = SCENARIO_DIR / "fog_patch.json"
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


class StatusProvider:
    """Common interface so the Evaluator never depends on a single external API."""

    def clock(self, trip: Dict[str, Any], now_epoch: float) -> Tuple[float, Dict[str, Any]]:
        raise NotImplementedError

    def fetch(
        self,
        train_no: str,
        date: str,
        transfer_stn: str,
        now_min: float,
        trip: Dict[str, Any],
        leg: str = "leg1",
    ) -> Optional[Dict[str, Any]]:
        raise NotImplementedError


class SimulatorProvider(StatusProvider):
    """Deterministic scenario replay for demos, local dev, and automated tests."""

    def __init__(self, scenario_name: str = "fog_patch"):
        self.scenario = load_scenario(scenario_name)

    def clock(self, trip: Dict[str, Any], now_epoch: float) -> Tuple[float, Dict[str, Any]]:
        step = float(trip.get("simStep", 10))
        prev_now = float(trip.get("simNowMin", 0))
        # Start at t=30 on the first tick if currently 0 so the first evaluation has data
        now_min = 30.0 if prev_now == 0 else min(240.0, prev_now + step)
        return now_min, {"simNowMin": now_min}

    def fetch(
        self,
        train_no: str,
        date: str,
        transfer_stn: str,
        now_min: float,
        trip: Dict[str, Any],
        leg: str = "leg1",
    ) -> Optional[Dict[str, Any]]:
        if leg == "leg1" and trip.get("dropFeed"):
            return None

        key = "reports" if leg == "leg1" else "leg2Reports"
        visible = [r for r in self.scenario.get(key, []) if r["t"] <= now_min]
        if not visible:
            return None
        r = visible[-1]
        return {
            "t_min": float(r["t"]),
            "delay_min": float(r["delay"]),
            "run_left_min": float(r["runLeft"]),
            "source": f"simulator:{self.scenario['name']}",
            "kind": "simulated",
        }


class HttpProvider(StatusProvider):
    """Optional adapter for a permitted third-party rail running-status JSON endpoint."""

    def __init__(self, base_url: Optional[str] = None, api_key: Optional[str] = None, timeout_s: float = 3.0):
        self.base_url = (base_url or os.environ.get("RAIL_API_URL", "")).rstrip("/")
        self.api_key = api_key or os.environ.get("RAIL_API_KEY", "")
        self.timeout_s = timeout_s

    def clock(self, trip: Dict[str, Any], now_epoch: float) -> Tuple[float, Dict[str, Any]]:
        origin = float(trip.get("originEpoch", now_epoch))
        return max(0.0, (now_epoch - origin) / 60.0), {}

    def fetch(
        self,
        train_no: str,
        date: str,
        transfer_stn: str,
        now_min: float,
        trip: Dict[str, Any],
        leg: str = "leg1",
    ) -> Optional[Dict[str, Any]]:
        if not self.base_url:
            return None
        url = f"{self.base_url}/status?train={train_no}&date={date}&station={transfer_stn}"
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return {
                "t_min": float(data.get("t_min", now_min)),
                "delay_min": float(data["delay_min"]),
                "run_left_min": float(data.get("run_left_min", 60.0)),
                "source": "http-provider",
                "kind": data.get("kind", "observed"),
            }
        except Exception:
            # Degrade gracefully: staleness widens sigma instead of crashing
            return None


def get_provider(trip: Dict[str, Any]) -> StatusProvider:
    if trip.get("provider", "sim") == "http":
        return HttpProvider()
    return SimulatorProvider(trip.get("scenario", "fog_patch"))
