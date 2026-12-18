"""Validation metrics — strictly separating descriptive retrospective stats from predictive metrics."""
from __future__ import annotations

from math import isfinite, sqrt
from typing import Any, Dict, List, Mapping, Optional, Sequence

from tools.historical_validation import PREDICTIVE_VALIDATION_BLOCKER


def _percentile(sorted_vals: Sequence[float], p: float) -> Optional[float]:
    if not sorted_vals:
        return None
    n = len(sorted_vals)
    if n == 1:
        return float(sorted_vals[0])
    pos = (n - 1) * (p / 100.0)
    lo = int(pos)
    hi = min(n - 1, lo + 1)
    frac = pos - lo
    return round(float(sorted_vals[lo]) * (1.0 - frac) + float(sorted_vals[hi]) * frac, 2)


def _clean_numeric(values: Sequence[float]) -> List[float]:
    return sorted(float(v) for v in values if v is not None and not isinstance(v, bool) and isfinite(float(v)))


def _base_distribution(clean: Sequence[float], label: str) -> Dict[str, Any]:
    n = len(clean)
    if n == 0:
        return {"kind": "descriptive_retrospective", "label": label, "count": 0}
    mean = sum(clean) / n
    var = sum((x - mean) ** 2 for x in clean) / n
    return {
        "kind": "descriptive_retrospective",
        "label": label,
        "count": n,
        "mean": round(mean, 2),
        "std": round(sqrt(var), 2),
        "min": clean[0],
        "p10": _percentile(clean, 10),
        "p25": _percentile(clean, 25),
        "p50": _percentile(clean, 50),
        "p75": _percentile(clean, 75),
        "p90": _percentile(clean, 90),
        "p95": _percentile(clean, 95),
        "max": clean[-1],
    }


def summarize_delays(values: Sequence[float], label: str) -> Dict[str, Any]:
    """Compute descriptive distribution summary for delay values (minutes; negative = early)."""
    clean = _clean_numeric(values)
    out = _base_distribution(clean, label)
    n = out["count"]
    if n == 0:
        return out
    out["onTimeOrEarlyRate"] = round(sum(1 for x in clean if x <= 0) / n, 4)
    out["delayedGt15Rate"] = round(sum(1 for x in clean if x > 15) / n, 4)
    out["delayedGt60Rate"] = round(sum(1 for x in clean if x > 60) / n, 4)
    return out


def summarize_margins(values: Sequence[float], label: str = "actual_margin_min") -> Dict[str, Any]:
    """Compute descriptive distribution summary for transfer margins (minutes = actual_gap - mct).

    Uses unambiguous margin-specific rate keys rather than delay-oriented terminology.
    """
    clean = _clean_numeric(values)
    out = _base_distribution(clean, label)
    n = out["count"]
    if n == 0:
        return out
    out["negativeMarginRate"] = round(sum(1 for x in clean if x < 0) / n, 4)
    out["zeroOrNegativeMarginRate"] = round(sum(1 for x in clean if x <= 0) / n, 4)
    out["tightMargin0To15Rate"] = round(sum(1 for x in clean if 0 <= x <= 15) / n, 4)
    out["moderateMargin15To45Rate"] = round(sum(1 for x in clean if 15 < x <= 45) / n, 4)
    out["comfortableMarginGt45Rate"] = round(sum(1 for x in clean if x > 45) / n, 4)
    return out


def summarize_durations(values: Sequence[float], label: str) -> Dict[str, Any]:
    """Compute descriptive distribution summary for non-negative durations (e.g. scheduled transfer gap)."""
    clean = _clean_numeric(values)
    out = _base_distribution(clean, label)
    n = out["count"]
    if n == 0:
        return out
    out["le15MinRate"] = round(sum(1 for x in clean if x <= 15) / n, 4)
    out["le60MinRate"] = round(sum(1 for x in clean if x <= 60) / n, 4)
    out["gt60MinRate"] = round(sum(1 for x in clean if x > 60) / n, 4)
    return out


