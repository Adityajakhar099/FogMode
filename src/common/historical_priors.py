"""Read-only, leakage-safe runtime loader for historical railway delay priors.

Reads the compact JSON artifact built offline by
`tools/historical_validation/export_priors.py` from strictly `train`-split rows of
`pjay-in/indian-railways-delays` (`2026-10-10_`, CC BY 4.0).

IMPORTANT:
- Fail-safe: missing or corrupt artifact returns `available=False` and never raises.
- Distinct from live data: every response carries `dataKind="HISTORICAL"` and
  `isCalibratedForLivePMiss=False`. It is surfaced alongside live risk assessments
  and optionally blended into `fogmode_risk.py` via the explicit, bounded Empirical-Bayes
  `blend_historical_prior()` helper when a live leg is stale or far out (never overwrites
  live delays or claims live `P(miss)` calibration).
"""
from __future__ import annotations

import json
import os
from math import isfinite
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

DEFAULT_PRIORS_PATH = Path(__file__).resolve().parents[1] / "data" / "historical_priors.json"

_CACHE: Dict[str, Optional[Dict[str, Any]]] = {}


def _confidence_tier(n: int) -> str:
    if n >= 30:
        return "HIGH"
    if n >= 10:
        return "MEDIUM"
    if n >= 3:
        return "LOW"
    return "INSUFFICIENT"


def _unpack_bucket(raw: Any) -> Optional[Dict[str, Any]]:
    """Unpack compact `[count, medianMin, meanMin, p75Min, p90Min, onTimeRate]` list."""
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)) or len(raw) < 6:
        return None
    try:
        cnt = int(raw[0])
    except (TypeError, ValueError):
        return None
    if cnt <= 0:
        return None
    return {
        "count": cnt,
        "confidence": _confidence_tier(cnt),
        "medianMin": raw[1],
        "meanMin": raw[2],
        "p75Min": raw[3],
        "p90Min": raw[4],
        "onTimeRate": raw[5],
    }


def _tod_bucket_from_hhmm(sched_hhmm: Optional[str]) -> str:
    if not sched_hhmm or not isinstance(sched_hhmm, str) or ":" not in sched_hhmm:
        return "unknown"
    try:
        hh = int(sched_hhmm.strip().split(":")[0][-2:])
    except ValueError:
        return "unknown"
    if 0 <= hh < 6:
        return "night_00_05"
    if 6 <= hh < 12:
        return "morning_06_11"
    if 12 <= hh < 18:
        return "afternoon_12_17"
    if 18 <= hh < 24:
        return "evening_18_23"
    return "unknown"


def _shrunk_mean(bucket: Mapping[str, Any], parent_mean: float, k: float) -> float:
    n = int(bucket.get("count") or 0)
    m = bucket.get("meanMin")
    if n <= 0 or m is None or not isfinite(float(m)):
        return parent_mean
    return (n * float(m) + k * parent_mean) / (n + k)


