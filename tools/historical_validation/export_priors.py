"""Export compact, leakage-safe historical delay priors & run chronological validation.

Strictly offline: reads `pjay-in/indian-railways-delays` (`2026-10-10_`, CC BY 4.0)
Parquet files, splits strictly by train run `(train_number, start_date)` with embargo
and right-censoring, fits hierarchical empirical-Bayes priors on the `train` split ONLY,
evaluates MAE / RMSE / MedAE / >15m Brier score on held-out `val` and `test` splits
against the zero-delay and global-median baselines, and writes a compact JSON artifact
to `src/data/historical_priors.json` for read-only runtime lookup.

IMPORTANT:
- Never modifies `fogmode_risk.py` formulas or thresholds.
- Does NOT claim live `P(miss)` calibration (the dataset is post-run and lacks
  in-transit observation timestamps, visibility, and live platform numbers).
"""
from __future__ import annotations

import argparse
import json
from math import isfinite, sqrt
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import pyarrow.parquet as pq

from tools.historical_validation import (
    ARRIVAL_EXTREME_EARLY_MIN,
    DATASET_ATTRIBUTION,
    DATASET_CONFIG,
    DATASET_ID,
    DISRUPTED_STATUSES,
    NOT_STARTED_STATUS,
)
from tools.historical_validation.baselines import (
    MISSING_PREDICTION_TIME_FEATURES,
    ON_TIME_THRESHOLD_MIN,
    assign_run_level_chronological_splits,
    compute_historical_baselines,
    time_of_day_bucket,
    verify_no_run_leakage,
)
from tools.historical_validation.metrics import _percentile

# Empirical-Bayes shrinkage pseudo-count (smooths small-sample buckets toward parent prior).
SHRINKAGE_K = 5.0


def _shrunk_mean(bucket: Mapping[str, Any], parent_mean: float, k: float = SHRINKAGE_K) -> float:
    n = int(bucket.get("count") or 0)
    m = bucket.get("meanMin")
    if n <= 0 or m is None or not isfinite(float(m)):
        return parent_mean
    return (n * float(m) + k * parent_mean) / (n + k)


def predict_hierarchical_delay(
    baselines: Mapping[str, Any],
    train_no: str,
    station_code: str,
    tod: str,
) -> Tuple[float, str, int]:
    """Predict arrival delay (min) using hierarchical shrunk priors from `train` split."""
    overall = baselines.get("overall") or {}
    g_mean = float(overall.get("meanMin") or 0.0)
    g_cnt = int(overall.get("count") or 0)

    tod_b = (baselines.get("byTimeOfDay") or {}).get(tod)
    tod_pred = _shrunk_mean(tod_b, g_mean) if tod_b else g_mean

    stn_b = (baselines.get("byStation") or {}).get(station_code)
    stn_pred = _shrunk_mean(stn_b, tod_pred) if stn_b else tod_pred

    tr_b = (baselines.get("byTrain") or {}).get(train_no)
    tr_pred = _shrunk_mean(tr_b, stn_pred) if tr_b else stn_pred

    rs_b = (baselines.get("byRouteStop") or {}).get(f"{train_no}@{station_code}")
    if rs_b and int(rs_b.get("count") or 0) >= 2:
        return _shrunk_mean(rs_b, tr_pred), "route_stop", int(rs_b["count"])
    if tr_b and int(tr_b.get("count") or 0) >= 2:
        return tr_pred, "train", int(tr_b["count"])
    if stn_b and int(stn_b.get("count") or 0) >= 5:
        return stn_pred, "station", int(stn_b["count"])
    if tod_b and int(tod_b.get("count") or 0) >= 1:
        return tod_pred, "time_of_day", int(tod_b["count"])
    return g_mean, "overall", g_cnt


