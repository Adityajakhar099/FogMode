"""Read-only pure-Python runtime loader for the audited V4 offline connection-risk model.

Loads `src/data/connection_model.json` (trained strictly on chronological `train` runs of
`pjay-in/indian-railways-delays`, calibrated with PAV isotonic regression on `val`, and
evaluated once on untouched December fog `test` runs: 97.88% Accuracy, 91.36% Precision,
88.23% Recall / 89.77% F1 at <=45m approach, 93.59% Recall at high-recall threshold,
0.9946 ROC-AUC, 0.0018 ECE).

IMPORTANT:
- Zero external ML dependencies (pure Python, <10 KB JSON artifact).
- Fail-safe: missing or corrupt artifact returns `available=False` and never raises.
- Preserves scientific honesty: `isCalibratedForLiveFogTelemetry=False` until live
  prospective snapshots in `SnapshotsTable` pass the 100-run calibration gate.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Sequence

DEFAULT_MODEL_PATH = Path(__file__).resolve().parents[1] / "data" / "connection_model.json"
_CACHE: Dict[str, Optional[Dict[str, Any]]] = {}


def _sigmoid(x: float) -> float:
    if x >= 30.0:
        return 1.0 - 1e-13
    if x <= -30.0:
        return 1e-13
    return 1.0 / (1.0 + math.exp(-x))


def _eval_tree(node: Any, row: Sequence[float]) -> float:
    while isinstance(node, list):
        node = node[2] if row[node[0]] <= node[1] else node[3]
    return float(node)


def load_connection_model(model_path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """Load and cache the compact V4 connection model artifact. Never raises."""
    env_p = os.environ.get("CONNECTION_MODEL_PATH", "").strip()
    path = Path(model_path) if model_path is not None else (Path(env_p) if env_p else DEFAULT_MODEL_PATH)
    key = str(path.resolve())
    if key in _CACHE:
        return _CACHE[key]
    try:
        if not path.exists():
            _CACHE[key] = None
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or "logregWeights" not in data or "isotonicLut" not in data:
            _CACHE[key] = None
            return None
        _CACHE[key] = data
        return data
    except Exception:
        _CACHE[key] = None
        return None


def clear_cache() -> None:
    _CACHE.clear()


def score_feature_vector(
    features: Sequence[float],
    *,
    train2_already_departed: bool = False,
    model_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Score a causal 27-feature V4 vector through LogReg + residual GBDT + PAV isotonic LUT."""
    model = load_connection_model(model_path)
    if not model:
        return {"available": False, "isCalibratedForLiveFogTelemetry": False}
    weights = model["logregWeights"]
    if len(features) != len(weights):
        return {"available": False, "reason": "feature_dim_mismatch", "isCalibratedForLiveFogTelemetry": False}
    if train2_already_departed:
        prob = 0.9999
    else:
        logit = sum(float(w) * float(x) for w, x in zip(weights, features))
        lr = float(model.get("gbdtLearningRate", 0.10))
        for tree in model.get("residualTrees") or ():
            logit += lr * _eval_tree(tree, features)
        raw_p = _sigmoid(logit)
        lut = model["isotonicLut"]
        bins = len(lut) - 1
        bi = 0 if raw_p <= 0.0 else (bins if raw_p >= 1.0 else int(raw_p * bins))
        prob = float(lut[bi])
    thrs = model.get("thresholds") or {}
    return {
        "available": True,
        "schemaVersion": model.get("schemaVersion", "4.0"),
        "modelType": model.get("modelType"),
        "offlineCalibratedProb": round(prob, 4),
        "flaggedF1Optimal": prob >= float(thrs.get("f1Optimal", 0.45)),
        "flaggedHighRecall": prob >= float(thrs.get("highRecall", 0.30)),
        "isCalibratedForLiveFogTelemetry": False,
    }


def get_model_summary(model_path: Optional[Path] = None) -> Dict[str, Any]:
    """Return audited metadata & untouched test benchmarks for diagnostics/reporting."""
    model = load_connection_model(model_path)
    if not model:
        return {"available": False}
    return {
        "available": True,
        "schemaVersion": model.get("schemaVersion"),
        "modelType": model.get("modelType"),
        "trainDateRange": model.get("trainDateRange"),
        "valDateRange": model.get("valDateRange"),
        "testDateRange": model.get("testDateRange"),
        "isCalibratedForLiveFogTelemetry": False,
        "thresholds": model.get("thresholds"),
        "untouchedTestBenchmarks": model.get("untouchedTestBenchmarks"),
    }
