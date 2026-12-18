"""Evaluate variance-weighted Empirical-Bayes historical-prior blending on untouched val/test splits.

Tests TWO strictly out-of-sample experiments on `pjay-in/indian-railways-delays` (2026-10-10_):
  1. Upstream-to-downstream in-transit delay prediction:
     Given a train run's earlier reported arrival delay `d_prev` at stop `seq - lag`
     (for `lag` in {3, 5, 10} stops, representing lead times when live delay has not yet
     reached the transfer station), compare:
       - Live persistence (`d_prev`, baseline)
       - Pure historical prior (`mu_hist`, fit strictly on `train` split)
       - Variance-weighted Empirical-Bayes mixture blend (`(1-w)*d_prev + w*mu_hist`)
     Metrics: MAE, RMSE, MedAE, and binary `delay > 15 min` Brier score & ECE.
  2. Connection-risk (`p_miss`) evaluation across realistic planned buffers (15, 30, 45, 60 min):
     Compare `p_miss` using `d_prev` (baseline) vs blended `mu_blend` & mixture `sigma_blend`
     (law of total variance: never shrinks `sigma` below `sigma_live`).
     Metrics: Brier score, log-loss, ECE (10-bin), accuracy, false-alarm rate (FAR @ p>=0.5),
     missed-alert rate (MAR @ p<0.5).

Hyperparameter (`max_prior_weight`) is swept on `val` ONLY; `test` is evaluated ONCE.
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from math import erf, isfinite, log, sqrt
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence, Tuple

import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from common import historical_priors as hp
from common.fogmode_risk import phi
from tools.historical_validation import ARRIVAL_EXTREME_EARLY_MIN, DISRUPTED_STATUSES, NOT_STARTED_STATUS
from tools.historical_validation.baselines import assign_run_level_chronological_splits, verify_no_run_leakage
from tools.historical_validation.metrics import _percentile


def _extract_runs(rows: Sequence[Mapping[str, Any]]) -> Dict[Tuple[str, str], List[Tuple[int, str, str, float]]]:
    runs: Dict[Tuple[str, str], List[Tuple[int, str, str, float]]] = defaultdict(list)
    for r in rows:
        st = str(r.get("status") or "").strip().lower()
        if st == NOT_STARTED_STATUS or st in DISRUPTED_STATUSES:
            continue
        if not bool(r.get("arrival_reported")):
            continue
        raw_d = r.get("arrival_delay_min")
        if raw_d is None or isinstance(raw_d, bool):
            continue
        try:
            d = float(raw_d)
            seq = int(r.get("seq"))
        except (TypeError, ValueError):
            continue
        if not isfinite(d) or d < ARRIVAL_EXTREME_EARLY_MIN:
            continue
        tno = str(r.get("train_number") or "").strip()
        sd = str(r.get("start_date") or "").strip()[:10]
        stn = str(r.get("station_code") or "").strip().upper()
        sa = r.get("scheduled_arrival")
        hhmm = f"{sa.hour:02d}:{sa.minute:02d}" if hasattr(sa, "hour") else None
        runs[(tno, sd)].append((seq, stn, hhmm or "", d))
    for k in runs:
        runs[k].sort(key=lambda x: x[0])
    return runs


def _prior_sigma(ctx: Mapping[str, Any]) -> float:
    med = ctx.get("medianMin")
    p90 = ctx.get("p90Min")
    if med is None or p90 is None:
        return 45.0
    spread = (float(p90) - float(med)) / 1.2816
    return max(15.0, min(120.0, spread))


def _blend(
    mu_live: float,
    sigma_live: float,
    ctx: Mapping[str, Any],
    horizon_factor: float,
    max_w: float,
) -> Tuple[float, float, float]:
    if not ctx.get("available"):
        return mu_live, sigma_live, 0.0
    conf = str(ctx.get("confidence") or "")
    lvl = str(ctx.get("matchLevel") or "")
    if lvl not in ("route_stop", "train", "station"):
        return mu_live, sigma_live, 0.0
    conf_f = 1.0 if conf == "HIGH" else (0.5 if conf == "MEDIUM" else 0.0)
    if conf_f <= 0.0 or horizon_factor <= 0.0 or max_w <= 0.0:
        return mu_live, sigma_live, 0.0
    mu_h = float(ctx.get("shrunkExpectedDelayMin") or ctx.get("meanMin") or 0.0)
    sig_h = _prior_sigma(ctx)
    p_live = 1.0 / (max(5.0, sigma_live) ** 2)
    p_prior = (1.0 / (sig_h ** 2)) * horizon_factor * conf_f
    w = min(max_w, p_prior / (p_live + p_prior))
    mu_b = (1.0 - w) * mu_live + w * mu_h
    sig_b = sqrt(sigma_live ** 2 + w * (1.0 - w) * ((mu_live - mu_h) ** 2))
    return mu_b, sig_b, w


def _ece(probs: Sequence[float], labels: Sequence[int], bins: int = 10) -> float:
    n = len(probs)
    if n == 0:
        return 0.0
    buckets_p = [[] for _ in range(bins)]
    buckets_y = [[] for _ in range(bins)]
    for p, y in zip(probs, labels):
        bi = min(bins - 1, max(0, int(p * bins)))
        buckets_p[bi].append(p)
        buckets_y[bi].append(y)
    err = 0.0
    for bp, by in zip(buckets_p, buckets_y):
        if bp:
            err += (len(bp) / n) * abs(sum(bp) / len(bp) - sum(by) / len(by))
    return err


def _eval_split(
    runs: Dict[Tuple[str, str], List[Tuple[int, str, str, float]]],
    priors_cache: Dict[Tuple[str, str, str], Dict[str, Any]],
    *,
    lag: int,
    sigma_live: float,
    horizon_factor: float,
    max_w: float,
) -> Dict[str, Any]:
    actuals: List[float] = []
    p_live_d: List[float] = []
    p_hist_d: List[float] = []
    p_blend_d: List[float] = []
    weights: List[float] = []

    # Connection-risk across planned buffers 15, 30, 45, 60 min (assuming leg2 on schedule)
    buffers = (15.0, 30.0, 45.0, 60.0)
    pm_base: List[float] = []
    pm_blend: List[float] = []
    pm_y: List[int] = []

    for (tno, _sd), stops in runs.items():
        if len(stops) <= lag:
            continue
        for i in range(lag, len(stops), max(1, lag)):
            _, _, _, d_prev = stops[i - lag]
            _, stn, hhmm, d_act = stops[i]
            ck = (tno, stn, hhmm[:2])
            ctx = priors_cache.get(ck)
            if ctx is None:
                ctx = hp.lookup_historical_context(tno, stn, hhmm)
                priors_cache[ck] = ctx
            if not ctx.get("available") or ctx.get("matchLevel") not in ("route_stop", "train", "station"):
                continue
            mu_h = float(ctx["shrunkExpectedDelayMin"])
            mu_b, sig_b, w = _blend(d_prev, sigma_live, ctx, horizon_factor, max_w)
            actuals.append(d_act)
            p_live_d.append(d_prev)
            p_hist_d.append(mu_h)
            p_blend_d.append(mu_b)
            weights.append(w)

            for buf in buffers:
                y = 1 if d_act > buf else 0
                pb = 1.0 - phi((buf - d_prev) / sigma_live)
                pn = 1.0 - phi((buf - mu_b) / sig_b)
                pm_base.append(max(1e-6, min(1.0 - 1e-6, pb)))
                pm_blend.append(max(1e-6, min(1.0 - 1e-6, pn)))
                pm_y.append(y)

    n = len(actuals)
    if n == 0:
        return {"n": 0}

    def _mae(preds): return round(sum(abs(a - p) for a, p in zip(actuals, preds)) / n, 3)
    def _rmse(preds): return round(sqrt(sum((a - p) ** 2 for a, p in zip(actuals, preds)) / n), 3)
    def _brier(probs): return round(sum((p - y) ** 2 for p, y in zip(probs, pm_y)) / len(pm_y), 5)
    def _ll(probs): return round(-sum(y * log(p) + (1 - y) * log(1 - p) for p, y in zip(probs, pm_y)) / len(pm_y), 5)
    def _far_mar(probs):
        pos = sum(pm_y)
        neg = len(pm_y) - pos
        fp = sum(1 for p, y in zip(probs, pm_y) if p >= 0.5 and y == 0)
        fn = sum(1 for p, y in zip(probs, pm_y) if p < 0.5 and y == 1)
        return round(fp / neg, 4) if neg else 0.0, round(fn / pos, 4) if pos else 0.0

    far_b, mar_b = _far_mar(pm_base)
    far_n, mar_n = _far_mar(pm_blend)
    return {
        "n": n,
        "lag": lag,
        "maxW": max_w,
        "avgWeight": round(sum(weights) / n, 4),
        "livePersistenceMAE": _mae(p_live_d),
        "pureHistMAE": _mae(p_hist_d),
        "blendMAE": _mae(p_blend_d),
        "maeDeltaVsLive": round(_mae(p_blend_d) - _mae(p_live_d), 3),
        "livePersistenceRMSE": _rmse(p_live_d),
        "blendRMSE": _rmse(p_blend_d),
        "pMissBrierBase": _brier(pm_base),
        "pMissBrierBlend": _brier(pm_blend),
        "pMissLogLossBase": _ll(pm_base),
        "pMissLogLossBlend": _ll(pm_blend),
        "pMissEceBase": round(_ece(pm_base, pm_y), 5),
        "pMissEceBlend": round(_ece(pm_blend, pm_y), 5),
        "farBase": far_b,
        "farBlend": far_n,
        "marBase": mar_b,
        "marBlend": mar_n,
    }


def main() -> int:
    d = Path("data/historical/2026-10-10_14d")
    cols = ["train_number", "start_date", "seq", "station_code", "status", "arrival_reported", "arrival_delay_min", "scheduled_arrival"]
    rows = []
    for p in sorted(d.rglob("*.parquet")):
        rows.extend(pq.read_table(p, columns=cols).to_pylist())
    split = assign_run_level_chronological_splits(rows, embargo_days=1, right_censor_days=2)
    ok, _ = verify_no_run_leakage(rows, split["assignments"])
    assert ok
    val_runs = _extract_runs([r for r, l in zip(rows, split["assignments"]) if l == "val"])
    test_runs = _extract_runs([r for r, l in zip(rows, split["assignments"]) if l == "test"])

    cache: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    val_sweep = {}
    for lag, sig, hf in ((3, 18.0, 0.5), (5, 25.0, 0.75), (10, 35.0, 1.0)):
        val_sweep[f"lag_{lag}"] = [
            _eval_split(val_runs, cache, lag=lag, sigma_live=sig, horizon_factor=hf, max_w=mw)
            for mw in (0.15, 0.30, 0.50)
        ]
    # Evaluate selected max_w=0.30 once on untouched test split
    test_res = {
        f"lag_{lag}": _eval_split(test_runs, cache, lag=lag, sigma_live=sig, horizon_factor=hf, max_w=0.30)
        for lag, sig, hf in ((3, 18.0, 0.5), (5, 25.0, 0.75), (10, 35.0, 1.0))
    }
    print(json.dumps({"valSweep": val_sweep, "testAtMaxW030": test_res}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
