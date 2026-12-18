"""Offline Parquet ingestion, small-sample downloader, and data-quality reporting."""
from __future__ import annotations

import hashlib
import json
import re
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import pyarrow as pa
import pyarrow.parquet as pq

from tools.historical_validation import (
    ARRIVAL_EXTREME_EARLY_MIN,
    DATASET_ATTRIBUTION,
    DATASET_CONFIG,
    DATASET_ID,
    DATASET_LICENCE,
    DATASET_URL,
    DEPARTURE_EXTREME_EARLY_MIN,
    ESTIMATED_MEMORY_BYTES,
    ESTIMATED_PARQUET_BYTES,
    ESTIMATED_TOTAL_FILES,
    ESTIMATED_TOTAL_ROWS,
    HF_RESOLVE_BASE,
    IST,
    IST_OFFSET_SECONDS,
    KNOWN_MISSING_DATES,
    KNOWN_STATUSES,
    REQUIRED_COLUMNS,
    TIMESTAMP_COLUMNS,
)
from tools.historical_validation.schema import inspect_parquet_metadata, validate_arrow_schema

_DATE_FILE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.parquet$")
_TRAIN_NO_RE = re.compile(r"^[A-Za-z0-9]{1,12}$")
# Valid Indian Railways station codes: either a single uppercase letter (e.g. R, G, D, J, S, Y)
# or 2-10 uppercase alphanumeric characters. Rejects empty, lowercase, whitespace, punctuation,
# stray single digits, and overly long identifiers.
_STATION_RE = re.compile(r"^(?:[A-Z]|[A-Z0-9]{2,10})$")

DEFAULT_SAMPLE_MAX_FILES = 5

_STATUS_MAP = {
    "completed": "completed",
    "cancelled": "cancelled",
    "canceled": "cancelled",
    "partially cancelled": "partially_cancelled",
    "partially_cancelled": "partially_cancelled",
    "partial_cancelled": "partially_cancelled",
    "diverted": "diverted",
    "incomplete": "incomplete",
    "not_started": "not_started",
    "not started": "not_started",
}


