"""Train status providers with explicit provenance tagging."""
from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
import urllib.request
from math import isfinite
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from common.fogmode_risk import normalize_train_status
from common.http_retry import urlopen_with_retry
from common.observability import categorize_error, emit_metrics, log_event


def _reject_non_finite_constant(val: str) -> Any:
    raise ValueError(f"Non-finite JSON constant rejected: {val}")


def _finite_float(val: Any, name: str) -> float:
    if isinstance(val, bool):
        raise ValueError(f"{name} must be numeric, not bool")
    f = float(val)
    if not isfinite(f):
        raise ValueError(f"{name} must be finite")
    return f

SCENARIO_DIR = Path(__file__).resolve().parents[1] / "scenarios"
_SCENARIO_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def load_scenario(name: str) -> Dict[str, Any]:
    if not isinstance(name, str) or not _SCENARIO_NAME_RE.fullmatch(name):
        raise ValueError("Invalid scenario name")
    base = SCENARIO_DIR.resolve()
    path = (SCENARIO_DIR / f"{name}.json").resolve()
    if path.parent != base:
        raise ValueError("Invalid scenario name")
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
        # Start at t=30 on the first tick if currently 0; run to t=340 so demo shows arrival + leg-2 departure outcome
        now_min = 30.0 if prev_now == 0 else min(340.0, prev_now + step)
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
        if leg == "leg2" and trip.get("dropFeedLeg2"):
            return None

        if leg == "leg1":
            key = "reports"
        elif leg == "leg2":
            key = "leg2Reports"
        else:
            key = f"{leg}Reports"
        visible = [r for r in self.scenario.get(key, []) if r["t"] <= now_min]
        if not visible:
            return None
        r = visible[-1]
        delay = float(r["delay"]) if r.get("delay") is not None else None
        run_left = float(r["runLeft"]) if r.get("runLeft") is not None else None
        rep: Dict[str, Any] = {
            "t_min": float(r["t"]),
            "delay_min": delay,
            "run_left_min": run_left,
            "status": normalize_train_status(r.get("status"), has_delay=delay is not None),
            "source": f"simulator:{self.scenario['name']}",
            "kind": "simulated",
        }
        if r.get("terminatedAt") is not None:
            rep["terminated_at"] = str(r["terminatedAt"]).upper()
        if r.get("terminatedBeforeTransfer") is not None:
            rep["terminated_before_transfer"] = bool(r["terminatedBeforeTransfer"])
        if r.get("platform") is not None:
            rep["platform"] = r["platform"]
        return rep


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
        qs = urllib.parse.urlencode({"train": str(train_no), "date": str(date), "station": str(transfer_stn)})
        url = f"{self.base_url}/status?{qs}"
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(url, headers=headers)
        t0 = time.monotonic()
        attempts = 1
        try:
            raw_bytes, attempts = urlopen_with_retry(req, timeout_s=self.timeout_s, max_retries=1)
            data = json.loads(raw_bytes.decode("utf-8"), parse_constant=_reject_non_finite_constant)
            dur_ms = (time.monotonic() - t0) * 1000.0
            if not isinstance(data, dict):
                emit_metrics(
                    {"ProviderRequestFailure": 1, "ProviderLatency": dur_ms},
                    dimensions={"Provider": "http"},
                    units={"ProviderRequestFailure": "Count", "ProviderLatency": "Milliseconds"},
                )
                return None
            delay = _finite_float(data["delay_min"], "delay_min") if data.get("delay_min") is not None else None
            run_left = _finite_float(data["run_left_min"], "run_left_min") if data.get("run_left_min") is not None else None
            raw_t = data.get("t_min")
            t_min = _finite_float(now_min if raw_t is None else raw_t, "t_min")
            status = normalize_train_status(data.get("status"), has_delay=delay is not None)
            rep: Dict[str, Any] = {
                "t_min": t_min,
                "delay_min": delay,
                "run_left_min": run_left,
                "status": status,
                "source": "http-provider",
                "kind": data.get("kind", "observed"),
            }
            if data.get("terminated_at") is not None:
                rep["terminated_at"] = str(data["terminated_at"]).upper()
            if data.get("terminated_before_transfer") is not None:
                rep["terminated_before_transfer"] = bool(data["terminated_before_transfer"])
            if data.get("platform") is not None:
                rep["platform"] = data["platform"]
            emit_metrics(
                {"ProviderRequestSuccess": 1, "ProviderLatency": dur_ms},
                dimensions={"Provider": "http"},
                units={"ProviderRequestSuccess": "Count", "ProviderLatency": "Milliseconds"},
            )
            return rep
        except Exception as exc:
            dur_ms = (time.monotonic() - t0) * 1000.0
            emit_metrics(
                {"ProviderRequestFailure": 1, "ProviderLatency": dur_ms},
                dimensions={"Provider": "http"},
                units={"ProviderRequestFailure": "Count", "ProviderLatency": "Milliseconds"},
            )
            log_event(
                severity="WARN",
                service="fogmode-common",
                operation="http_provider_fetch",
                outcome="failure",
                error_category=categorize_error(exc),
                duration_ms=dur_ms,
                fields={"errorType": type(exc).__name__, "attempts": getattr(exc, "_http_attempts", attempts)},
            )
            # Degrade gracefully: staleness widens sigma instead of crashing
            return None


class RailRadarProvider(StatusProvider):
    """Real-time Indian Railways tracking adapter powered by RailRadar API."""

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
        import time as _time
        from common.railradar import fetch_live_train

        origin = float(trip.get("originEpoch", _time.time()))
        now_epoch = origin + now_min * 60.0
        return fetch_live_train(
            train_no=train_no,
            date_str=date,
            transfer_stn=transfer_stn,
            now_min=now_min,
            now_epoch=now_epoch,
            origin_epoch=origin,
            leg=leg,
        )


def get_provider(trip: Dict[str, Any]) -> StatusProvider:
    prov = trip.get("provider", "sim")
    if prov == "railradar":
        return RailRadarProvider()
    if prov == "http":
        return HttpProvider()
    return SimulatorProvider(trip.get("scenario", "fog_patch"))