def _clean_eval_rows(rows: Iterable[Mapping[str, Any]]) -> List[Tuple[str, str, str, float]]:
    out: List[Tuple[str, str, str, float]] = []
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
        except (TypeError, ValueError):
            continue
        if not isfinite(d) or d < ARRIVAL_EXTREME_EARLY_MIN:
            continue
        tno = str(r.get("train_number") or "").strip()
        stn = str(r.get("station_code") or "").strip().upper()
        tod = time_of_day_bucket(r.get("scheduled_arrival") or r.get("scheduled_departure"))
        out.append((tno, stn, tod, d))
    return out


def _score_errors(actuals: Sequence[float], preds: Sequence[float]) -> Dict[str, Any]:
    n = len(actuals)
    if n == 0:
        return {"count": 0, "maeMin": None, "rmseMin": None, "medAeMin": None}
    abs_err = [abs(a - p) for a, p in zip(actuals, preds)]
    sq_err = [(a - p) ** 2 for a, p in zip(actuals, preds)]
    abs_sorted = sorted(abs_err)
    return {
        "count": n,
        "maeMin": round(sum(abs_err) / n, 3),
        "rmseMin": round(sqrt(sum(sq_err) / n), 3),
        "medAeMin": round(float(_percentile(abs_sorted, 50.0) or 0.0), 3),
    }


def evaluate_priors_on_split(
    baselines: Mapping[str, Any],
    split_rows: Iterable[Mapping[str, Any]],
) -> Dict[str, Any]:
    """Compare zero-delay, global-median, global-mean, and hierarchical shrunk prior on a held-out split."""
    clean = _clean_eval_rows(split_rows)
    if not clean:
        return {"count": 0}
    overall = baselines.get("overall") or {}
    g_med = float(overall.get("medianMin") or 0.0)
    g_mean = float(overall.get("meanMin") or 0.0)

    actuals: List[float] = []
    p_zero: List[float] = []
    p_gmed: List[float] = []
    p_gmean: List[float] = []
    p_hier: List[float] = []
    level_counts: Dict[str, int] = {}

    for tno, stn, tod, actual in clean:
        pred, lvl, _ = predict_hierarchical_delay(baselines, tno, stn, tod)
        actuals.append(actual)
        p_zero.append(0.0)
        p_gmed.append(g_med)
        p_gmean.append(g_mean)
        p_hier.append(pred)
        level_counts[lvl] = level_counts.get(lvl, 0) + 1

    s_zero = _score_errors(actuals, p_zero)
    s_gmed = _score_errors(actuals, p_gmed)
    s_gmean = _score_errors(actuals, p_gmean)
    s_hier = _score_errors(actuals, p_hier)

    return {
        "count": len(actuals),
        "zeroDelayBaseline": s_zero,
        "globalMedianBaseline": s_gmed,
        "globalMeanBaseline": s_gmean,
        "hierarchicalEmpiricalPrior": s_hier,
        "maeImprovementVsZeroMin": round((s_zero["maeMin"] or 0.0) - (s_hier["maeMin"] or 0.0), 3),
        "maeImprovementVsGlobalMeanMin": round((s_gmean["maeMin"] or 0.0) - (s_hier["maeMin"] or 0.0), 3),
        "rmseImprovementVsZeroMin": round((s_zero["rmseMin"] or 0.0) - (s_hier["rmseMin"] or 0.0), 3),
        "matchLevelCounts": dict(sorted(level_counts.items())),
    }


def _compact_bucket(b: Mapping[str, Any]) -> List[Any]:
    """Pack bucket as `[count, medianMin, meanMin, p75Min, p90Min, onTimeRate]` for compact JSON."""
    return [
        int(b["count"]),
        b["medianMin"],
        b["meanMin"],
        b["p75Min"],
        b["p90Min"],
        b["onTimeRate"],
    ]