def storage_estimate() -> Dict[str, Any]:
    """Return documented storage requirements for `2026-10-10_` before downloading."""
    per_file = ESTIMATED_PARQUET_BYTES / max(1, ESTIMATED_TOTAL_FILES)
    return {
        "datasetId": DATASET_ID,
        "config": DATASET_CONFIG,
        "sourceUrl": DATASET_URL,
        "licence": DATASET_LICENCE,
        "estimatedTotalFiles": ESTIMATED_TOTAL_FILES,
        "estimatedTotalRows": ESTIMATED_TOTAL_ROWS,
        "estimatedParquetBytes": ESTIMATED_PARQUET_BYTES,
        "estimatedParquetMB": round(ESTIMATED_PARQUET_BYTES / 1_000_000, 2),
        "estimatedMemoryBytes": ESTIMATED_MEMORY_BYTES,
        "estimatedMemoryMB": round(ESTIMATED_MEMORY_BYTES / 1_000_000, 2),
        "estimatedAvgFileMB": round(per_file / 1_000_000, 2),
        "knownMissingDates": list(KNOWN_MISSING_DATES),
    }


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def download_sample_files(
    dates: Sequence[str],
    out_dir: Path,
    *,
    max_files: int = DEFAULT_SAMPLE_MAX_FILES,
    allow_full: bool = False,
    timeout_s: float = 30.0,
) -> Dict[str, Any]:
    """Download pinned daily Parquet files from `2026-10-10_` and write a provenance manifest.

    Refuses to download more than `max_files` unless `allow_full=True`.
    """
    unique_dates = sorted({str(d).strip() for d in dates if str(d).strip()})
    if not unique_dates:
        raise ValueError("At least one YYYY-MM-DD date is required.")
    for d in unique_dates:
        date.fromisoformat(d)  # raises ValueError on invalid format
    if not allow_full and len(unique_dates) > max_files:
        raise ValueError(
            f"Requested {len(unique_dates)} files which exceeds small-sample cap ({max_files}). "
            "Pass allow_full=True only after reviewing storage_estimate()."
        )

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    downloaded: List[Dict[str, Any]] = []
    skipped_missing: List[str] = []

    for d_str in unique_dates:
        yyyy, mm, _ = d_str.split("-")
        rel = f"data/{yyyy}/{mm}/{d_str}.parquet"
        url = f"{HF_RESOLVE_BASE}/{rel}"
        dest = out_dir / yyyy / mm / f"{d_str}.parquet"
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            req = urllib.request.Request(url, headers={"User-Agent": "FogMode-Validation/1.0"})
            try:
                with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                    dest.write_bytes(resp.read())
            except Exception as exc:
                skipped_missing.append(d_str)
                if dest.exists():
                    dest.unlink()
                downloaded.append({"date": d_str, "status": "download_failed", "error": type(exc).__name__})
                continue
        downloaded.append({
            "date": d_str,
            "status": "ok",
            "relativePath": str(dest.relative_to(out_dir)).replace("\\", "/"),
            "bytes": int(dest.stat().st_size),
            "sha256": _sha256_file(dest),
        })

    manifest = {
        "datasetId": DATASET_ID,
        "config": DATASET_CONFIG,
        "sourceUrl": DATASET_URL,
        "licence": DATASET_LICENCE,
        "attribution": DATASET_ATTRIBUTION,
        "retrievedAtUtc": datetime.now(timezone.utc).isoformat(),
        "files": downloaded,
        "missingOrFailedDates": skipped_missing,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def discover_parquet_files(data_dir: Path) -> List[Path]:
    """Return sorted `*.parquet` files under `data_dir`."""
    root = Path(data_dir)
    if not root.exists():
        return []
    return sorted(p for p in root.rglob("*.parquet") if p.is_file())


def compute_date_coverage(paths: Sequence[Path]) -> Dict[str, Any]:
    """Inspect YYYY-MM-DD Parquet filenames for date range and missing calendar days."""
    parsed_dates: List[date] = []
    unmatched: List[str] = []
    for p in paths:
        m = _DATE_FILE_RE.match(p.name)
        if m:
            try:
                parsed_dates.append(date.fromisoformat(m.group(1)))
                continue
            except ValueError:
                pass
        unmatched.append(p.name)
    if not parsed_dates:
        return {
            "fileCount": len(paths),
            "datedFileCount": 0,
            "minFileDate": None,
            "maxFileDate": None,
            "missingFileDates": [],
            "undatedFiles": unmatched,
        }
    date_set = set(parsed_dates)
    lo, hi = min(date_set), max(date_set)
    missing: List[str] = []
    cur = lo
    while cur <= hi:
        if cur not in date_set:
            missing.append(cur.isoformat())
        cur += timedelta(days=1)
    return {
        "fileCount": len(paths),
        "datedFileCount": len(date_set),
        "minFileDate": lo.isoformat(),
        "maxFileDate": hi.isoformat(),
        "missingFileDates": missing,
        "undatedFiles": unmatched,
    }


def _normalize_status(raw: Any) -> str:
    if raw is None:
        return "missing"
    s = str(raw).strip().lower()
    if not s:
        return "missing"
    return _STATUS_MAP.get(s, f"unknown:{s}")


def _ensure_ist_dt(val: Any) -> Optional[datetime]:
    """Verify a non-null timestamp is timezone-aware IST (+05:30). Returns None if val is None."""
    if val is None:
        return None
    if not isinstance(val, datetime):
        raise ValueError(f"Expected datetime, got {type(val).__name__}")
    if val.tzinfo is None:
        raise ValueError("Naive datetime encountered; explicit IST (+05:30) required")
    off = val.utcoffset()
    if off is None or int(off.total_seconds()) != IST_OFFSET_SECONDS:
        raise ValueError(f"Non-IST UTC offset encountered: {off}")
    return val.astimezone(IST)


def _ensure_date(val: Any) -> Optional[date]:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    return date.fromisoformat(str(val).strip())


def inspect_and_load(
    paths: Sequence[Path],
    *,
    station_catalog: Optional[Set[str]] = None,
    train_filter: Optional[Set[str]] = None,
    max_rows: Optional[int] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    """Validate Parquet files and load normalized IST stop rows with full quality counters.

    Returns `(clean_rows, excluded_records, quality_report)`.
    - Zero-padded `train_number` strings are preserved verbatim (never cast to `int`).
    - All non-null timestamps are kept as timezone-aware `datetime` objects in IST (+05:30).
    - Non-completed runs are KEPT in `clean_rows` with their distinct normalized `status`
      so downstream outcome analysis can classify them explicitly (never collapsed to `completed`).
    """
    clean_rows: List[Dict[str, Any]] = []
    excluded: List[Dict[str, Any]] = []
    exclusion_counts: Dict[str, int] = {}
    missing_counts: Dict[str, int] = {c: 0 for c in REQUIRED_COLUMNS}
    status_counts: Dict[str, int] = {}
    file_metadata: List[Dict[str, Any]] = []
    file_errors: List[Dict[str, Any]] = []

    obs_counts = {
        "arrival_reported": 0,
        "arrival_estimated": 0,
        "arrival_null_actual": 0,
        "arrival_reported_but_null_actual": 0,
        "departure_reported": 0,
        "departure_estimated": 0,
        "departure_null_actual": 0,
        "departure_reported_but_null_actual": 0,
    }
    anomaly_counts = {
        "arrival_scheduled_after_departure": 0,
        "arrival_scheduled_after_departure_with_actual": 0,
        "arrival_scheduled_after_departure_null_actual": 0,
        "arrival_extreme_early": 0,
        "arrival_any_anomaly": 0,
        "departure_extreme_early": 0,
        "departure_any_anomaly": 0,
    }
    seen_run_seq: Set[Tuple[str, str, int]] = set()
    seen_run_station: Set[Tuple[str, str, str]] = set()
    repeated_station_in_run = 0
    total_rows_read = 0
    matched_stations: Set[str] = set()
    unmatched_stations: Set[str] = set()
    matched_trains: Set[str] = set()
    start_dates_seen: List[date] = []
    truncated = False

    def _exclude(reason: str, info: Dict[str, Any]) -> None:
        exclusion_counts[reason] = exclusion_counts.get(reason, 0) + 1
        if len(excluded) < 5000:
            excluded.append({"reason": reason, **info})

    for path in paths:
        p = Path(path)
        try:
            f_meta = inspect_parquet_metadata(p)
            file_metadata.append(f_meta)
            schema = pq.read_schema(p)
        except Exception as exc:
            file_errors.append({"file": str(p), "reason": "malformed_parquet", "error": type(exc).__name__})
            _exclude("malformed_parquet", {"file": p.name})
            continue

        ok_schema, schema_errs = validate_arrow_schema(schema)
        if not ok_schema:
            file_errors.append({"file": str(p), "reason": "schema_error", "errors": schema_errs})
            _exclude("schema_error", {"file": p.name, "errors": schema_errs})
            continue

        if f_meta["num_rows"] == 0:
            continue

        try:
            table = pq.read_table(p, columns=list(REQUIRED_COLUMNS))
        except Exception as exc:
            file_errors.append({"file": str(p), "reason": "read_error", "error": type(exc).__name__})
            _exclude("read_error", {"file": p.name})
            continue

        col_lists = {c: table.column(c).to_pylist() for c in REQUIRED_COLUMNS}
        n_rows = table.num_rows
        for i in range(n_rows):
            if max_rows is not None and total_rows_read >= max_rows:
                truncated = True
                break
            total_rows_read += 1
            raw = {c: col_lists[c][i] for c in REQUIRED_COLUMNS}
            for c in REQUIRED_COLUMNS:
                if raw[c] is None:
                    missing_counts[c] += 1

            raw_tno = raw["train_number"]
            if not isinstance(raw_tno, str) or not raw_tno.strip() or not _TRAIN_NO_RE.fullmatch(raw_tno.strip()):
                _exclude("invalid_train_number", {"file": p.name, "row": i, "train_number": repr(raw_tno)})
                continue
            train_no = raw_tno.strip()  # preserve leading zeros!

            if train_filter is not None and train_no not in train_filter:
                continue

            raw_stn = raw["station_code"]
            if not isinstance(raw_stn, str) or raw_stn != raw_stn.strip() or not _STATION_RE.fullmatch(raw_stn):
                _exclude("invalid_station_code", {"file": p.name, "row": i, "station_code": repr(raw_stn)})
                continue
            stn = raw_stn

            try:
                s_date = _ensure_date(raw["start_date"])
            except ValueError:
                _exclude("invalid_start_date", {"file": p.name, "row": i})
                continue
            if s_date is None:
                _exclude("missing_start_date", {"file": p.name, "row": i})
                continue

            seq_val = raw["seq"]
            if seq_val is None or isinstance(seq_val, bool):
                _exclude("missing_seq", {"file": p.name, "row": i})
                continue
            seq = int(seq_val)
            if seq <= 0:
                _exclude("invalid_seq", {"file": p.name, "row": i, "seq": seq})
                continue

            dup_key = (train_no, s_date.isoformat(), seq)
            if dup_key in seen_run_seq:
                _exclude("duplicate_row", {"file": p.name, "train_number": train_no, "start_date": s_date.isoformat(), "seq": seq})
                continue
            seen_run_seq.add(dup_key)

            rs_key = (train_no, s_date.isoformat(), stn)
            is_repeated_stn = rs_key in seen_run_station
            if is_repeated_stn:
                repeated_station_in_run += 1
            seen_run_station.add(rs_key)

            try:
                sched_arr = _ensure_ist_dt(raw["scheduled_arrival"])
                sched_dep = _ensure_ist_dt(raw["scheduled_departure"])
                act_arr = _ensure_ist_dt(raw["actual_arrival"])
                act_dep = _ensure_ist_dt(raw["actual_departure"])
            except ValueError as exc:
                _exclude("invalid_timestamp_or_tz", {"file": p.name, "row": i, "error": str(exc)})
                continue

            if act_arr is not None and act_dep is not None and act_dep < act_arr:
                _exclude("non_monotonic_stop_times", {"file": p.name, "train_number": train_no, "station_code": stn, "seq": seq})
                continue

            arr_delay = raw["arrival_delay_min"]
            dep_delay = raw["departure_delay_min"]
            if sched_arr is not None and act_arr is not None and arr_delay is not None:
                expected = round((act_arr - sched_arr).total_seconds() / 60.0)
                if abs(int(arr_delay) - expected) > 1:
                    _exclude("arrival_delay_mismatch", {"file": p.name, "train_number": train_no, "seq": seq, "recorded": arr_delay, "computed": expected})
                    continue
            if sched_dep is not None and act_dep is not None and dep_delay is not None:
                expected = round((act_dep - sched_dep).total_seconds() / 60.0)
                if abs(int(dep_delay) - expected) > 1:
                    _exclude("departure_delay_mismatch", {"file": p.name, "train_number": train_no, "seq": seq, "recorded": dep_delay, "computed": expected})
                    continue

            # Separate arrival and departure anomaly flags. Raw timestamps and delays are
            # preserved verbatim (NEVER automatically shifted by +/-1440 minutes).
            arrival_anomalies: List[str] = []
            departure_anomalies: List[str] = []
            if sched_arr is not None and sched_dep is not None and sched_dep < sched_arr:
                arrival_anomalies.append("scheduled_arrival_after_departure")
                anomaly_counts["arrival_scheduled_after_departure"] += 1
                if act_arr is not None:
                    anomaly_counts["arrival_scheduled_after_departure_with_actual"] += 1
                else:
                    anomaly_counts["arrival_scheduled_after_departure_null_actual"] += 1
            eff_arr_delay: Optional[int] = (
                int(arr_delay)
                if arr_delay is not None
                else (round((act_arr - sched_arr).total_seconds() / 60.0) if (sched_arr is not None and act_arr is not None) else None)
            )
            if eff_arr_delay is not None and eff_arr_delay <= ARRIVAL_EXTREME_EARLY_MIN:
                arrival_anomalies.append("extreme_early_arrival")
                anomaly_counts["arrival_extreme_early"] += 1
            if arrival_anomalies:
                anomaly_counts["arrival_any_anomaly"] += 1

            eff_dep_delay: Optional[int] = (
                int(dep_delay)
                if dep_delay is not None
                else (round((act_dep - sched_dep).total_seconds() / 60.0) if (sched_dep is not None and act_dep is not None) else None)
            )
            if eff_dep_delay is not None and eff_dep_delay <= DEPARTURE_EXTREME_EARLY_MIN:
                departure_anomalies.append("extreme_early_departure")
                anomaly_counts["departure_extreme_early"] += 1
                anomaly_counts["departure_any_anomaly"] += 1

            status = _normalize_status(raw["status"])
            status_counts[status] = status_counts.get(status, 0) + 1

            arr_rep = raw["arrival_reported"]
            dep_rep = raw["departure_reported"]
            if act_arr is None:
                obs_counts["arrival_null_actual"] += 1
                if arr_rep is True:
                    obs_counts["arrival_reported_but_null_actual"] += 1
            elif arr_rep is True:
                obs_counts["arrival_reported"] += 1
            else:
                obs_counts["arrival_estimated"] += 1

            if act_dep is None:
                obs_counts["departure_null_actual"] += 1
                if dep_rep is True:
                    obs_counts["departure_reported_but_null_actual"] += 1
            elif dep_rep is True:
                obs_counts["departure_reported"] += 1
            else:
                obs_counts["departure_estimated"] += 1

            if station_catalog is not None:
                if stn in station_catalog:
                    matched_stations.add(stn)
                else:
                    unmatched_stations.add(stn)
            matched_trains.add(train_no)
            start_dates_seen.append(s_date)

            clean_rows.append({
                "train_number": train_no,
                "train_name": str(raw["train_name"] or "").strip(),
                "category": str(raw["category"] or "").strip(),
                "start_date": s_date,
                "status": status,
                "is_known_status": status in KNOWN_STATUSES,
                "seq": seq,
                "station_code": stn,
                "scheduled_arrival": sched_arr,
                "scheduled_departure": sched_dep,
                "actual_arrival": act_arr,
                "actual_departure": act_dep,
                "arrival_reported": bool(arr_rep) if arr_rep is not None else False,
                "departure_reported": bool(dep_rep) if dep_rep is not None else False,
                "arrival_delay_min": int(arr_delay) if arr_delay is not None else None,
                "departure_delay_min": int(dep_delay) if dep_delay is not None else None,
                "run_quality": float(raw["run_quality"]) if raw["run_quality"] is not None else None,
                "is_repeated_station_in_run": is_repeated_stn,
                "arrival_anomalies": arrival_anomalies,
                "departure_anomalies": departure_anomalies,
                "has_arrival_anomaly": bool(arrival_anomalies),
                "has_departure_anomaly": bool(departure_anomalies),
                "source_file": p.name,
            })
        if truncated:
            break

    quality_report: Dict[str, Any] = {
        "provenance": {
            "datasetId": DATASET_ID,
            "config": DATASET_CONFIG,
            "sourceUrl": DATASET_URL,
            "licence": DATASET_LICENCE,
            "attribution": DATASET_ATTRIBUTION,
        },
        "dateCoverage": compute_date_coverage(paths),
        "filesInspected": len(paths),
        "fileErrors": file_errors,
        "fileMetadata": file_metadata,
        "totalRowsRead": total_rows_read,
        "truncatedByMaxRows": truncated,
        "cleanRowCount": len(clean_rows),
        "excludedCount": sum(exclusion_counts.values()),
        "exclusionCounts": exclusion_counts,
        "missingValueCounts": missing_counts,
        "statusDistribution": status_counts,
        "observationCounts": obs_counts,
        "anomalyCounts": anomaly_counts,
        "repeatedStationInRunCount": repeated_station_in_run,
        "distinctTrains": len(matched_trains),
        "minStartDate": min(start_dates_seen).isoformat() if start_dates_seen else None,
        "maxStartDate": max(start_dates_seen).isoformat() if start_dates_seen else None,
        "stationMatching": (
            {
                "catalogSize": len(station_catalog),
                "matchedCount": len(matched_stations),
                "matchedStations": sorted(matched_stations),
                "missingCatalogStations": sorted(station_catalog - matched_stations),
                "extraDatasetStationCount": len(unmatched_stations),
            }
            if station_catalog is not None
            else None
        ),
    }
    return clean_rows, excluded, quality_report