def load_priors(priors_path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """Load and cache the historical priors JSON artifact. Never raises."""
    env_p = os.environ.get("HISTORICAL_PRIORS_PATH", "").strip()
    path = Path(priors_path) if priors_path is not None else (Path(env_p) if env_p else DEFAULT_PRIORS_PATH)
    key = str(path.resolve())
    if key in _CACHE:
        return _CACHE[key]
    try:
        if not path.exists():
            _CACHE[key] = None
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or "overall" not in data:
            _CACHE[key] = None
            return None
        _CACHE[key] = data
        return data
    except Exception:
        _CACHE[key] = None
        return None


def clear_cache() -> None:
    _CACHE.clear()


def lookup_historical_context(
    train_no: Optional[str],
    station_code: Optional[str],
    sched_hhmm: Optional[str] = None,
    *,
    priors_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Return hierarchical empirical-Bayes historical arrival-delay context for a train stop.

    Falls back gracefully through `route_stop` -> `train` -> `station` -> `time_of_day` -> `overall`.
    Returns `available=False` when the priors artifact is absent or empty.
    """
    data = load_priors(priors_path)
    if not data:
        return {
            "available": False,
            "dataKind": "HISTORICAL",
            "isCalibratedForLivePMiss": False,
            "matchLevel": "unavailable",
            "reason": "priors_artifact_unavailable",
        }

    overall = _unpack_bucket(data.get("overall"))
    if not overall:
        return {
            "available": False,
            "dataKind": "HISTORICAL",
            "isCalibratedForLivePMiss": False,
            "matchLevel": "unavailable",
            "reason": "priors_empty",
        }

    k = float(data.get("shrinkageK") or 5.0)
    tno = str(train_no or "").strip()
    stn = str(station_code or "").strip().upper()
    tod = _tod_bucket_from_hhmm(sched_hhmm)

    g_mean = float(overall["meanMin"] or 0.0)
    tod_b = _unpack_bucket((data.get("byTimeOfDay") or {}).get(tod))
    tod_pred = _shrunk_mean(tod_b, g_mean, k) if tod_b else g_mean

    stn_b = _unpack_bucket((data.get("byStation") or {}).get(stn)) if stn else None
    stn_pred = _shrunk_mean(stn_b, tod_pred, k) if stn_b else tod_pred

    tr_b = _unpack_bucket((data.get("byTrain") or {}).get(tno)) if tno else None
    tr_pred = _shrunk_mean(tr_b, stn_pred, k) if tr_b else stn_pred

    rs_b = _unpack_bucket((data.get("byRouteStop") or {}).get(f"{tno}@{stn}")) if (tno and stn) else None

    if rs_b and rs_b["count"] >= 3:
        selected, level, pred = rs_b, "route_stop", _shrunk_mean(rs_b, tr_pred, k)
    elif tr_b and tr_b["count"] >= 3:
        selected, level, pred = tr_b, "train", tr_pred
    elif stn_b and stn_b["count"] >= 10:
        selected, level, pred = stn_b, "station", stn_pred
    elif tod_b and tod_b["count"] >= 1:
        selected, level, pred = tod_b, "time_of_day", tod_pred
    else:
        selected, level, pred = overall, "overall", g_mean

    out: Dict[str, Any] = {
        "available": True,
        "dataKind": "HISTORICAL",
        "source": str(data.get("source") or "pjay-in/indian-railways-delays (2026-10-10_)"),
        "trainDateRange": data.get("trainDateRange"),
        "isPostRunPrior": True,
        "isCalibratedForLivePMiss": False,
        "matchLevel": level,
        "timeOfDayBucket": tod,
        "shrunkExpectedDelayMin": round(pred, 1),
        "count": selected["count"],
        "confidence": selected["confidence"],
        "medianMin": selected["medianMin"],
        "meanMin": selected["meanMin"],
        "p75Min": selected["p75Min"],
        "p90Min": selected["p90Min"],
        "onTimeRate": selected["onTimeRate"],
    }
    return out


def build_trip_historical_context(
    leg1_train: Optional[str],
    leg2_train: Optional[str],
    transfer_stn: Optional[str],
    sched_arr: Optional[str] = None,
    sched_dep: Optional[str] = None,
    *,
    legs: Optional[Sequence[Mapping[str, Any]]] = None,
    transfers: Optional[Sequence[Mapping[str, Any]]] = None,
    priors_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Build combined historical context for a 2-leg or multi-leg trip (fail-safe)."""
    l1 = lookup_historical_context(leg1_train, transfer_stn, sched_arr, priors_path=priors_path)
    l2 = lookup_historical_context(leg2_train, transfer_stn, sched_dep, priors_path=priors_path)
    ctx: Dict[str, Any] = {
        "available": bool(l1.get("available") or l2.get("available")),
        "dataKind": "HISTORICAL",
        "isCalibratedForLivePMiss": False,
        "leg1": l1,
        "leg2": l2,
    }
    if legs and transfers and len(transfers) > 1:
        per_tr: List[Dict[str, Any]] = []
        for idx, tr in enumerate(transfers):
            stn = tr.get("station")
            lf = legs[idx] if idx < len(legs) else {}
            lt = legs[idx + 1] if idx + 1 < len(legs) else {}
            per_tr.append(
                {
                    "transferIndex": idx,
                    "station": stn,
                    "arriving": lookup_historical_context(lf.get("train"), stn, tr.get("schedArr") or lf.get("schedArr"), priors_path=priors_path),
                    "departing": lookup_historical_context(lt.get("train"), stn, tr.get("schedDep") or lt.get("schedDep"), priors_path=priors_path),
                }
            )
        ctx["perTransfer"] = per_tr
    return ctx
