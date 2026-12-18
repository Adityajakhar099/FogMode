# FogMode — Phase 6D.2: Historical Ingestion & Validation Pipeline

This document describes the offline historical dataset ingestion and validation pipeline under `tools/historical_validation/`.

> **Scope & separation:** This package is **strictly offline / dev-only**. It is never imported by production Lambda handlers under `src/`, its `pyarrow` dependency lives only in `requirements-dev.txt`, and all downloaded Parquet files and generated reports are gitignored (`data/historical/`, `reports/historical_validation/`).

---

## 1. Dataset Provenance, Storage Estimate & Attribution

- **Dataset ID:** `pjay-in/indian-railways-delays`
- **Configuration (ONLY):** `2026-10-10_` *(direct post-run NTES/CRIS crawl; **never** combined with the older Kaggle-derived `2025-02-08_2026-02-07` configuration)*
- **Source URL:** https://huggingface.co/datasets/pjay-in/indian-railways-delays
- **Licence:** **CC BY 4.0**
- **Required attribution:**
  > Source: `pjay-in/indian-railways-delays` (config `2026-10-10_`, NTES/CRIS post-run crawl), https://huggingface.co/datasets/pjay-in/indian-railways-delays, licensed under CC BY 4.0.

### Storage Estimate (observed 2026-12-18 via Hugging Face `datasets-server`)
- **Daily Parquet files:** `67` (`2026-10-10` → `2026-12-17`)
- **Known missing dates:** `2026-10-26`, `2026-10-27`
- **Total rows:** `10,848,845` (16 columns)
- **Total Parquet size on disk:** **`~106.7 MB`** (`106,717,009` bytes; `~1.59 MB/day`)
- **Uncompressed in-memory size:** `~141.4 MB` (`141,392,701` bytes)

*(The downloader enforces a default `--max-files 5` small-sample cap; pass `--allow-full` only after explicit approval.)*

---

## 2. Pipeline Architecture (`tools/historical_validation/`)

| Module | Responsibility |
|---|---|
| `__init__.py` | Dataset provenance constants, IST (`+05:30`), required columns, `POST_RUN_LEAKAGE_COLUMNS`, `PREDICTIVE_VALIDATION_POSSIBLE = False`. |
| `schema.py` | Parquet footer metadata inspection (`inspect_parquet_metadata`) and strict Arrow schema validation (`validate_arrow_schema`: rejects missing columns, non-string `train_number`, naive timestamps, and non-IST timezones). |
| `ingest.py` | `storage_estimate()`, small-sample `download_sample_files()` (writes SHA-256 `manifest.json`), `discover_parquet_files()`, `compute_date_coverage()`, and `inspect_and_load()` (duplicate detection, missing values, reported vs estimated vs null-actual counts, status distribution, monotonicity/delay-consistency checks, station matching against `src/data/stations.json`). |
| `outcomes.py` | `extract_delay_outcomes()`, `evaluate_connection_pair()`, `match_journeys()` (matches on IST **service date**, not `start_date`), `discover_connection_pairs()`, `assign_chronological_splits()` (2-day embargo + 3-day right-censoring), and `assert_no_post_run_leakage()`. |
| `metrics.py` | Descriptive retrospective summaries (`summarize_delays`, `summarize_connection_outcomes`, schedule-only baseline) strictly separated from `compute_predictive_metrics()` (which returns `BLOCKED` unless `prediction_source == "independent_archived_predictions"`). |
| `cli.py` / `__main__.py` | CLI entrypoint with `estimate`, `download`, and `run` subcommands generating `report.json` and `report.md`. |

---

## 3. Schema & Data Quality Checks