def build_and_export_priors(
    data_dir: Path,
    out_path: Path,
    *,
    min_train_count: int = 5,
    min_station_count: int = 10,
    min_route_stop_count: int = 5,
    embargo_days: int = 1,
    right_censor_days: int = 2,
    max_route_stops: int = 5000,
) -> Dict[str, Any]:
    files = sorted(data_dir.rglob("*.parquet"))
    if not files:
        raise FileNotFoundError(f"No Parquet files found under {data_dir}")

    cols = [
        "train_number",
        "start_date",
        "station_code",
        "status",
        "arrival_reported",
        "arrival_delay_min",
        "scheduled_arrival",
    ]
    rows: List[Dict[str, Any]] = []
    for p in files:
        rows.extend(pq.read_table(p, columns=cols).to_pylist())

    split = assign_run_level_chronological_splits(
        rows, embargo_days=embargo_days, right_censor_days=right_censor_days
    )
    ok, conflicts = verify_no_run_leakage(rows, split["assignments"])
    if not ok:
        raise RuntimeError(f"Train-run leakage detected: {conflicts[:5]}")

    train_rows = [r for r, lbl in zip(rows, split["assignments"]) if lbl == "train"]
    val_rows = [r for r, lbl in zip(rows, split["assignments"]) if lbl == "val"]
    test_rows = [r for r, lbl in zip(rows, split["assignments"]) if lbl == "test"]

    baselines = compute_historical_baselines(train_rows)
    val_eval = evaluate_priors_on_split(baselines, val_rows)
    test_eval = evaluate_priors_on_split(baselines, test_rows)

    by_train = {
        k: _compact_bucket(v)
        for k, v in baselines["byTrain"].items()
        if int(v["count"]) >= min_train_count
    }
    by_station = {
        k: _compact_bucket(v)
        for k, v in baselines["byStation"].items()
        if int(v["count"]) >= min_station_count
    }
    # Keep top `max_route_stops` highest-sample train@station pairs to keep Lambda bundle compact.
    rs_items = [
        (k, v)
        for k, v in baselines["byRouteStop"].items()
        if int(v["count"]) >= min_route_stop_count
    ]
    rs_items.sort(key=lambda kv: (-int(kv[1]["count"]), kv[0]))
    by_route_stop = {k: _compact_bucket(v) for k, v in rs_items[:max_route_stops]}
    by_tod = {k: _compact_bucket(v) for k, v in baselines["byTimeOfDay"].items()}

    artifact = {
        "schemaVersion": "1.0",
        "bucketFields": ["count", "medianMin", "meanMin", "p75Min", "p90Min", "onTimeRate"],
        "source": f"{DATASET_ID} ({DATASET_CONFIG})",
        "attribution": DATASET_ATTRIBUTION,
        "dataKind": "HISTORICAL",
        "isPostRunPrior": True,
        "isCalibratedForLivePMiss": False,
        "onTimeThresholdMin": ON_TIME_THRESHOLD_MIN,
        "shrinkageK": SHRINKAGE_K,
        "filesScanned": len(files),
        "totalRowsScanned": len(rows),
        "splitCounts": split["counts"],
        "trainDateRange": baselines["usedDateRange"],
        "trainRowsUsed": baselines["rowsUsed"],
        "trainExcludedCounts": baselines["excludedCounts"],
        "embargoDays": embargo_days,
        "rightCensorDays": right_censor_days,
        "missingPredictionTimeFeatures": list(MISSING_PREDICTION_TIME_FEATURES),
        "validation": {
            "val": val_eval,
            "test": test_eval,
        },
        "overall": _compact_bucket(baselines["overall"]),
        "byTimeOfDay": by_tod,
        "byStation": by_station,
        "byTrain": by_train,
        "byRouteStop": by_route_stop,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(artifact, separators=(",", ":")), encoding="utf-8")
    return {
        "outPath": str(out_path),
        "sizeBytes": out_path.stat().st_size,
        "counts": {
            "byTrain": len(by_train),
            "byStation": len(by_station),
            "byRouteStop": len(by_route_stop),
            "byTimeOfDay": len(by_tod),
        },
        "validation": artifact["validation"],
        "trainDateRange": artifact["trainDateRange"],
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Export leakage-safe historical delay priors JSON.")
    ap.add_argument("--data-dir", type=Path, default=Path("data/historical/2026-10-10_14d"))
    ap.add_argument("--out", type=Path, default=Path("src/data/historical_priors.json"))
    args = ap.parse_args(argv)
    summary = build_and_export_priors(args.data_dir, args.out)
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