def summarize_connection_outcomes(outcomes: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Compute descriptive retrospective connection outcome counts, exclusions, and buffer stratification."""
    total = len(outcomes)
    successful = 0
    missed = 0
    disrupted_excluded = 0
    not_started_excluded = 0
    anomaly_excluded = 0
    other_excluded = 0
    exclusions: Dict[str, int] = {}
    buffers: Dict[str, Dict[str, int]] = {
        "below_mct (<0m)": {"successful": 0, "missed": 0},
        "tight (0-15m)": {"successful": 0, "missed": 0},
        "moderate (15-45m)": {"successful": 0, "missed": 0},
        "comfortable (>45m)": {"successful": 0, "missed": 0},
    }
    margins: List[float] = []

    for o in outcomes:
        oc = str(o.get("outcome") or "EXCLUDED")
        if oc == "SUCCESSFUL":
            successful += 1
        elif oc == "MISSED":
            missed += 1
        elif oc == "DISRUPTED_EXCLUDED":
            disrupted_excluded += 1
            reason = str(o.get("exclusion_reason") or "disrupted")
            exclusions[reason] = exclusions.get(reason, 0) + 1
            continue
        elif oc == "NOT_STARTED_EXCLUDED":
            not_started_excluded += 1
            reason = str(o.get("exclusion_reason") or "not_started")
            exclusions[reason] = exclusions.get(reason, 0) + 1
            continue
        elif oc == "ANOMALY_EXCLUDED":
            anomaly_excluded += 1
            reason = str(o.get("exclusion_reason") or "anomaly")
            exclusions[reason] = exclusions.get(reason, 0) + 1
            continue
        else:
            other_excluded += 1
            reason = str(o.get("exclusion_reason") or "excluded")
            exclusions[reason] = exclusions.get(reason, 0) + 1
            continue

        if o.get("actual_margin_min") is not None:
            margins.append(float(o["actual_margin_min"]))
        buf = o.get("planned_buffer_min")
        if buf is not None:
            b = float(buf)
            key = (
                "below_mct (<0m)"
                if b < 0
                else "tight (0-15m)"
                if b <= 15
                else "moderate (15-45m)"
                if b <= 45
                else "comfortable (>45m)"
            )
            buffers[key]["successful" if oc == "SUCCESSFUL" else "missed"] += 1

    primary_total = successful + missed
    total_excluded = disrupted_excluded + not_started_excluded + anomaly_excluded + other_excluded
    return {
        "kind": "descriptive_retrospective",
        "totalPairs": total,
        "primaryEvaluatedCount": primary_total,
        "primaryCoverageRate": round(primary_total / total, 4) if total else 0.0,
        "successfulCount": successful,
        "missedCount": missed,
        "missedRate": round(missed / primary_total, 4) if primary_total else None,
        "disruptedExcludedCount": disrupted_excluded,
        "notStartedExcludedCount": not_started_excluded,
        "anomalyExcludedCount": anomaly_excluded,
        "otherExcludedCount": other_excluded,
        "exclusionRate": round(total_excluded / total, 4) if total else 0.0,
        "exclusionCounts": dict(sorted(exclusions.items())),
        "actualMarginSummary": summarize_margins(margins, "actual_margin_min"),
        "byPlannedBuffer": {
            k: {
                **v,
                "total": v["successful"] + v["missed"],
                "missedRate": round(v["missed"] / (v["successful"] + v["missed"]), 4)
                if (v["successful"] + v["missed"]) > 0
                else None,
            }
            for k, v in buffers.items()
        },
        "scheduleOnlyBaseline": {
            "description": "Pre-run schedule-only baseline: predicts MISSED iff planned gap_min < mct_min (zero post-run delay).",
            "flaggedCount": buffers["below_mct (<0m)"]["successful"] + buffers["below_mct (<0m)"]["missed"],
            "flaggedActuallyMissed": buffers["below_mct (<0m)"]["missed"],
            "unflaggedActuallyMissed": missed - buffers["below_mct (<0m)"]["missed"],
        },
    }


def compute_predictive_metrics(
    labels: Sequence[int],
    predictions: Sequence[int],
    *,
    probabilities: Optional[Sequence[float]] = None,
    prediction_source: Optional[str] = None,
) -> Dict[str, Any]:
    """Compute precision/recall/FPR/FNR (and optional Brier score) ONLY for independent archived predictions.

    Refuses to compute misleading predictive metrics on post-run retrospective data.
    """
    if prediction_source != "independent_archived_predictions":
        return {
            "status": "BLOCKED",
            "reason": PREDICTIVE_VALIDATION_BLOCKER,
        }
    if len(labels) != len(predictions) or len(labels) == 0:
        return {"status": "INVALID", "reason": "labels and predictions must be non-empty and equal length."}

    tp = fp = tn = fn = 0
    for y, yhat in zip(labels, predictions):
        yi, pi = int(bool(y)), int(bool(yhat))
        if yi == 1 and pi == 1:
            tp += 1
        elif yi == 0 and pi == 1:
            fp += 1
        elif yi == 0 and pi == 0:
            tn += 1
        else:
            fn += 1

    out: Dict[str, Any] = {
        "status": "OK",
        "kind": "predictive_performance",
        "count": len(labels),
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "precision": round(tp / (tp + fp), 4) if (tp + fp) > 0 else None,
        "recall": round(tp / (tp + fn), 4) if (tp + fn) > 0 else None,
        "falsePositiveRate": round(fp / (fp + tn), 4) if (fp + tn) > 0 else None,
        "falseNegativeRate": round(fn / (fn + tp), 4) if (fn + tp) > 0 else None,
    }
    if probabilities is not None:
        if len(probabilities) != len(labels):
            out["brierScore"] = None
            out["calibrationNote"] = "probabilities length mismatch"
        else:
            valid = all(
                p is not None and not isinstance(p, bool) and isfinite(float(p)) and 0.0 <= float(p) <= 1.0
                for p in probabilities
            )
            if valid:
                out["brierScore"] = round(
                    sum((float(p) - int(bool(y))) ** 2 for p, y in zip(probabilities, labels)) / len(labels),
                    5,
                )
            else:
                out["brierScore"] = None
                out["calibrationNote"] = "invalid probabilities outside [0, 1]"
    return out