1. **Zero-padded train numbers & station codes:** `train_number` and `station_code` must be Arrow string types (`string`, `large_string`, `string_view`, or `dictionary` with string `value_type`); leading zeros (e.g., `"00131"`) are preserved verbatim. Station codes must strictly match `^(?:[A-Z]|[A-Z0-9]{2,10})$` (allowing valid single-letter uppercase Indian Railways codes such as `R`, `G`, `D`, `J`, `S`, `Y`, while rejecting empty strings, whitespace, lowercase, stray single digits, punctuation, and `>10`-char values).
2. **Strict IST timezone preservation:** `scheduled_arrival`, `scheduled_departure`, `actual_arrival`, `actual_departure` must carry explicit IST timezone (`+05:30` / `Asia/Kolkata`). Naive (`tz=None`) and UTC/other timezones are **rejected**, never silently converted.
3. **Deduplication:** Duplicate `(train_number, start_date, seq)` rows are excluded as `duplicate_row`. Repeated `(train_number, start_date, station_code)` rows (loop/reversal routes) are counted separately and tagged with `is_repeated_station_in_run`.
4. **Reported vs. estimated vs. null actuals:** Origin stops have `actual_arrival=null` and `arrival_reported=false`; the pipeline counts these as `arrival_null_actual` (not `arrival_estimated`).
5. **Consistency checks:** Rejects `actual_departure < actual_arrival` (`non_monotonic_stop_times`) and `|recorded_delay - round((actual - scheduled)/60)| > 1` (`*_delay_mismatch`).
6. **Separate arrival/departure anomaly flags (raw values preserved):** Never shifts raw timestamps or delays by `±1,440` minutes. Flags rows with `scheduled_arrival_after_departure` (`scheduled_departure < scheduled_arrival`, a known upstream crawler bug where midnight-crossing halts `23:xx → 00:xx` stamp `scheduled_arrival` with `day + 1`'s date), `extreme_early_arrival` (`<= −360 min`), and separately `extreme_early_departure` (`<= −360 min`). Flagged rows remain in `clean_rows` so valid departures are not discarded by arrival anomalies, and are excluded independently during outcome extraction and connection evaluation.
7. **File-level failures:** Empty Parquet files produce 0 rows cleanly; corrupted/malformed Parquet files are logged under `fileErrors` and counted under `malformed_parquet` without crashing the pipeline.

---

## 4. Explicit Outcome Definitions

- **A. Train delay:** Partitioned into `*_reported_completed` (primary), `*_estimated_completed` (separate), `*_anomalous_completed` (flagged by arrival/departure anomaly rules, kept separate without mutating raw values), `*_missing_or_null`, `not_started`, and `non_completed`.
- **B. Connecting-train outcomes:**
  - Matched on `(train_number, station_code)` and IST **service date** (`DATE(scheduled_arrival)` for inbound, `DATE(scheduled_departure)` for outbound — **not** `start_date`), supporting cross-midnight transfers.
  - Primary binary outcomes require `status == "completed"`, non-null scheduled & actual timestamps, `0 < gap_min <= 720`, `arrival_reported == True` (inbound), `departure_reported == True` (outbound), and (by default, `screen_anomalies=True`) no inbound arrival anomaly and no outbound departure anomaly.
  - `actual_margin_min = (actual_dep2 - actual_arr1)/60 - mct_min`: `>= 0` → `SUCCESSFUL`, `< 0` → `MISSED`.
  - Margin distributions use `summarize_margins()` (`negativeMarginRate`, `zeroOrNegativeMarginRate`, `tightMargin0To15Rate`, `moderateMargin15To45Rate`, `comfortableMarginGt45Rate`); transfer-gap durations use `summarize_durations()` (`le15MinRate`, `le60MinRate`, `gt60MinRate`).
  - Missing actual times are **excluded** (`missing_inbound_actual` / `missing_outbound_actual`) — never treated as proof of a missed connection. Flagged arrival/departure anomalies are excluded as `ANOMALY_EXCLUDED` (`inbound_arrival_anomaly` / `outbound_departure_anomaly`). Ambiguous multi-matches are excluded (`ambiguous_match`).
- **C. Run status:** `cancelled`, `partially_cancelled`, `diverted`, and `incomplete` (`DISRUPTED_STATUSES`) are marked `DISRUPTED_EXCLUDED`. `not_started` is a distinct known status kept separate from both `completed` and disrupted statuses, marked `NOT_STARTED_EXCLUDED` (`inbound_not_started` / `outbound_not_started`) and never counted as a completed run or missed connection.

---

## 5. Leakage Safeguards

- `assert_no_post_run_leakage(features)` raises `ValueError` if any post-run column (`actual_*`, `*_reported`, `*_delay_min`, `status`, `run_quality`, `missed`, `outcome`) appears in a prediction-time feature dictionary.
- `assign_chronological_splits()` splits strictly by transfer date with **2 embargo days** between train/val and val/test, and excludes the final **3 calendar days** as `excluded_right_censored` to avoid unfinished-run bias.
- `compute_predictive_metrics()` **refuses** to compute precision, recall, FPR, FNR, or Brier score on post-run retrospective data (`status: "BLOCKED"`).

---

## 6. Exact CLI Commands

Install dev-only dependencies (includes `pyarrow>=17.0.0`):
```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

1. **Print storage estimate (no download):**
```powershell
.\.venv\Scripts\python.exe -m tools.historical_validation estimate
```

2. **Download a small sample (e.g., 2–3 days, ~4–5 MB total):**
```powershell
.\.venv\Scripts\python.exe -m tools.historical_validation download --dates 2026-10-10 2026-10-11 2026-10-12
```

3. **Run the pipeline and generate ignored reports (`reports/historical_validation/report.json` & `report.md`):**
```powershell
.\.venv\Scripts\python.exe -m tools.historical_validation run
```

*(Optional flags: `--max-rows 50000`, `--max-pairs 5000`, `--data-dir <path>`, `--out-dir <path>`.)*

---

## 7. What Has and Has Not Been Validated

- **Validated:** Ingestion, schema/IST timezone enforcement (including dictionary-encoded Arrow strings), zero-padded train IDs, 1-letter & multi-char uppercase station-code validation, deduplication, explicit `not_started` separation, independent arrival/departure anomaly flagging (raw values preserved), unambiguous margin/duration summary keys, cross-midnight & service-date matching, MCT boundary rules, leakage guards, chronological splits/embargo/right-censoring, and CLI report generation — verified via 10 synthetic unit tests in `tests/test_historical_validation.py` (**not** historical evidence) and a real 3-day descriptive sample analysis (`docs/phase-6d-three-day-analysis.md`, `469,391` clean rows, deterministic rerun SHA-256 verified).
- **NOT validated yet:**
  - Full 67-file `2026-10-10_` statistics (awaiting approval to download).
  - **Genuine FogMode live predictive accuracy (precision, recall, FPR, FNR, calibration):** **BLOCKED** — the dataset lacks real-time observation timestamps and FogMode has no archived live prediction snapshots (`SnapshotsTable` TTL = 3 days).
  - **Fog-specific prediction accuracy:** **BLOCKED** — no historical visibility/weather dataset is joined yet.
  - **Platform-change (`R8`) alerts:** **BLOCKED** — dataset contains no platform column.
