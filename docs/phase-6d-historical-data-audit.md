# FogMode — Phase 6D.1: Historical Data Source Audit

- **Audit date:** 2026-12-18
- **Branch / base:** `milestone-6/real-world-readiness` @ `eada6dc`
- **Candidate dataset:** [`pjay-in/indian-railways-delays`](https://huggingface.co/datasets/pjay-in/indian-railways-delays)
- **Download scope:** Metadata, README, file tree, dataset sizes, Arrow schema, and a 100-row sample of `2026-10-10_` inspected via Hugging Face Hub / `datasets-server` APIs. **The full dataset was NOT downloaded.**
- **Production code / risk engine:** **Unchanged.** No synthetic data or fabricated records were treated as real-world validation.

> **Verdict: `PARTIALLY READY`**
> `pjay-in/indian-railways-delays` (`2026-10-10_` config, 10.85M rows, CC BY 4.0) **is suitable** for **offline replay-based (hindcast) validation** of general train-delay evolution and connecting-train missed-interchange predictions using stop-level *reported* observations (`arrival_reported=true` / `departure_reported=true`). However, it **cannot** validate:
> 1. **Historical live-prediction snapshots** (FogMode has zero archived snapshots; `SnapshotsTable` expires rows after 3 days, and the dataset contains no real-time prediction/polling timestamps or intermediate ETA forecasts — only post-run actuals).
> 2. **Fog-specific risk predictions** (the dataset has **no** weather or visibility columns, and FogMode has no historical visibility archive yet).
> 3. **Platform-change alerts (`R8`)** (the dataset has **no** platform column).
>
> Full live-snapshot calibration and fog-specific validation require adding (a) an offline Parquet reader (`pyarrow` or `duckdb`) in a dev/validation environment, (b) a historical visibility dataset (e.g., Open-Meteo Historical Weather API / ERA5-Land or IMD/METAR visibility records) aligned to `now_min`, and (c) long-term S3 archival of FogMode's own live `SnapshotsTable` evaluations.

---

## 1. Repository State & Current Risk-Engine Contracts

### Existing data & archival posture
- **Historical railway data in repo:** **0 files.**
- **Synthetic scenarios (`src/scenarios/*.json`):** 7 synthetic JSON scenarios (`both_trains_affected`, `critical_risk`, `feeder_delay`, `fog_patch`, `future_fog`, `normal_journey`, `risk_recovery`). Strictly for deterministic testing and demos — **never** real-world validation.
- **Demo timetable (`src/data/timetable_demo.csv`):** 15-row curated fallback (`CNB`, `LKO`, `PRYJ`).
- **Station catalog (`src/data/stations.json`):** 12 northern-India stations with `lat`, `lon`, `mctMin`.
- **Live prediction snapshots (`SnapshotsTable`):** Configured with a **3-day TTL** (`ttl = now_epoch + 3 * 86400` in `src/evaluator/app.py:1284`, `TimeToLiveSpecification` in `template.yaml:139-140`). **No long-term archive exists**, so FogMode cannot currently match historical live predictions against outcomes.
- **Weather integration (`src/common/weather.py`):** Queries `https://api.open-meteo.com/v1/forecast` (2-day forward forecast in IST) only. **No historical weather/visibility archive endpoint** is wired.
- **Local Python 3.12 virtualenv (`.venv`):** Zero Parquet libraries installed (`pyarrow`, `pandas`, `polars`, `duckdb`, `datasets` are all absent).

### Risk-engine inputs & outputs (`src/common/fogmode_risk.py`)
- **Inputs to `assess_connection()`:**
  - `Trip(gap_min, mct_min, transfer_stn, dest_stn, hold_min=0.0, mct_sd_frac=...)`
  - `now_min` (minutes since journey origin)
  - `leg1_reports`, `leg2_reports`: chronological `Report(t_min, delay_min, run_left_min, status, source, kind, terminated_at, terminated_before_transfer)`
  - `fog` / `fog_leg2` (`clear`, `light`, `moderate`, `dense`) and/or continuous `visibility_m` / `visibility_m_leg2` (piecewise-linear `VISIBILITY_KNOTS`: `200`, `500`, `1000`, `1200` m)
  - Optional caller-supplied `rho` in `[-1, 1]`
- **Outputs (`RiskAssessment`):**
  - `risk_score` in `[0, 1]` (or `None` when disrupted/insufficient) — explicitly labeled `is_calibrated_probability = False` (`uncalibrated_heuristic_score`).
  - `risk_score_range` (low, high)
  - `state` ∈ `{UNKNOWN, SAFE, WATCH, AT_RISK, CRITICAL, DISRUPTED}` with hysteresis (`ENTER`: `WATCH=0.20`, `AT_RISK=0.50`, `CRITICAL=0.80`; `HYST=0.10`).
  - `leg1` / `leg2` estimates (`mu`, `sigma`, `sigma_model`, `sigma_stale`, `sigma_conflict`, `drift_rate`, `data_status`, `operational_status`).
  - `uncertainty_level`, `confidence`, `uncertainty_reasons`, `fresh_for_recovery`, `conditional_on_leg2_schedule`, `disrupted`, `disruption_reason`.

---

## 2. Dataset Suitability Assessment (`pjay-in/indian-railways-delays`)

### Metadata & Licensing (inspected 2026-12-18)
- **Repository:** `pjay-in/indian-railways-delays` (public, not gated, 437 files, last modified `2026-12-17T19:00:03.000Z`, 1,408 downloads).
- **Declared licence:** **CC BY 4.0** (requires appropriate attribution, link to the licence, and indication of any changes if redistributed/adapted).
  - **Upstream caveat on older config (`2025-02-08_2026-02-07`):** Converted from the Kaggle dataset `rxydenxd/indian-railways-delay-dataset`, published under the **MIT licence** (`Copyright (c) rxydenxd`). If that config is ever used, preserve both CC BY 4.0 attribution and MIT copyright notice. Note its upstream data source is **unstated** and the Hugging Face maintainer explicitly states they cannot vouch for it beyond their cleaning checks.

### Subsets / Configs & Date Coverage
| Config | Source | Files (Parquet) | Date Range (by file finish date) | Missing Calendar Days | Rows | Parquet Size | Uncompressed (Mem) |
|---|---|---:|---|---|---:|---:|---:|
| **`2026-10-10_`** *(default)* | Direct post-run crawl from **NTES** (CRIS) | 67 | `2026-10-10` → `2026-12-17` (daily, immutable) | **2** (`2026-10-26`, `2026-10-27`) | **10,848,845** | 106.7 MB | 141.4 MB |
| **`2025-02-08_2026-02-07`** | Kaggle `rxydenxd` (unstated upstream) | 368 | `2025-02-08` → `2026-02-10` *(runs starting ≤ `2026-02-07`)* | 0 | **17,522,150** | 168.8 MB | 239.0 MB |

- **~8-month gap between configs:** `2026-02-10` to `2026-10-10` has zero coverage.
- **Winter fog season overlap:** `2026-10-10_` includes late autumn and early winter (`2026-10-10` to `2026-12-17`, ~67 days) and is growing daily — ideal to cover peak northern-India fog (Dec 2026–Feb 2027) as new files publish. `2025-02-08_2026-02-07` covers winter 2025–2026, **but** suffers from severe structural limitations (see Section 3).
- **Partitioning convention:** Every Parquet file holds runs that **finished** on the date in its filename (e.g., `2026-10-10.parquet` contains `start_date = 2026-10-08`). Consumers **must** read ±3 days of files around a target `start_date` and filter by `start_date` (or stop timestamp) to avoid truncating multi-day trains.

### Arrow Schema (16 columns, shared by both configs)
- `train_number` (`string`), `train_name` (`string`), `category` (`string`, e.g. `RAJ`, `SHT`, `VNDB`, `SUF`, `MEX`, `PAS`, `TRST`)
- `start_date` (`date32`) — date the run left its origin
- `status` (`string`) — how the run ended (`completed`, `cancelled`, partially cancelled, `diverted`, `incomplete` in `2026-10-10_`; always `completed` in `2025-02-08_2026-02-07`)
- `seq` (`int16`) — stop order within the run
- `station_code` (`string`) — Indian Railways station code
- `scheduled_arrival`, `scheduled_departure`, `actual_arrival`, `actual_departure` (`timestamp[ms, tz=+05:30]`) — IST (`+05:30`); origin has `null` arrival, destination has `null` departure
- `arrival_reported`, `departure_reported` (`bool`) — `true` if reported by station, `false` if estimated/interpolated by NTES (`null` in `2025-02-08_2026-02-07`)
- `arrival_delay_min`, `departure_delay_min` (`int32`) — actual minus scheduled, in minutes
- `run_quality` (`float32`) — share of the run's scheduled times that were reported, in `[0, 1]` (`null` in `2025-02-08_2026-02-07`)

**Notable missing columns for FogMode:**
- ❌ **No `platform`** (cannot validate `R8` platform-change alerts).
- ❌ **No `visibility_m` / weather** (cannot validate fog-specific drift/uncertainty alone).
- ❌ **No observation/publication timestamp (`observed_at`)** (only final post-run `actual_arrival` / `actual_departure`; cannot measure live feed latency or exact `stale_min` as experienced by a passenger in real time).
- ❌ **No `terminated_at` / short-termination station column** (must infer partial cancellation/short-termination from `status` + null/missing trailing stops).

---

## 3. Data Quality Findings

### Findings from `2026-10-10_` (100-row `first-rows` sample + README)
- **Representative sample row (`train_number="00131"`, `seq=2`, `station_code="UMR"`):**
  `scheduled_arrival="2026-10-08T20:20:00"`, `actual_arrival="2026-10-08T22:15:00"`, `arrival_reported=true`, `arrival_delay_min=115`, `run_quality=1.0`, `status="completed"`.
- **Substantial estimated (unreported) share:** In the 100-row `first-rows` sample:
  - `arrival_reported`: `65` `True`, `35` `False` (includes origin stops with `null` arrival, where `arrival_reported=false` rather than `null`, plus cancelled/estimated stops).
  - `departure_reported`: `70` `True`, `30` `False`.
  - **Implication:** **Never** assume `arrival_reported=false` means "estimated" without first checking `actual_arrival IS NOT NULL` (origin stops have `actual_arrival=null` and `arrival_reported=false`). And **never** mix `reported=false` (NTES-interpolated) rows into ground-truth outcomes without flagging/stratifying them separately from `reported=true`.
- **Non-completed statuses:** `2026-10-10_` includes `cancelled`, `completed`, and (per README) partially cancelled, diverted, and incomplete runs. Because `datasets-server` `/statistics` returned **HTTP 500** and `/filter` timed out on the 10.85M-row split during inspection, exact full-split counts for each status string, nulls, duplicates, and extreme delays (`> 720 min` or `< -60 min`) could not be fetched remotely and **must** be computed locally once a Parquet slice is downloaded in Phase 6D.2.
- **Timezone serialization trap:** Parquet stores `timestamp[ms, tz=+05:30]`, but `datasets-server` `/first-rows` strips the `+05:30` suffix (emitting naive IST `"2026-10-08T20:20:00"`), whereas `datasets-server` `/search` emits UTC with `Z` (`"2026-10-09T00:50:00Z"`). Any loader reading Parquet directly **must** preserve the `+05:30` timezone and never mix naive/UTC strings without explicit conversion.
- **Missing days:** `2026-10-26` and `2026-10-27` Parquet files are absent from `data/`. Any hindcast spanning those dates must report missing-run coverage explicitly and never impute missing days as zero delay.
- **Duplicate & monotonicity checks (pending local Parquet scan):** In Phase 6D.2, the ingestion validator must verify uniqueness of `(train_number, start_date, seq)`, check for repeated `station_code` (loop/reversal routes), check monotonic `actual_arrival <= actual_departure` within a stop and non-decreasing `actual_*` across consecutive stops, and verify `actual - scheduled == delay_min`.

### Why `2025-02-08_2026-02-07` is **NOT** recommended as primary validation data
1. **No departure actuals at intermediate stops:** Only `actual_arrival` is populated at intermediate stops (`actual_departure` is missing), so **leg-2 connecting departures cannot be verified**.
2. **Survivorship & truncation bias:** **42.3% of runs were dropped** (802,410 of 1,895,758 runs), including **6,127 runs with delay > 12 hours** (the exact severe-fog tail FogMode cares about!) and 279,893 runs with backwards actual times.
3. **No cancellations/diversions:** `status` is always `completed`; cancelled and diverted runs are silently absent.
4. **No reported-vs-estimated flag:** `arrival_reported`, `departure_reported`, and `run_quality` are all `null`.
5. **Unverified upstream provenance & single timetable snapshot.**

*Recommendation:* Use **`2026-10-10_`** exclusively as the primary historical validation source. Keep `2025-02-08_2026-02-07` out of primary metrics (at most, optional exploratory sensitivity check with explicit caveats).

---

## 4. Prediction-to-Outcome Matching & Validation Capability Matrix

### Can `pjay-in/indian-railways-delays` match FogMode's entities?
- **Train number & station code:** Standard 5-digit Indian Railways `train_number` strings (e.g., `"00131"`, `"12424"`) and IR station codes (`"CNB"`, `"PRYJ"`, `"NDLS"`) match FogMode's `leg.train` and `transferStn`/`destStn` directly. *(Note: FogMode must keep `train_number` as a zero-padded string, never an integer, since special trains like `"00131"` have leading zeros.)*
- **Journey date nuance (critical):** FogMode's `leg1.date` / `leg2.date` represents the **calendar date at the boarding/transfer station**, whereas the dataset's `start_date` is the **date the train departed its origin**. For overnight/multi-day trains, matching requires joining on `(train_number, station_code)` AND **`DATE(scheduled_arrival) == leg1.date`** (for leg 1) or **`DATE(scheduled_departure) == leg2.date`** (for leg 2) — **NOT** `start_date == leg.date`!
- **Representative older-config sample (`2025-02-08_2026-02-07`, `train_number="01595"`, `seq=2`, `station_code="CNO"`):** Confirms `train_name=""`, `category=""`, `actual_arrival="2025-02-08T03:27:00"`, `actual_departure=null`, `departure_delay_min=null`, and `arrival_reported`/`departure_reported`/`run_quality` all `null`.
- **Note on remote search verification:** `datasets-server` `/search` on `2026-10-10_` confirmed **`PRYJ` (`33,989` matching rows)** — e.g., `22438 PRYJ HUMSAFAR`, `start_date=2026-10-08`, `arrival_reported=true`, `run_quality=1.0`. `12418` and `CNB` timed out on the 10.85M-row split, and `12424` returned `0` via `/search` (either absent or unindexed for numeric-like strings in HF full-text search). Exact train/station coverage counts for FogMode's 12 stations and demo trains must be verified directly against local Parquet files in Phase 6D.2.

### Capability Matrix
| Validation Target | Validatable with `2026-10-10_` alone? | Explanation |
|---|---|---|
| **General train-delay evolution (offline hindcast)** | **Yes (with caveats)** | Replay `Report`s sequentially at upstream *reported* stops `s < s_transfer` (setting `now_min = actual_departure[s]`, `run_left_min = scheduled_arrival[s_transfer] - scheduled_departure[s]`) and evaluate `mu` vs `actual_delay_min[s_transfer]` on `arrival_reported=true` target stops. Caveat: excludes real-time reporting lag (assumes report is known at `actual_departure[s]`). |
| **Connecting-train missed-interchange (offline hindcast)** | **Yes (with caveats)** | Construct realistic synthetic/scheduled interchange pairs `(train1 arriving at S, train2 departing S)` with `gap_min = sched_dep2 - sched_arr1 ∈ [mct, 720]` using `2026-10-10_` runs (which have **both** `actual_arrival` and `actual_departure`!). Ground truth: `missed = 1` if `actual_arr1 + mct > actual_dep2` (or either leg disrupted), restricted to `arrival_reported_1=true AND departure_reported_2=true`. Caveat: `mct` is a catalog/profile assumption, not observed walking time. |
| **Live-production prediction snapshots** | **No (Blocked)** | FogMode has **0** archived historical predictions (`SnapshotsTable` TTL = 3 days). Cannot validate historical live API latency, stale-feed alerts, or actual passenger journeys until archival is enabled. |
| **Fog-specific risk predictions** | **No (Blocked without weather join)** | Dataset contains **no** visibility or weather fields. Validating `FOG_PRESETS` or `VISIBILITY_KNOTS` requires joining historical hourly visibility (e.g., Open-Meteo Archive / ERA5 or IMD/METAR station visibility) at `(station_lat, station_lon, prediction_time_ist)` — and **not** at `actual_arrival` time. |
| **Platform-change alerts (`R8`)** | **No (Blocked)** | Dataset contains **no** platform column. Only FogMode's own archived live RailRadar evaluations (or an official source with platform history) can validate `R8`. |

---

## 5. Data Leakage Risks & Safeguards

| Leakage Risk | Why It Corrupts Validation | Mandatory Safeguard |
|---|---|---|
| **1. Post-run `status` leakage** | `status` (`cancelled`, `diverted`, `incomplete`, `partially_cancelled`) is recorded **after** the run ends. Feeding `status="cancelled"` at `t = 0` when the train was cancelled mid-route leaks the future. | During hindcast replay at `t_now`, only feed `status="RUNNING"` while the train has reported stops `≤ t_now`. Do **not** feed final `status="cancelled"` unless evaluating the cancellation-handling policy separately (or where 0 stops were reported prior to `t_now`). |
| **2. Future stop / NTES interpolation leakage** | `arrival_reported=false` times are filled in by NTES (often backward/forward-interpolated from downstream reported stops!). Feeding an estimated stop at `t_now` leaks future delay. | In the primary evaluation, **only** construct input `Report`s from stops with `reported=true` and `actual_time ≤ t_now`. Exclude `run_quality < 0.8` from the primary cohort (report it in a separate sensitivity bucket). |
| **3. Using `actual_arrival` as `t_now` without lag** | In production, NTES/RailRadar updates arrive minutes after a train passes a station. | Report primary hindcast at `lag = 0 min` (upper bound on freshness) AND run sensitivity checks with `lag ∈ {5, 10, 15} min`. |
| **4. File-date leakage across splits** | Splitting by Parquet filename (finish date) puts a 3-day train starting in train-split into the test-split (and leaks correlated corridor disruptions on the same day). | Split strictly chronologically by **transfer date** (with a **≥ 2-day purge/embargo gap** between train, validation, and test splits) so no multi-day run or same-day fog event straddles a split boundary. |
| **5. Weather forecast vs. reanalysis leakage** | Joining ERA5/observed visibility at `actual_arrival` (or even future `scheduled_arrival`) uses future weather unavailable at `t_now`. | Join visibility **only** at `≤ t_now` (or archived historical forecast issued at `≤ t_now`), never future observed visibility. |
| **6. Final-day censoring** | Runs starting `2026-12-16` / `2026-12-17` that are still running on `2026-12-18` are not yet in `2026-12-17.parquet` (only short/on-time runs finished on time!). | Drop the **last 3 calendar days** of the downloaded window when filtering by `start_date` to eliminate right-censoring bias. |

---

## 6. Recommended Reproducible Validation Methodology (Phase 6D.2+)

### 1. Cohort construction & chronological split (`2026-10-10_` only)
- Download a reproducible, pinned subset of daily Parquet files (e.g., `2026-10-10` through `2026-12-17`, recording SHA-256 checksums in `data/historical/manifest.json`, gitignored so large binaries are never committed).
- Exclude right-censored final 3 days (`2026-12-15..17` when filtering by `start_date`) and log missing dates (`2026-10-26`, `2026-10-27`).
- Split chronologically by **transfer date** with a **2-day embargo gap** (example for `2026-10-10..2026-12-14`, ~64 days):
  - **Train (exploration/fit only, future 6D.3):** ~50% (first ~32 days, Oct 10 – Nov 10)
  - **Embargo:** 2 days (Nov 11 – Nov 12)
  - **Validation (threshold/hyperparameter tuning):** ~20% (~12 days, Nov 13 – Nov 24)
  - **Embargo:** 2 days (Nov 25 – Nov 26)
  - **Test (locked, single final evaluation):** ~30% (~18 days, Nov 27 – Dec 14)
  *(Note: As Dec 2026 – Feb 2027 files publish, expand the test window to capture peak winter fog; never tune on the test split.)*
- Stratify evaluation by:
  - **Lead time** before scheduled leg-1 arrival: `30–60m`, `60–120m`, `120–180m`, `180–360m`.
  - **Planned buffer** (`gap_min - mct_min`): tight (`0–15m`), moderate (`15–45m`), comfortable (`> 45m`).
  - **Corridor / station:** FogMode's 12 northern-India stations vs. all-India sample.
  - **Data quality:** Primary (`reported=true` on both target legs, `run_quality ≥ 0.8`) vs. noisy (`run_quality < 0.8`).

### 2. Outcome definitions
- **Primary binary outcome (`missed_connection`):**
  - `1` if `actual_arrival_1 + mct_min > actual_departure_2` (both `reported=true`).
  - `0` otherwise.
  - Disrupted runs (`cancelled`, `partially_cancelled`, `diverted`) are reported **separately** (never silently dropped or conflated with Gaussian delay misses).
- **Continuous delay error (feeder & connecting legs):**
  - `err = mu - actual_delay_min_at_transfer` (MAE, RMSE, bias, and 90th-percentile absolute error).
- **Alert-level outcome:**
  - Triggered if any `WATCH` / `AT_RISK` / `CRITICAL` alert fires prior to `actual_arrival_1` (evaluated per threshold separately).

### 3. Metrics
- **Classification (per state threshold `WATCH`/`AT_RISK`/`CRITICAL`):**
  - Precision, Recall (sensitivity), **False-Positive Rate (FPR)** (false-alarm rate), **False-Negative Rate (FNR)** (missed-alert rate), F1, and PR-AUC / ROC-AUC.
  - Report **coverage / abstention rate** (`%` of evaluated pairs classified as `UNKNOWN` / `risk_score = None`) — a model that abstains on hard cases must not appear artificially accurate.
- **Calibration metrics (only where outputs are evaluated as probabilities):**
  - Because `risk_score` is currently an **uncalibrated heuristic** (`is_calibrated_probability = False`), compute **Brier score**, **ECE (10-bin Expected Calibration Error)**, and **reliability curves** strictly as a **diagnostic** showing *how miscalibrated* the current heuristic is — **never** to claim it is calibrated unless/until a post-hoc calibrator (e.g., isotonic/Platt) is fit on Train and verified on the locked Test split in Phase 6D.3+.
- **Interval coverage:** Empirical fraction of outcomes falling inside `[mu - 1.645*sigma, mu + 1.645*sigma]` (nominal 90%).

### 4. Baseline comparisons
Every FogMode evaluation must be benchmarked against simple, leakage-free baselines on the exact same cohort:
1. **Schedule-only baseline:** Assume zero delay (`shortfall = mct - gap`).
2. **Persistence (zero-drift) baseline:** Assume `delay_at_transfer = last_observed_delay` (no slope, no fog drift).
3. **Rule-of-thumb heuristic:** Flag `AT_RISK` whenever `last_delay_1 - last_delay_2 >= gap - mct`.
4. **Climatology / base-rate baseline:** Constant prevalence of `missed_connection` from the Train split (for Brier Skill Score).

### 5. Coverage & missing-data reporting
Every validation run must emit a summary table reporting: total candidate runs, dropped due to missing files (`2026-10-26`, `2026-10-27`), dropped due to right-censoring, dropped due to `reported=false` target times, dropped due to missing upstream reports prior to `t_now`, non-completed runs (`cancelled`, `partially_cancelled`, `diverted`, `incomplete`), and duplicate/invalid timestamps.

---

## 7. Exact Blockers & Next Implementation Steps

### Blockers (to move from `PARTIALLY READY` to full validation)
1. **No Parquet reader in `.venv`:** Install `duckdb` or `pyarrow` as a **dev-only** dependency (e.g., `requirements-dev.txt`, never bundled into Lambda!).
2. **No historical weather/visibility data:** Required before claiming any fog-specific validation. (Candidate: Open-Meteo Historical Weather API / METAR archives for FogMode's 12 stations — requires separate Phase 6D weather-source check and attribution review.)
3. **No live prediction archive:** `SnapshotsTable` expires after 3 days. Add an approved S3 archive export (DynamoDB Stream → S3 or scheduled daily export) to capture real live `SnapshotsTable` + `TripsTable` outcomes going forward (needed for `R8` platform-change validation and real-time feed-lag validation).
4. **Unverified full-split data-quality counts:** Because `datasets-server` `/statistics` returned HTTP 500 and `/filter`/`/search` timed out remotely, exact status counts, null rates, and duplicate checks on `2026-10-10_` must be run locally in Phase 6D.2.

### Recommended Next Steps (Phase 6D.2 — after approval)
1. Add `requirements-dev.txt` (e.g., `duckdb` or `pyarrow`) and add `data/historical/` to `.gitignore`.
2. Build a standalone offline script `scripts/validate_historical.py` (outside `src/`, zero production impact) that:
   - Downloads a pinned list of `2026-10-10_` daily Parquet files with SHA-256 manifest verification.
   - Runs automated data-quality checks (status counts, null rates, reported-vs-estimated share, duplicates, monotonicity, FogMode 12-station coverage).
   - Builds leakage-free chronological splits with 2-day embargo + 3-day right-censoring drop.
   - Replays upstream *reported* stops through `common.fogmode_risk.assess_connection()` and compares against the 4 baselines, outputting a reproducible JSON + Markdown report.
3. Add unit tests for the hindcast loader/leakage guards (using tiny in-memory/temp fixtures, no large files committed).
