"""CLI entrypoint for the offline Phase 6D historical validation pipeline.

Usage:
  python -m tools.historical_validation estimate
  python -m tools.historical_validation download --dates 2026-10-10 2026-10-11
  python -m tools.historical_validation run --data-dir data/historical/2026-10-10_ --out-dir reports/historical_validation
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from tools.historical_validation import (
    DATASET_ATTRIBUTION,
    DATASET_CONFIG,
    DATASET_ID,
    DATASET_LICENCE,
    PREDICTIVE_VALIDATION_BLOCKER,
    PREDICTIVE_VALIDATION_POSSIBLE,
)
from tools.historical_validation.ingest import (
    DEFAULT_SAMPLE_MAX_FILES,
    discover_parquet_files,
    download_sample_files,
    inspect_and_load,
    storage_estimate,
)
from tools.historical_validation.metrics import (
    compute_predictive_metrics,
    summarize_connection_outcomes,
    summarize_delays,
)
from tools.historical_validation.outcomes import (
    assign_chronological_splits,
    discover_connection_pairs,
    extract_delay_outcomes,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_STATIONS_JSON = REPO_ROOT / "src" / "data" / "stations.json"
DEFAULT_DATA_DIR = REPO_ROOT / "data" / "historical" / DATASET_CONFIG
DEFAULT_OUT_DIR = REPO_ROOT / "reports" / "historical_validation"


def _load_station_catalog(path: Path) -> Dict[str, float]:
    if not path.exists():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {str(k).upper(): float(v.get("mctMin", 20.0)) for k, v in raw.items() if isinstance(v, dict)}


def run_pipeline(
    data_dir: Path,
    out_dir: Path,
    *,
    stations_json: Path = DEFAULT_STATIONS_JSON,
    max_rows: Optional[int] = None,
    max_pairs: int = 10000,
    embargo_days: int = 2,
    right_censor_days: int = 3,
) -> Dict[str, Any]:
    paths = discover_parquet_files(data_dir)
    station_mct = _load_station_catalog(stations_json)
    clean_rows, excluded_rows, quality = inspect_and_load(
        paths,
        station_catalog=set(station_mct.keys()) if station_mct else None,
        max_rows=max_rows,
    )
    delays = extract_delay_outcomes(clean_rows)
    delay_summaries = {
        "arrivalReportedCompleted": summarize_delays(
            [r["delay_min"] for r in delays["arrival_reported_completed"]], "arrival_reported_completed"
        ),
        "arrivalEstimatedCompleted": summarize_delays(
            [r["delay_min"] for r in delays["arrival_estimated_completed"]], "arrival_estimated_completed"
        ),
        "departureReportedCompleted": summarize_delays(
            [r["delay_min"] for r in delays["departure_reported_completed"]], "departure_reported_completed"
        ),
        "departureEstimatedCompleted": summarize_delays(
            [r["delay_min"] for r in delays["departure_estimated_completed"]], "departure_estimated_completed"
        ),
        "arrivalAnomalousCompletedCount": len(delays["arrival_anomalous_completed"]),
        "departureAnomalousCompletedCount": len(delays["departure_anomalous_completed"]),
        "arrivalMissingOrNullCount": len(delays["arrival_missing_or_null"]),
        "departureMissingOrNullCount": len(delays["departure_missing_or_null"]),
        "notStartedRowCount": len(delays["not_started"]),
        "nonCompletedRowCount": len(delays["non_completed"]),
    }
    pairs = discover_connection_pairs(clean_rows, station_mct, max_pairs=max_pairs)
    conn_summary = summarize_connection_outcomes(pairs)
    splits = assign_chronological_splits(
        pairs,
        date_key="transfer_date",
        embargo_days=embargo_days,
        right_censor_days=right_censor_days,
    )
    predictive = compute_predictive_metrics([], [], prediction_source="post_run_retrospective")

    report: Dict[str, Any] = {
        "generatedAtUtc": datetime.now(timezone.utc).isoformat(),
        "dataset": {
            "id": DATASET_ID,
            "config": DATASET_CONFIG,
            "licence": DATASET_LICENCE,
            "attribution": DATASET_ATTRIBUTION,
        },
        "predictiveValidationPossible": PREDICTIVE_VALIDATION_POSSIBLE,
        "predictiveValidationBlocker": PREDICTIVE_VALIDATION_BLOCKER,
        "quality": {k: v for k, v in quality.items() if k != "fileMetadata"},
        "fileCountWithMetadata": len(quality.get("fileMetadata", [])),
        "descriptiveDelaySummaries": delay_summaries,
        "descriptiveConnectionOutcomes": conn_summary,
        "chronologicalSplits": {"counts": splits["counts"], "boundaries": splits["boundaries"]},
        "predictiveMetrics": predictive,
        "sampleExcludedRecords": excluded_rows[:50],
    }

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    (out_dir / "report.md").write_text(_render_markdown(report), encoding="utf-8")
    return report


def _render_markdown(report: Dict[str, Any]) -> str:
    q = report["quality"]
    c = report["descriptiveConnectionOutcomes"]
    d = report["descriptiveDelaySummaries"]["arrivalReportedCompleted"]
    lines = [
        "# FogMode — Historical Outcome Validation Report",
        "",
        f"- **Generated (UTC):** `{report['generatedAtUtc']}`",
        f"- **Dataset:** `{DATASET_ID}` (`{DATASET_CONFIG}`) — **{DATASET_LICENCE}**",
        f"- **Attribution:** {DATASET_ATTRIBUTION}",
        f"- **Predictive validation possible:** `{report['predictiveValidationPossible']}`",
        "",
        f"> **Note:** {report['predictiveValidationBlocker']}",
        "",
        "## 1. Ingestion & Data Quality",
        f"- Files inspected: **{q['filesInspected']}** (errors: `{len(q['fileErrors'])}`)",
        f"- Rows read: **{q['totalRowsRead']}** | Clean rows: **{q['cleanRowCount']}** | Excluded: **{q['excludedCount']}**",
        f"- Date coverage: `{q['dateCoverage']['minFileDate']}` → `{q['dateCoverage']['maxFileDate']}` (missing files: `{q['dateCoverage']['missingFileDates']}`)",
        f"- Status distribution: `{json.dumps(q['statusDistribution'], sort_keys=True)}`",
        f"- Observation counts: `{json.dumps(q['observationCounts'], sort_keys=True)}`",
        f"- Anomaly flags (raw values preserved): `{json.dumps(q.get('anomalyCounts', {}), sort_keys=True)}`",
        "",
        "## 2. Descriptive Arrival Delays (Reported, Completed Only)",
        f"- Count: **{d.get('count', 0)}** | Mean: `{d.get('mean')}` min | Median (p50): `{d.get('p50')}` min | p90: `{d.get('p90')}` min",
        "",
        "## 3. Descriptive Connection Outcomes (Primary = Both Reported & Completed)",
        f"- Total candidate pairs: **{c['totalPairs']}** | Primary evaluated: **{c['primaryEvaluatedCount']}** (coverage `{c['primaryCoverageRate']}`)",
        f"- Successful: **{c['successfulCount']}** | Missed: **{c['missedCount']}** | Missed rate: `{c['missedRate']}`",
        f"- Disrupted excluded: **{c['disruptedExcludedCount']}** | Not-started excluded: **{c.get('notStartedExcludedCount', 0)}** | Anomaly excluded: **{c.get('anomalyExcludedCount', 0)}** | Other excluded: **{c['otherExcludedCount']}**",
        "",
        "## 4. Predictive Performance Metrics",
        f"- Status: **{report['predictiveMetrics']['status']}** — {report['predictiveMetrics']['reason']}",
        "",
    ]
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="FogMode offline historical validation pipeline")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("estimate", help="Print storage estimate for 2026-10-10_ before downloading")

    p_dl = sub.add_parser("download", help="Download a small sample of daily Parquet files")
    p_dl.add_argument("--dates", nargs="+", required=True, help="YYYY-MM-DD file dates to download")
    p_dl.add_argument("--out-dir", type=Path, default=DEFAULT_DATA_DIR)
    p_dl.add_argument("--max-files", type=int, default=DEFAULT_SAMPLE_MAX_FILES)
    p_dl.add_argument("--allow-full", action="store_true", help="Override small-sample file cap")

    p_run = sub.add_parser("run", help="Run ingestion, outcome analysis, and write JSON/MD reports")
    p_run.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    p_run.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    p_run.add_argument("--stations-json", type=Path, default=DEFAULT_STATIONS_JSON)
    p_run.add_argument("--max-rows", type=int, default=None)
    p_run.add_argument("--max-pairs", type=int, default=10000)

    args = parser.parse_args(argv)
    if args.cmd == "estimate":
        print(json.dumps(storage_estimate(), indent=2))
        return 0
    if args.cmd == "download":
        manifest = download_sample_files(args.dates, args.out_dir, max_files=args.max_files, allow_full=args.allow_full)
        print(json.dumps(manifest, indent=2))
        return 0
    if args.cmd == "run":
        report = run_pipeline(args.data_dir, args.out_dir, stations_json=args.stations_json, max_rows=args.max_rows, max_pairs=args.max_pairs)
        print(json.dumps({"written": str(args.out_dir), "cleanRows": report["quality"]["cleanRowCount"], "pairs": report["descriptiveConnectionOutcomes"]["totalPairs"]}, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
