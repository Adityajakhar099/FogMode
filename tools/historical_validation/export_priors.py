"""Export compact, leakage-safe historical delay priors & run chronological validation.

Strictly offline: reads `pjay-in/indian-railways-delays` (`2026-10-10_`, CC BY 4.0)
Parquet files, splits strictly by train run `(train_number, start_date)` with embargo
and right-censoring, fits 5-level robust Winsorized-Median hierarchical Empirical-Bayes
priors (with optional exponential recency weighting & train-class prefix level) on the
`train` split ONLY, evaluates MAE / RMSE / MedAE on held-out `val` and `test` splits
against the zero-delay, global-median, global-mean, and legacy raw-mean baselines, and
writes a compact JSON artifact to `src/data/historical_priors.json` for read-only
runtime lookup.

IMPORTANT:
- Never modifies `fogmode_risk.py` formulas or thresholds.
- Does NOT claim live `P(miss)` calibration (the dataset is post-run and lacks
  in-transit observation timestamps, visibility, and live platform numbers).
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import date, timedelta
from math import exp, isfinite, sqrt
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
    sample_confidence,
    time_of_day_bucket,
    verify_no_run_leakage,
)
from tools.historical_validation.metrics import _percentile

# Legacy fallback pseudo-count (preserved for backwards-compatibility).
SHRINKAGE_K = 5.0

# Val-selected robust hierarchical Empirical-Bayes hyperparameters (zero test leakage).
DEFAULT_ALPHA_MEDIAN = 0.65
DEFAULT_USE_WINSORIZED_MEAN = True
DEFAULT_RECENCY_TAU_DAYS = 28.0
DEFAULT_SHRINKAGE_BY_LEVEL: Dict[str, float] = {
    "time_of_day": 5.0,
    "station": 5.0,
    "train_prefix": 5.0,
    "train": 3.0,
    "route_stop": 1.5,
}


def train_prefix_bucket(train_no: Optional[str]) -> str:
    """Group Indian Railways train numbers by operational service class."""
    tno = str(train_no or "").strip()
    if not tno:
        return "other"
    if tno[0] == "0":
        return "0_special"
    if tno.startswith(("12", "22", "20")):
        return "sf_premium"
    if tno[0] in ("1", "2"):
        return "mail_exp"
    if tno[0] in ("5", "6", "7"):
        return "pass_memu"
    return "other"


def _bucket_center(
    bucket: Mapping[str, Any],
    *,
    alpha_median: float = DEFAULT_ALPHA_MEDIAN,
    use_winsorized: bool = DEFAULT_USE_WINSORIZED_MEAN,
) -> Optional[float]:
    med = bucket.get("medianMin")
    wmean = bucket.get("winsorizedMeanMin") if use_winsorized else None
    mean = wmean if (wmean is not None and isfinite(float(wmean))) else bucket.get("meanMin")
    if mean is None or not isfinite(float(mean)):
        return float(med) if (med is not None and isfinite(float(med))) else None
    if med is None or not isfinite(float(med)) or alpha_median <= 0.0:
        return float(mean)
    return alpha_median * float(med) + (1.0 - alpha_median) * float(mean)


def _shrunk_mean(
    bucket: Mapping[str, Any],
    parent_mean: float,
    k: float = SHRINKAGE_K,
    *,
    alpha_median: float = 0.0,
    use_winsorized: bool = False,
) -> float:
    n = int(bucket.get("count") or 0)
    center = _bucket_center(bucket, alpha_median=alpha_median, use_winsorized=use_winsorized)
    if n <= 0 or center is None or not isfinite(center):
        return parent_mean
    return (n * center + k * parent_mean) / (n + k)


def predict_hierarchical_delay(
    baselines: Mapping[str, Any],
    train_no: str,
    station_code: str,
    tod: str,
    *,
    alpha_median: float = DEFAULT_ALPHA_MEDIAN,
    use_winsorized: bool = DEFAULT_USE_WINSORIZED_MEAN,
    shrinkage: Optional[Mapping[str, float]] = None,
) -> Tuple[float, str, int]:
    """Predict arrival delay (min) using 5-level robust hierarchical shrunk priors from `train` split."""
    ks = shrinkage or DEFAULT_SHRINKAGE_BY_LEVEL
    overall = baselines.get("overall") or {}
    g_center = _bucket_center(overall, alpha_median=alpha_median, use_winsorized=use_winsorized)
    g_pred = float(g_center if g_center is not None else (overall.get("meanMin") or 0.0))
    g_cnt = int(overall.get("count") or 0)

    tod_b = (baselines.get("byTimeOfDay") or {}).get(tod)
    tod_pred = (
        _shrunk_mean(tod_b, g_pred, float(ks.get("time_of_day", 5.0)), alpha_median=alpha_median, use_winsorized=use_winsorized)
        if tod_b
        else g_pred
    )

    stn_b = (baselines.get("byStation") or {}).get(station_code)
    stn_pred = (
        _shrunk_mean(stn_b, tod_pred, float(ks.get("station", 5.0)), alpha_median=alpha_median, use_winsorized=use_winsorized)
        if stn_b
        else tod_pred
    )

    pref_key = train_prefix_bucket(train_no)
    pref_b = (baselines.get("byTrainPrefix") or {}).get(pref_key)
    pref_pred = (
        _shrunk_mean(pref_b, stn_pred, float(ks.get("train_prefix", 5.0)), alpha_median=alpha_median, use_winsorized=use_winsorized)
        if pref_b
        else stn_pred
    )

    tr_b = (baselines.get("byTrain") or {}).get(train_no)
    tr_pred = (
        _shrunk_mean(tr_b, pref_pred, float(ks.get("train", 3.0)), alpha_median=alpha_median, use_winsorized=use_winsorized)
        if tr_b
        else pref_pred
    )

    rs_b = (baselines.get("byRouteStop") or {}).get(f"{train_no}@{station_code}")
    if rs_b and int(rs_b.get("count") or 0) >= 2:
        rs_pred = _shrunk_mean(
            rs_b, tr_pred, float(ks.get("route_stop", 1.5)), alpha_median=alpha_median, use_winsorized=use_winsorized
        )
        return rs_pred, "route_stop", int(rs_b["count"])
    if tr_b and int(tr_b.get("count") or 0) >= 2:
        return tr_pred, "train", int(tr_b["count"])
    if stn_b and int(stn_b.get("count") or 0) >= 5:
        return stn_pred, "station", int(stn_b["count"])
    if tod_b and int(tod_b.get("count") or 0) >= 1:
        return tod_pred, "time_of_day", int(tod_b["count"])
    return g_pred, "overall", g_cnt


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
    *,
    alpha_median: float = DEFAULT_ALPHA_MEDIAN,
    use_winsorized: bool = DEFAULT_USE_WINSORIZED_MEAN,
    shrinkage: Optional[Mapping[str, float]] = None,
) -> Dict[str, Any]:
    """Compare zero-delay, global baselines, legacy raw-mean EB, and upgraded robust EB."""
    clean = _clean_eval_rows(split_rows)
    if not clean:
        return {"count": 0}
    return evaluate_priors_on_tuples(
        baselines,
        clean,
        alpha_median=alpha_median,
        use_winsorized=use_winsorized,
        shrinkage=shrinkage,
    )


def evaluate_priors_on_tuples(
    baselines: Mapping[str, Any],
    clean: Sequence[Tuple[str, str, str, float]],
    *,
    alpha_median: float = DEFAULT_ALPHA_MEDIAN,
    use_winsorized: bool = DEFAULT_USE_WINSORIZED_MEAN,
    shrinkage: Optional[Mapping[str, float]] = None,
) -> Dict[str, Any]:
    if not clean:
        return {"count": 0}
    overall = baselines.get("overall") or {}
    g_med = float(overall.get("medianMin") or 0.0)
    g_mean = float(overall.get("meanMin") or 0.0)

    actuals: List[float] = []
    p_zero: List[float] = []
    p_gmed: List[float] = []
    p_gmean: List[float] = []
    p_legacy: List[float] = []
    p_hier: List[float] = []
    level_counts: Dict[str, int] = {}
    legacy_ks = {"time_of_day": 5.0, "station": 5.0, "train_prefix": 0.0, "train": 5.0, "route_stop": 5.0}

    for tno, stn, tod, actual in clean:
        pred, lvl, _ = predict_hierarchical_delay(
            baselines,
            tno,
            stn,
            tod,
            alpha_median=alpha_median,
            use_winsorized=use_winsorized,
            shrinkage=shrinkage,
        )
        leg_pred, _, _ = predict_hierarchical_delay(
            baselines,
            tno,
            stn,
            tod,
            alpha_median=0.0,
            use_winsorized=False,
            shrinkage=legacy_ks,
        )
        actuals.append(actual)
        p_zero.append(0.0)
        p_gmed.append(g_med)
        p_gmean.append(g_mean)
        p_legacy.append(leg_pred)
        p_hier.append(pred)
        level_counts[lvl] = level_counts.get(lvl, 0) + 1

    s_zero = _score_errors(actuals, p_zero)
    s_gmed = _score_errors(actuals, p_gmed)
    s_gmean = _score_errors(actuals, p_gmean)
    s_legacy = _score_errors(actuals, p_legacy)
    s_hier = _score_errors(actuals, p_hier)

    return {
        "count": len(actuals),
        "zeroDelayBaseline": s_zero,
        "globalMedianBaseline": s_gmed,
        "globalMeanBaseline": s_gmean,
        "legacyRawMeanPrior": s_legacy,
        "hierarchicalEmpiricalPrior": s_hier,
        "maeImprovementVsZeroMin": round((s_zero["maeMin"] or 0.0) - (s_hier["maeMin"] or 0.0), 3),
        "maeImprovementVsGlobalMeanMin": round((s_gmean["maeMin"] or 0.0) - (s_hier["maeMin"] or 0.0), 3),
        "maeImprovementVsLegacyMeanMin": round((s_legacy["maeMin"] or 0.0) - (s_hier["maeMin"] or 0.0), 3),
        "rmseImprovementVsZeroMin": round((s_zero["rmseMin"] or 0.0) - (s_hier["rmseMin"] or 0.0), 3),
        "matchLevelCounts": dict(sorted(level_counts.items())),
    }


def _stats_from_hist(hist: Mapping[int, float], raw_count: int) -> Dict[str, Any]:
    """Summarize an integer-minute weighted histogram into a prior bucket dict."""
    if raw_count <= 0 or not hist:
        return {
            "count": 0,
            "confidence": "INSUFFICIENT",
            "meanMin": None,
            "medianMin": None,
            "p75Min": None,
            "p90Min": None,
            "onTimeRate": None,
            "winsorizedMeanMin": None,
        }
    items = sorted(hist.items())
    tw = sum(w for _, w in items)
    if tw <= 0.0:
        tw = float(raw_count)
    mean_v = sum(v * w for v, w in items) / tw

    def _wq(q: float) -> float:
        tgt = q * tw
        acc = 0.0
        for v, w in items:
            acc += w
            if acc >= tgt:
                return float(v)
        return float(items[-1][0])

    med_v = _wq(0.50)
    p75_v = _wq(0.75)
    p90_v = _wq(0.90)
    wmean_v = sum((v if v <= p90_v else p90_v) * w for v, w in items) / tw
    ot = sum(w for v, w in items if v <= ON_TIME_THRESHOLD_MIN) / tw
    return {
        "count": raw_count,
        "confidence": sample_confidence(raw_count),
        "meanMin": round(mean_v, 2),
        "medianMin": round(med_v, 2),
        "p75Min": round(p75_v, 2),
        "p90Min": round(p90_v, 2),
        "onTimeRate": round(ot, 4),
        "winsorizedMeanMin": round(wmean_v, 2),
    }


def _compact_bucket(b: Mapping[str, Any]) -> List[Any]:
    """Pack bucket as `[count, medianMin, meanMin, p75Min, p90Min, onTimeRate, winsorizedMeanMin]`."""
    return [
        int(b["count"]),
        b["medianMin"],
        b["meanMin"],
        b["p75Min"],
        b["p90Min"],
        b["onTimeRate"],
        b.get("winsorizedMeanMin", b["meanMin"]),
    ]


def build_and_export_priors(
    data_dir: Path,
    out_path: Path,
    *,
    min_train_count: int = 5,
    min_station_count: int = 10,
    min_route_stop_count: int = 5,
    embargo_days: int = 2,
    right_censor_days: int = 3,
    max_route_stops: int = 20000,
    recency_tau_days: float = DEFAULT_RECENCY_TAU_DAYS,
    alpha_median: float = DEFAULT_ALPHA_MEDIAN,
    use_winsorized: bool = DEFAULT_USE_WINSORIZED_MEAN,
    train_frac: float = 0.72,
    val_frac: float = 0.12,
) -> Dict[str, Any]:
    """Fast columnar low-RAM exporter supporting up to 10M+ rows with strict zero-leakage splits."""
    files = sorted(data_dir.rglob("*.parquet"))
    if not files:
        raise FileNotFoundError(f"No Parquet files found under {data_dir}")

    # Pass 1: discover distinct start_dates cleanly for run-level chronological boundaries
    all_dates: set[str] = set()
    total_rows_scanned = 0
    for fp in files:
        tbl = pq.read_table(fp, columns=["start_date"])
        total_rows_scanned += tbl.num_rows
        for sd in tbl.column("start_date").to_pylist():
            if sd is not None:
                all_dates.add(str(sd)[:10])

    sorted_dates = sorted(all_dates)
    if len(sorted_dates) < 5:
        raise RuntimeError(f"Need at least 5 distinct start dates, found {len(sorted_dates)}")

    max_d = date.fromisoformat(sorted_dates[-1])
    censor_start = (max_d - timedelta(days=right_censor_days - 1)).isoformat() if right_censor_days > 0 else "9999-12-31"
    eligible_dates = [d for d in sorted_dates if d < censor_start]
    n_el = len(eligible_dates)
    n_tr = max(1, int(round(n_el * train_frac)))
    train_end = eligible_dates[min(n_tr - 1, n_el - 1)]
    train_end_d = date.fromisoformat(train_end)
    embargo_end = (train_end_d + timedelta(days=embargo_days)).isoformat()
    post_emb = [d for d in eligible_dates if d > embargo_end]
    if len(post_emb) < 2:
        raise RuntimeError("Insufficient post-embargo dates for val/test split")
    n_val = max(1, int(round(len(post_emb) * (val_frac / max(0.05, 1.0 - train_frac)))))
    n_val = min(n_val, len(post_emb) - 1)
    val_dates = set(post_emb[:n_val])
    test_dates = set(post_emb[n_val:])
    val_min, val_max = min(val_dates), max(val_dates)
    test_min, test_max = min(test_dates), max(test_dates)

    # Pass 2: stream columnar rows into train histograms + val/test evaluation tuples (zero overlap!)
    acc_all: Dict[int, float] = defaultdict(float)
    acc_tod: Dict[str, Dict[int, float]] = defaultdict(lambda: defaultdict(float))
    acc_stn: Dict[str, Dict[int, float]] = defaultdict(lambda: defaultdict(float))
    acc_pref: Dict[str, Dict[int, float]] = defaultdict(lambda: defaultdict(float))
    acc_tr: Dict[str, Dict[int, float]] = defaultdict(lambda: defaultdict(float))
    acc_rs: Dict[str, Dict[int, float]] = defaultdict(lambda: defaultdict(float))

    cnt_all = 0
    cnt_tod: Dict[str, int] = defaultdict(int)
    cnt_stn: Dict[str, int] = defaultdict(int)
    cnt_pref: Dict[str, int] = defaultdict(int)
    cnt_tr: Dict[str, int] = defaultdict(int)
    cnt_rs: Dict[str, int] = defaultdict(int)

    split_counts: Dict[str, int] = defaultdict(int)
    excluded_train: Dict[str, int] = defaultdict(int)
    val_clean: List[Tuple[str, str, str, float]] = []
    test_clean: List[Tuple[str, str, str, float]] = []
    min_train_d: Optional[str] = None
    max_train_d: Optional[str] = None
    w_cache: Dict[str, float] = {}

    cols = [
        "train_number",
        "start_date",
        "station_code",
        "status",
        "arrival_reported",
        "arrival_delay_min",
        "scheduled_arrival",
    ]
    for fp in files:
        tbl = pq.read_table(fp, columns=cols)
        for tno, sd, stn, st, ar, ad, sa in zip(
            tbl.column("train_number").to_pylist(),
            tbl.column("start_date").to_pylist(),
            tbl.column("station_code").to_pylist(),
            tbl.column("status").to_pylist(),
            tbl.column("arrival_reported").to_pylist(),
            tbl.column("arrival_delay_min").to_pylist(),
            tbl.column("scheduled_arrival").to_pylist(),
        ):
            sd_s = str(sd)[:10] if sd is not None else ""
            if not sd_s or sd_s >= censor_start:
                split_counts["right_censored"] += 1
                continue
            if sd_s <= train_end:
                sp = "train"
            elif sd_s <= embargo_end:
                split_counts["embargo"] += 1
                continue
            elif sd_s in val_dates:
                sp = "val"
            elif sd_s in test_dates:
                sp = "test"
            else:
                split_counts["embargo"] += 1
                continue
            split_counts[sp] += 1

            st_l = str(st or "").strip().lower()
            if st_l == NOT_STARTED_STATUS:
                if sp == "train":
                    excluded_train["not_started"] += 1
                continue
            if st_l in DISRUPTED_STATUSES:
                if sp == "train":
                    excluded_train["disrupted_status"] += 1
                continue
            if not bool(ar):
                if sp == "train":
                    excluded_train["unreported_arrival"] += 1
                continue
            if ad is None or isinstance(ad, bool):
                if sp == "train":
                    excluded_train["missing_delay"] += 1
                continue
            d_f = float(ad)
            if not isfinite(d_f):
                if sp == "train":
                    excluded_train["non_finite_delay"] += 1
                continue
            if d_f < ARRIVAL_EXTREME_EARLY_MIN:
                if sp == "train":
                    excluded_train["extreme_early_anomaly"] += 1
                continue

            t_s = str(tno or "").strip()
            s_s = str(stn or "").strip().upper()
            tod = time_of_day_bucket(sa)

            if sp == "train":
                w = w_cache.get(sd_s)
                if w is None:
                    age = max(0, (train_end_d - date.fromisoformat(sd_s)).days)
                    w = 1.0 if recency_tau_days >= 500.0 else exp(-age / recency_tau_days)
                    w_cache[sd_s] = w
                d_i = int(round(d_f))
                pref = train_prefix_bucket(t_s)
                cnt_all += 1
                acc_all[d_i] += w
                cnt_tod[tod] += 1
                acc_tod[tod][d_i] += w
                if s_s:
                    cnt_stn[s_s] += 1
                    acc_stn[s_s][d_i] += w
                cnt_pref[pref] += 1
                acc_pref[pref][d_i] += w
                if t_s:
                    cnt_tr[t_s] += 1
                    acc_tr[t_s][d_i] += w
                if t_s and s_s:
                    rs_k = f"{t_s}@{s_s}"
                    cnt_rs[rs_k] += 1
                    acc_rs[rs_k][d_i] += w
                if min_train_d is None or sd_s < min_train_d:
                    min_train_d = sd_s
                if max_train_d is None or sd_s > max_train_d:
                    max_train_d = sd_s
            elif sp == "val":
                val_clean.append((t_s, s_s, tod, d_f))
            else:
                test_clean.append((t_s, s_s, tod, d_f))

    baselines = {
        "overall": _stats_from_hist(acc_all, cnt_all),
        "byTimeOfDay": {k: _stats_from_hist(h, cnt_tod[k]) for k, h in sorted(acc_tod.items())},
        "byStation": {k: _stats_from_hist(h, cnt_stn[k]) for k, h in sorted(acc_stn.items())},
        "byTrainPrefix": {k: _stats_from_hist(h, cnt_pref[k]) for k, h in sorted(acc_pref.items())},
        "byTrain": {k: _stats_from_hist(h, cnt_tr[k]) for k, h in sorted(acc_tr.items())},
        "byRouteStop": {k: _stats_from_hist(h, cnt_rs[k]) for k, h in sorted(acc_rs.items())},
    }

    val_eval = evaluate_priors_on_tuples(
        baselines,
        val_clean,
        alpha_median=alpha_median,
        use_winsorized=use_winsorized,
        shrinkage=DEFAULT_SHRINKAGE_BY_LEVEL,
    )
    test_eval = evaluate_priors_on_tuples(
        baselines,
        test_clean,
        alpha_median=alpha_median,
        use_winsorized=use_winsorized,
        shrinkage=DEFAULT_SHRINKAGE_BY_LEVEL,
    )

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
    rs_items = [
        (k, v)
        for k, v in baselines["byRouteStop"].items()
        if int(v["count"]) >= min_route_stop_count
    ]
    rs_items.sort(key=lambda kv: (-int(kv[1]["count"]), kv[0]))
    by_route_stop = {k: _compact_bucket(v) for k, v in rs_items[:max_route_stops]}
    by_tod = {k: _compact_bucket(v) for k, v in baselines["byTimeOfDay"].items()}
    by_pref = {k: _compact_bucket(v) for k, v in baselines["byTrainPrefix"].items()}

    artifact = {
        "schemaVersion": "2.0",
        "bucketFields": ["count", "medianMin", "meanMin", "p75Min", "p90Min", "onTimeRate", "winsorizedMeanMin"],
        "source": f"{DATASET_ID} ({DATASET_CONFIG})",
        "attribution": DATASET_ATTRIBUTION,
        "dataKind": "HISTORICAL",
        "isPostRunPrior": True,
        "isCalibratedForLivePMiss": False,
        "onTimeThresholdMin": ON_TIME_THRESHOLD_MIN,
        "shrinkageK": SHRINKAGE_K,
        "estimatorConfig": {
            "estimator": "recency_weighted_winsorized_median_eb",
            "alphaMedian": alpha_median,
            "useWinsorizedMean": use_winsorized,
            "recencyTauDays": recency_tau_days,
            "shrinkageByLevel": dict(DEFAULT_SHRINKAGE_BY_LEVEL),
        },
        "filesScanned": len(files),
        "totalRowsScanned": total_rows_scanned,
        "splitCounts": dict(sorted(split_counts.items())),
        "trainDateRange": {"min": min_train_d, "max": max_train_d},
        "valDateRange": {"min": val_min, "max": val_max},
        "testDateRange": {"min": test_min, "max": test_max},
        "trainRowsUsed": cnt_all,
        "trainExcludedCounts": dict(sorted(excluded_train.items())),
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
        "byTrainPrefix": by_pref,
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
            "byTrainPrefix": len(by_pref),
            "byRouteStop": len(by_route_stop),
            "byTimeOfDay": len(by_tod),
        },
        "validation": artifact["validation"],
        "trainDateRange": artifact["trainDateRange"],
        "valDateRange": artifact["valDateRange"],
        "testDateRange": artifact["testDateRange"],
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Export leakage-safe historical delay priors JSON.")
    ap.add_argument("--data-dir", type=Path, default=Path("data/historical/2026-10-10_full"))
    ap.add_argument("--out", type=Path, default=Path("src/data/historical_priors.json"))
    ap.add_argument("--max-route-stops", type=int, default=20000)
    ap.add_argument("--recency-tau", type=float, default=DEFAULT_RECENCY_TAU_DAYS)
    args = ap.parse_args(argv)
    summary = build_and_export_priors(
        args.data_dir,
        args.out,
        max_route_stops=args.max_route_stops,
        recency_tau_days=args.recency_tau,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
