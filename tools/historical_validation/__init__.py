"""Offline historical dataset ingestion and validation pipeline for FogMode (Phase 6D.2).

This package is strictly for offline analysis and development — it is NOT imported by
production Lambda handlers under `src/`.

Primary dataset:
  - Hugging Face ID: pjay-in/indian-railways-delays
  - Configuration:   2026-10-10_ (direct post-run NTES crawl; NEVER mixed with Kaggle config)
  - Licence:         CC BY 4.0 (attribution required)
  - URL:             https://huggingface.co/datasets/pjay-in/indian-railways-delays

IMPORTANT: This dataset is collected *after* train runs finish and lacks real-time
prediction/observation timestamps. It supports descriptive retrospective outcome
analysis — NOT genuine live FogMode predictive validation.
"""
from __future__ import annotations

from datetime import timedelta, timezone

DATASET_ID = "pjay-in/indian-railways-delays"
DATASET_CONFIG = "2026-10-10_"
DATASET_URL = "https://huggingface.co/datasets/pjay-in/indian-railways-delays"
DATASET_LICENCE = "CC BY 4.0"
DATASET_ATTRIBUTION = (
    "Source: pjay-in/indian-railways-delays (config 2026-10-10_, NTES/CRIS post-run crawl), "
    "https://huggingface.co/datasets/pjay-in/indian-railways-delays, licensed under CC BY 4.0."
)
HF_RESOLVE_BASE = "https://huggingface.co/datasets/pjay-in/indian-railways-delays/resolve/main"

# Storage estimates observed via Hugging Face datasets-server API on 2026-12-18 (67 files).
ESTIMATED_TOTAL_FILES = 67
ESTIMATED_TOTAL_ROWS = 10_848_845
ESTIMATED_PARQUET_BYTES = 106_717_009
ESTIMATED_MEMORY_BYTES = 141_392_701
KNOWN_MISSING_DATES = ("2026-10-26", "2026-10-27")

IST = timezone(timedelta(hours=5, minutes=30), name="IST")
IST_OFFSET_SECONDS = 5 * 3600 + 30 * 60

REQUIRED_COLUMNS = (
    "train_number",
    "train_name",
    "category",
    "start_date",
    "status",
    "seq",
    "station_code",
    "scheduled_arrival",
    "scheduled_departure",
    "actual_arrival",
    "actual_departure",
    "arrival_reported",
    "departure_reported",
    "arrival_delay_min",
    "departure_delay_min",
    "run_quality",
)

TIMESTAMP_COLUMNS = (
    "scheduled_arrival",
    "scheduled_departure",
    "actual_arrival",
    "actual_departure",
)

KNOWN_STATUSES = frozenset({
    "completed",
    "cancelled",
    "partially_cancelled",
    "diverted",
    "incomplete",
    "not_started",
})

DISRUPTED_STATUSES = frozenset({
    "cancelled",
    "partially_cancelled",
    "diverted",
    "incomplete",
})

NOT_STARTED_STATUS = "not_started"

# Separate, conservative early-delay anomaly thresholds (minutes).
# Used to FLAG and EXCLUDE suspected upstream date-offset defects without mutating raw values.
ARRIVAL_EXTREME_EARLY_MIN = -360
DEPARTURE_EXTREME_EARLY_MIN = -360

# Columns derived after a run completes; forbidden as prediction-time input features.
POST_RUN_LEAKAGE_COLUMNS = frozenset({
    "actual_arrival",
    "actual_departure",
    "arrival_reported",
    "departure_reported",
    "arrival_delay_min",
    "departure_delay_min",
    "status",
    "run_quality",
    "missed",
    "outcome",
})

PREDICTIVE_VALIDATION_POSSIBLE = False
PREDICTIVE_VALIDATION_BLOCKER = (
    "pjay-in/indian-railways-delays (2026-10-10_) is collected post-run and lacks "
    "real-time observation/publication timestamps, intermediate live ETA snapshots, "
    "visibility/weather observations, and platform numbers. Genuine FogMode predictive "
    "validation remains BLOCKED until live prediction snapshots are archived."
)
