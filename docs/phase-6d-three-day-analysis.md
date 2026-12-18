# FogMode — Phase 6D.3: Three-Day Historical Outcome Analysis

- **Branch:** `milestone-6/real-world-readiness`
- **Report generated (UTC):** `2026-12-18T09:29:42.632736+00:00`
- **Sample retrieved (UTC):** `2026-12-18T09:28:17.461054+00:00`
- **Phase 6D.3 Verdict:** **`SAMPLE ANALYSIS SUCCESSFUL`**
- **Phase 6D.3.1 Hardening Verdict:** **`READY TO SCALE HISTORICAL OUTCOME ANALYSIS`** *(for descriptive/retrospective analysis on a larger approved slice of `2026-10-10_`; all four data-quality anomalies are resolved, raw source values are preserved, and the 8.00% connection missed rate is invariant across strict reporting, anomaly-screening, and repeated-station sensitivity checks)*
- **Genuine FogMode predictive validation status:** **`BLOCKED`** — post-run datasets cannot supply archived prediction-time snapshots, visibility/weather observations, or platform numbers.

> **Attribution (CC BY 4.0):** Source: `pjay-in/indian-railways-delays` (config `2026-10-10_`, NTES/CRIS post-run crawl), https://huggingface.co/datasets/pjay-in/indian-railways-delays, licensed under CC BY 4.0.
>
> **Important methodological note:** All delay and connection numbers below are **retrospective, descriptive outcome summaries** computed from post-run records. This report does **not** claim precision, recall, FPR, FNR, Brier score, ECE, or calibration for FogMode's risk engine, because no independent archived prediction-time snapshots exist.

---

## 1. Approved Three-Day Sample & Provenance

Only **3 daily Parquet files** from `pjay-in/indian-railways-delays` configuration `2026-10-10_` were downloaded (`4,654,649` bytes / ~4.44 MiB total). Neither the remaining 64 files of the 67-file dataset nor the older Kaggle-derived configuration were downloaded.

| File (`data/historical/2026-10-10_/`) | Date | Day of Week | Selection Rationale | Size (bytes) | Rows Read | Clean Rows | Excluded | SHA-256 |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | --- |
| `2026/10/2026-10-28.parquet` | `2026-10-28` | Wednesday | Missing-date boundary (immediately after missing `2026-10-26` & `2026-10-27`) | 1,577,051 | 157,471 | 157,108 | 363 | `7314cf1e3a5faf8cda2ddedf3929aad051cc21f075a079862cd7fa31a5635134` |
| `2026/11/2026-11-18.parquet` | `2026-11-18` | Wednesday | Ordinary mid-week day | 1,569,053 | 158,803 | 158,439 | 364 | `64381baf85fd636bb43a98a438b66d26c015848bbb1effa32925513f0a4c64f4` |
| `2026/12/2026-12-06.parquet` | `2026-12-06` | Sunday | Weekend day / early winter | 1,508,545 | 153,122 | 152,793 | 329 | `2d5b899ee8ad3ee062c9d1efedc6bd4376c1d49e5a7d840a06f08fe7cc8cf0fc` |
| **Total** | — | — | **3 representative files** | **4,654,649** | **469,396** | **468,340** | **1,056** | Manifest saved in `data/historical/2026-10-10_/manifest.json` |

### Download & execution commands

```powershell
.\.venv\Scripts\python.exe -m tools.historical_validation download --dates 2026-10-28 2026-11-18 2026-12-06 --max-files 3
.\.venv\Scripts\python.exe -m tools.historical_validation run --max-pairs 200000
```

### Real-data schema fix applied in Phase 6D.3

Running the Phase 6D.2 pipeline against the real Hugging Face Parquet files revealed that `train_number` and `station_code` are encoded as Arrow `dictionary<values=string, indices=int32, ordered=0>` rather than plain `string`. All four timestamp columns already carried strict IST (`+05:30`) metadata and passed unchanged.

- **Fix:** Added `_is_string_like()` in `tools/historical_validation/schema.py` to accept `string`, `large_string`, `string_view`, and `dictionary` types whose `value_type` is string-like (still rejecting integer `train_number` columns and preserving leading zeros).
- **Regression test:** Added a dictionary-encoded `train_number` assertion inside `test_ist_timezone_preservation_and_schema_rejection` in `tests/test_historical_validation.py`.
- **Production code (`src/`, `web/`, `template.yaml`):** Untouched.

---

## 2. Ingestion & Data Quality Summary

| Metric | Value | Notes |
| --- | ---: | --- |
| Files inspected / file errors | 3 / 0 | No truncated reads (`truncatedByMaxRows: false`) |
| Total rows read | 469,396 | Across 3 daily files |
| Clean rows retained | 468,340 | 99.78% of read rows |
| Excluded rows | 1,056 | 0.22% of read rows |
| — `invalid_station_code` | 1,051 | Legitimate 1-letter IR codes (e.g. `R` Raipur, `G` Gondia, `J` Jalna) rejected by `^[A-Z0-9]{2,10}$` |
| — `non_monotonic_stop_times` | 5 | `actual_departure < actual_arrival` at the same stop |
| — Duplicate `(train_number, start_date, seq)` | 0 | Zero duplicates across all 3 files |
| — Delay inconsistencies | 0 | `*_delay_min` matched `actual - scheduled` on every checked row |
| — Invalid/naive/non-IST timestamps | 0 | All timestamp columns preserved strict IST (`+05:30`) |
| Distinct trains | 9,089 | Includes **240** zero-padded train numbers (e.g. `00112`, `00441`, `00442`, `00461`, `00462`) preserved as strings |
| Repeated station in same run | 111 | Loop/reversing routes flagged, not silently merged |
| `start_date` range in rows | `2026-10-25` → `2026-12-06` | Earlier `start_date` values reflect multi-day trains still running on `2026-10-28` |
| File-date coverage (`2026-10-28` → `2026-12-06`) | 3 dated files; 37 gaps listed | The 37 listed `missingFileDates` are expected because only 3 non-adjacent files were intentionally downloaded |
| FogMode station catalog matching (`src/data/stations.json`) | **12 / 12** (100%) | Matched: `ALJN, ANVT, BSB, CNB, DDU, ETW, GZB, LKO, NDLS, PNBE, PRYJ, TDL`; 0 missing; 8,590 extra dataset stations |

### Missing values (across 468,340 clean rows)

- **Zero nulls:** `train_number`, `train_name`, `category`, `start_date`, `status`, `seq`, `station_code`, `run_quality`.
- **Non-zero nulls:** `scheduled_arrival` (`24,657`, origin stops), `scheduled_departure` (`24,657`, terminal stops), `actual_arrival` (`168,974`), `actual_departure` (`168,554`), `arrival_reported` (`102`), `departure_reported` (`102`), `arrival_delay_min` (`169,007`), `departure_delay_min` (`168,587`).

### Run-status distribution (clean rows)

| Status | Rows | Share |
| --- | ---: | ---: |
| `completed` | 437,948 | 93.51% |
| `cancelled` | 11,132 | 2.38% |
| `partially_cancelled` | 8,574 | 1.83% |
| `incomplete` | 7,654 | 1.63% |
| `diverted` | 1,692 | 0.36% |
| `unknown:not_started` | 1,340 | 0.29% |
| **Total** | **468,340** | **100.00%** |

> **Real-data discovery:** `not_started` (1,340 rows) was not documented in the Hugging Face dataset card and was conservatively mapped to `unknown:not_started` (excluded from primary `completed` cohorts).

### Reported vs. estimated vs. missing actual observations (clean rows)

| Observation Type | Arrival Rows | Departure Rows |
| --- | ---: | ---: |
| Reported (`*_reported = True`, non-null actual) | 299,495 | 299,964 |
| Estimated (`*_reported = False`, non-null actual) | 137 | 139 |
| Null actual (origin/terminal stops, unrecorded, or disrupted) | 168,708 | 168,237 |
| — *of which `*_reported = True` but actual is null* | *5* | *6* |
| **Total** | **468,340** | **468,340** |

---

## 3. Train-Delay Outcome Analysis (Retrospective, Descriptive)

Primary analysis uses **reported actuals on `completed` runs only**. Estimated actuals (`*_reported = False` with non-null actual) are kept strictly separate. Across the `468,340` clean rows, `30,392` rows were non-completed; among `completed` runs (`437,948` rows), `125,212` scheduled arrivals and `124,917` scheduled departures lacked an actual timestamp (`arrivalMissingOrNullCount` / `departureMissingOrNullCount`), and `22,918` arrivals had no `scheduled_arrival` (origin stops).

### 3.1 Overall distributions (minutes; negative = early)

| Cohort | Count | Mean | Std | Min | p10 | p25 | Median (p50) | p75 | p90 | p95 | Max | `<= 0m` | `> 15m` | `> 60m` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Arrival — Reported (primary)** | 289,689 | 37.14 | 76.17 | −1,456.0 | 0.0 | 5.0 | 15.0 | 41.0 | 97.0 | 156.0 | 2,286.0 | 11.39% | 49.98% | 17.12% |
| Arrival — Estimated (separate) | 129 | 157.43 | 111.91 | 48.0 | 78.8 | 99.0 | 109.0 | 158.0 | 267.0 | 458.2 | 533.0 | 0.00% | 100.00% | 99.22% |
| **Departure — Reported (primary)** | 289,978 | 38.68 | 69.64 | −118.0 | 1.0 | 5.0 | 16.0 | 42.0 | 97.0 | 155.0 | 2,243.0 | 8.22% | 51.32% | 17.31% |
| Departure — Estimated (separate) | 131 | 157.37 | 111.56 | 48.0 | 78.0 | 98.5 | 109.0 | 159.0 | 267.0 | 457.0 | 532.0 | 0.00% | 100.00% | 99.24% |

- **Thresholds:** On-time/early = `delay <= 0 min`; delayed > 15 min = `delay > 15 min`; heavily delayed = `delay > 60 min`.
- **Strong selection bias in estimated rows:** Once null actuals are separated, only `129` completed arrival rows (`131` departure rows) are estimated, and **99.2%** of them are delayed `> 60 min` (mean `157.4 min`, median `109.0 min`) — validating the decision to isolate them from primary reported metrics.
- **Arrival-only `≈ −1,440 min` (−24 h) outlier defect:** Reported arrivals reach `min = −1,456.0 min` (and cluster near `−1,440 min` across multiple trains: e.g., `15508` min `−1,428.0`, `54047` min `−1,406.0`, `22958` min `−1,428.0`, `NDLS` min `−1,413.0`), whereas reported departures reach only `min = −118.0 min`. Because `arrival_delay_min == actual_arrival - scheduled_arrival` passed with zero mismatches, this is an upstream NTES/crawler **off-by-one-day date attribution anomaly** on `actual_arrival` around midnight rollover, not a pipeline arithmetic bug. It slightly pulls down mean arrival delay (`37.14` vs `38.68` departure) and inflates arrival std (`76.17` vs `69.64`).

### 3.2 Per-station delays across the 12 FogMode catalog stations (reported, completed)

| Station | MCT (min) | Arr `n` | Arr Mean | Arr p50 | Arr p90 | Arr `<=0m` | Arr `>60m` | Dep `n` | Dep Mean | Dep p50 | Dep p90 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `ALJN` | 15 | 250 | 71.26 | 36.0 | 172.2 | 3.60% | 32.00% | 251 | 66.73 | 35.0 | 161.0 |
| `ANVT` | 20 | 89 | 73.51 | 27.0 | 200.8 | 21.35% | 39.33% | 77 | 19.09 | 1.0 | 44.4 |
| `BSB` | 20 | 365 | 59.22 | 20.0 | 164.4 | 26.03% | 31.23% | 369 | 54.95 | 16.0 | 150.4 |
| `CNB` | 20 | 564 | 51.32 | 23.0 | 126.7 | 14.89% | 27.30% | 562 | 51.52 | 22.0 | 128.9 |
| `DDU` | 22 | 471 | 62.22 | 12.0 | 200.0 | 33.33% | 27.60% | 474 | 65.53 | 12.0 | 197.7 |
| `ETW` | 12 | 233 | 44.34 | 23.0 | 110.6 | 12.88% | 21.03% | 231 | 48.91 | 25.0 | 113.0 |
| `GZB` | 15 | 540 | 59.23 | 24.0 | 161.0 | 11.30% | 29.07% | 531 | 52.50 | 16.0 | 151.0 |
| `LKO` | 20 | 350 | 60.99 | 28.5 | 155.4 | 22.57% | 33.43% | 346 | 60.88 | 23.5 | 161.0 |
| `NDLS`* | 25 | 464 | 50.61 | 25.0 | 139.4 | 10.99% | 24.35% | 438 | 33.34 | 7.0 | 87.6 |
| `PNBE` | 20 | 393 | 49.08 | 28.0 | 137.0 | 18.58% | 24.17% | 397 | 49.18 | 22.0 | 124.8 |
| `PRYJ` | 20 | 359 | 54.63 | 18.0 | 144.6 | 24.23% | 23.96% | 352 | 57.95 | 20.0 | 154.4 |
| `TDL` | 15 | 269 | 56.35 | 21.0 | 161.4 | 21.19% | 24.16% | 271 | 58.14 | 22.0 | 164.0 |

*\*`NDLS` arrival mean (`50.61`) and std (`144.93`) are affected by at least one `−1,413.0 min` (−24 h) outlier.*

Every catalog corridor station experiences substantially higher arrival delays (means `44.3–73.5 min`, medians `12.0–36.0 min`, `> 60m` rates `21.0%–39.3%`) than the national 3-day average (`37.14 min` mean, `17.12%` `> 60m`). Terminal hubs (`ANVT`, `NDLS`) show the expected asymmetry between late incoming arrivals (`73.5` / `50.6 min` mean) and much cleaner originating departures (`19.1` / `33.3 min` mean).

### 3.3 Selected key corridor trains & extremes (reported arrivals, completed)

| Train | Stop Obs (`n`) | Mean (min) | p50 (min) | p90 (min) | Max (min) | `<= 0m` | `> 60m` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `12004` | 24 | 0.62 | 0.5 | 10.4 | 13.0 | 50.00% | 0.00% |
| `12302` | 23 | 8.61 | 6.0 | 17.6 | 20.0 | 4.35% | 0.00% |
| `12310` | 18 | 12.94 | 12.0 | 25.9 | 31.0 | 11.11% | 0.00% |
| `12418` | 15 | 20.80 | 21.0 | 39.6 | 57.0 | 6.67% | 0.00% |
| `12424` | 72 | 24.85 | 22.0 | 55.9 | 102.0 | 11.11% | 6.94% |
| `12802` | 86 | 42.80 | 28.5 | 118.0 | 224.0 | 6.98% | 18.60% |
| `22438` | 4 | 103.50 | 112.5 | 125.2 | 130.0 | 0.00% | 75.00% |
| `00131` | 0 | — | — | — | — | — | — |

- **Highest mean arrival delay (`n >= 15`):** `14664` (`n=17`, mean `2,149.59`, p50 `2,210.0`, max `2,270.0`), `01045` (`n=15`, mean `1,165.87`, p50 `1,168.0`, max `1,366.0`), `05586` (`n=19`, mean `998.05`, p50 `1,075.0`, max `1,287.0`), `22584` (`n=23`, mean `945.65`, p50 `928.0`, max `1,025.0`), `20821` (`n=24`, mean `794.21`, p50 `761.5`, max `1,053.0`). Note that `01045` and `05586` confirm leading-zero train numbers survive end-to-end.
- **Lowest mean arrival delay (`n >= 15`):** `15508` (`mean −122.85`, `min −1,428.0`, `p50 7.0`), `54047` (`mean −121.96`, `min −1,406.0`, `p50 37.0`), `22958` (`mean −86.28`, `min −1,428.0`, `p50 4.0`) — all three are artifacts of the `≈ −1,440 min` arrival-date anomaly rather than genuinely early trains (their medians are positive: `4–37 min`).

---

## 4. Connecting-Train Outcome Analysis

Candidate pairs were built with `discover_connection_pairs()` across all 12 FogMode catalog stations: distinct trains at the same station with `0 < scheduled_departure − scheduled_arrival <= 720 min` (using exact IST timestamps, including cross-midnight transfers) and each station's configured `mctMin`. Setting `--max-pairs 200000` yielded **170,225** pairs (not truncated).

A pair enters the **primary evaluated** cohort **only** when both trains have `status = completed` and both `arrival_reported` (inbound) and `departure_reported` (outbound) are `True` with non-null actual timestamps. Missing actuals are **never** inferred as missed connections.
Outcome definition: `actual_margin_min = (actual_dep − actual_arr) − mct_min`; **`SUCCESSFUL`** iff `actual_margin_min >= 0`, **`MISSED`** iff `actual_margin_min < 0`.

### 4.1 Overall connection summary

| Metric | Count | Share |
| --- | ---: | ---: |
| Total candidate pairs (`0 < gap <= 720 min`) | 170,225 | 100.00% |
| Primary evaluated pairs | 156,008 | 91.65% of candidate pairs |
| — Cross-midnight primary pairs | 42,199 | 27.05% of primary pairs |
| — **Successful (`actual_margin >= 0`)** | **143,525** | **92.00%** of primary pairs |
| — **Missed (`actual_margin < 0`)** | **12,483** | **8.00%** of primary pairs |
| Excluded pairs (total) | 14,217 | 8.35% of candidate pairs |
| — Disrupted (cancelled / partial / diverted / incomplete) | 8,899 | 5.23% of candidate pairs |
| — Other (missing actual timestamp) | 5,318 | 3.12% of candidate pairs |

### 4.2 Exclusion reasons

| Exclusion Reason | Count | Category |
| --- | ---: | --- |
| `missing_outbound_actual` | 3,228 | Missing actual |
| `outbound_cancelled` | 3,045 | Disrupted |
| `missing_inbound_actual` | 2,090 | Missing actual |
| `inbound_cancelled` | 1,864 | Disrupted |
| `outbound_partially_cancelled` | 1,320 | Disrupted |
| `inbound_partially_cancelled` | 1,188 | Disrupted |
| `inbound_diverted` | 957 | Disrupted |
| `outbound_diverted` | 437 | Disrupted |
| `inbound_incomplete` | 78 | Disrupted |
| `outbound_incomplete` | 10 | Disrupted |
| **Total excluded** | **14,217** | — |

### 4.3 Transfer-time distributions (156,008 primary pairs, minutes)

| Distribution | Mean | Std | Min | p10 | p25 | Median (p50) | p75 | p90 | p95 | Max |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Scheduled gap (`sched_dep − sched_arr`) | 336.17 | 205.66 | 1.0 | 61.0 | 155.0 | 325.0 | 510.0 | 630.0 | 675.0 | 720.0 |
| Actual margin (`actual_dep − actual_arr − mct`) | 306.44 | 240.52 | −1,325.0 | 16.0 | 125.0 | 300.0 | 487.0 | 621.0 | 678.0 | 2,039.0 |

### 4.4 Outcomes by planned buffer (`scheduled_gap − mct_min`)

| Planned Buffer Bucket | Successful | Missed | Total | Missed Rate |
| --- | ---: | ---: | ---: | ---: |
| `below_mct (<0m)` | 1,511 | 2,283 | 3,794 | 60.17% |
| `tight (0–15m)` | 2,878 | 2,068 | 4,946 | 41.81% |
| `moderate (15–45m)` | 5,887 | 2,146 | 8,033 | 26.71% |
| `comfortable (>45m)` | 133,249 | 5,986 | 139,235 | 4.30% |
| **Total** | **143,525** | **12,483** | **156,008** | **8.00%** |

Missed-connection rates decline strictly monotonically with planned buffer (`60.2% → 41.8% → 26.7% → 4.3%`). Notice that `39.8%` of `below_mct` pairs still succeeded (primarily when the outbound train was also delayed), while `4.3%` of `comfortable (>45m)` pairs (`5,986` pairs — nearly half of all `12,483` misses) were still missed because of large corridor delays.

### 4.5 Per-station connection outcomes (primary evaluated pairs)

| Station | Total Pairs | Primary Evaluated | Missed | Missed Rate |
| --- | ---: | ---: | ---: | ---: |
| `ANVT` | 102 | 95 | 17 | 17.89% |
| `NDLS` | 19,520 | 16,512 | 1,887 | 11.43% |
| `DDU` | 21,804 | 20,252 | 1,775 | 8.76% |
| `ALJN` | 6,161 | 5,983 | 506 | 8.46% |
| `BSB` | 11,219 | 10,441 | 880 | 8.43% |
| `GZB` | 28,933 | 26,379 | 2,165 | 8.21% |
| `TDL` | 6,860 | 6,198 | 473 | 7.63% |
| `LKO` | 12,095 | 11,060 | 810 | 7.32% |
| `PRYJ` | 12,262 | 11,289 | 812 | 7.19% |
| `PNBE` | 14,198 | 12,963 | 912 | 7.04% |
| `CNB` | 32,034 | 30,130 | 1,977 | 6.56% |
| `ETW` | 5,037 | 4,706 | 269 | 5.72% |

---

## 5. Schedule-Only Baseline Comparison

The existing pre-run **schedule-only baseline** predicts `MISSED` strictly when `planned gap_min < mct_min` (using zero post-run delay information; evaluated on the 156,008 primary pairs):

- **Flagged (`gap < mct`):** `3,794` (`2,283` actually missed; `1,511` actually succeeded — `60.17%` of flagged pairs missed).
- **Unflagged (`gap >= mct`):** `152,214` (`10,200` actually missed; `142,014` actually succeeded).
- **Capture of realized misses:** The schedule-only rule captures only `2,283 / 12,483` (`18.29%`) of realized missed connections; **`10,200` (`81.71%`)** occurred on connections whose scheduled gap met or exceeded MCT and were broken by realized delays.

### FogMode predictive validation status

- `predictiveValidationPossible`: **`false`**
- `predictiveMetrics.status`: **`BLOCKED`**
- No precision, recall, FPR, FNR, ROC-AUC, Brier score, or calibration metric is computed or claimed for FogMode.

---

## 6. Chronological Split Caveat (Sparse 3-Day Sample)

With `embargoDays = 2` and `rightCensorDays = 3` applied over the 40-calendar-day span (`2026-10-25` → `2026-12-06`, cutoff `2026-12-03`), `assign_chronological_splits()` produced:

- `train`: `57,203`
- `val`: `59,773`
- `excluded_right_censored`: `53,243`
- `test`: `3`
- `embargo`: `3`

Because this sample consists of 3 **non-adjacent** files, the `2026-12-06` file falls inside the 3-day right-censor window (`2026-12-04..2026-12-06`), leaving only 3 multi-day carry-over rows in `test`. Chronological splits should only be used once a contiguous multi-week download is approved.

---

## 7. Data Integrity, Reproducibility & Artifacts

- **Train numbers:** Preserved as strings (`240` leading-zero trains confirmed).
- **Timestamps:** Preserved in strict IST (`+05:30`); zero naive/UTC conversions.
- **No post-run leakage:** Post-run actuals were never fed as prediction-time inputs; `assert_no_post_run_leakage()` and `compute_predictive_metrics()` guards remain active.
- **Reproducibility check:** Re-running `run_pipeline(..., max_pairs=200000)` into a separate directory (`rerun_check/`, removed after verification) and hashing the full sorted JSON excluding `generatedAtUtc` produced an **identical** SHA-256 digest (`REPRODUCIBLE: True`, `sha256` prefix `90c6a56a7d2cfdd3`).
- **Gitignore verification (`git check-ignore -v`):**
  - `data/historical/` ignored at `.gitignore:30`
  - `reports/historical_validation/` ignored at `.gitignore:31`
- **Local machine-readable outputs (gitignored):**
  - `data/historical/2026-10-10_/manifest.json`
  - `reports/historical_validation/report.json`
  - `reports/historical_validation/report.md`
  - `reports/historical_validation/three_day_breakdown.json`

---

## 8. Small Pipeline Refinements Recommended Before Broader Analysis

None of these block Phase 6D.3 or affect production `src/`, but they should be addressed before running a larger multi-week historical download:

1. **Allow 1-letter IR station codes** (`^[A-Z0-9]{1,10}$`) so legitimate stations (`R`, `G`, `J`, etc. — 1,051 rows here) are not dropped as `invalid_station_code`.
2. **Add `not_started` to the explicit known-status enum** in `tools/historical_validation/ingest.py` (still kept out of `completed` cohorts).
3. **Screen arrival-only `≈ −1,440 min` outliers** (e.g., report a separate Winsorized/filtered cohort or flag `delay_min < −360` as `suspected_arrival_date_offset`) without silently altering raw dataset rows.
4. **Add a dedicated `summarize_margins()` label set** so `actualMarginSummary` and `scheduledGapSummary` do not reuse `summarize_delays()`'s `onTimeOrEarlyRate` / `delayedGt*Rate` field names (e.g., `onTimeOrEarlyRate: 0.0813` on `actualMarginSummary` actually means `margin <= 0 min`, not on-time arrival).

---

## 9. Verification Results

| Check | Command | Result |
| --- | --- | --- |
| Python compile check | `.\.venv\Scripts\python.exe -m py_compile tools\historical_validation\schema.py` | **Pass** (exit 0) |
| Historical-validation tests | `.\.venv\Scripts\python.exe -m pytest -q tests/test_historical_validation.py` | **6 passed** in 0.38s |
| Full Python 3.12 test suite | `.\.venv\Scripts\python.exe -m pytest -q` | **358 passed** in 30.51s |
| Frontend Node tests | `node --test web/tests/helpers.test.js web/tests/api.test.js web/tests/auth.test.js` | **25 passed, 0 failed** (11 suites) |
| Vite production build | `npm.cmd --prefix web run build` | **Pass** (`built in 7.78s`, 2,178 modules) |

---

## 10. Phase 6D.3.1 — Historical Data Quality Hardening

After Phase 6D.3, a targeted hardening pass was run against the **exact same** 3 downloaded Parquet files (no additional files downloaded; all 3 manifest SHA-256 hashes re-verified as matching on disk). Production code (`src/`, `web/`, `template.yaml`) and risk formulas were **not** modified.

### 10.1 Station-code conventions & validation

Inspecting all `1,051` rows rejected by `^[A-Z0-9]{2,10}$` showed **6 distinct values — all legitimate single-letter uppercase Indian Railways station codes** and zero malformed entries:

| Code | Rows Recovered |
| --- | ---: |
| `R` | 384 |
| `G` | 289 |
| `D` | 187 |
| `J` | 121 |
| `S` | 38 |
| `Y` | 32 |
| **Total** | **1,051** |

- **Rule change (`tools/historical_validation/ingest.py`):** `_STATION_RE` updated to `^(?:[A-Z]|[A-Z0-9]{2,10})$` with strict uppercase and whitespace enforcement (`raw_stn == raw_stn.strip()`). Rejects empty strings, whitespace, lowercase (e.g. `r`, `cnb`), stray single digits (`1`), punctuation (`R-1`, `ND.LS`), spaces, `>10` chars, and `None`.
- **Effect on ingestion:** `cleanRowCount` rose from `468,340` → **`469,391`** (out of `469,396` read); `excludedCount` dropped from `1,056` → **`5`** (all 5 `non_monotonic_stop_times`); `extraDatasetStationCount` rose from `8,590` → **`8,596`**.

### 10.2 Explicit `not_started` run status

All `469,396` rows contain exactly 6 distinct status strings (`completed`, `cancelled`, `partially_cancelled`, `incomplete`, `diverted`, `not_started`).

- **Rule change:** Added `not_started` to `KNOWN_STATUSES` (separate from `DISRUPTED_STATUSES`) and `_STATUS_MAP` (mapping `not_started` and `not started`). In `extract_delay_outcomes()`, `not_started` rows (`1,340` rows) are routed to their own `not_started` bucket (`notStartedRowCount: 1,340`), separate from `nonCompletedRowCount: 29,148` (`cancelled` `11,148`, `partially_cancelled` `8,634`, `incomplete` `7,665`, `diverted` `1,701`) and `completed` (`438,903`). In `evaluate_connection_pair()`, pairs touching a `not_started` train receive `outcome = "NOT_STARTED_EXCLUDED"` (`notStartedExcludedCount`), never `SUCCESSFUL`, `MISSED`, or `DISRUPTED_EXCLUDED`.

### 10.3 Forensic root cause of the `≈ −1,440 min` arrival-delay anomaly

Direct stop-sequence inspection corrected the initial Phase 6D.3 hypothesis: the defect is **not** an early `actual_arrival` — it is **`scheduled_arrival` being stamped 1 calendar day too late (+24 h)** whenever a scheduled halt crosses midnight (`23:xx → 00:xx`), because the upstream crawler attaches the departure's calendar date (`day + 1`) to the `23:xx` arrival.

**Illustrative stop sequence (`2026-10-28.parquet`, train `11126`, `start_date=2026-10-27`):**
- `seq=6 MINA`: `sched_arr 10-27 22:45`, `sched_dep 10-27 22:47`, `arr_delay +18m`
- `seq=7 GUNA`: **`sched_arr 10-28 23:55`** *(+24 h late)*, `act_arr 10-28 00:03`, `arr_delay −1,432m` | `sched_dep 10-28 00:05`, `act_dep 10-28 00:18`, `dep_delay +13m`
- `seq=8 RTA`: `sched_arr 10-28 00:32`, `sched_dep 10-28 00:34`, `arr_delay +20m`

**Quantitative proof across all 469,391 clean rows:**
- `scheduled_departure < scheduled_arrival` matches **129 rows** (`56` trains, `46` stations; `123` `completed`, `4` `partially_cancelled`, `1` `incomplete`, `1` `cancelled`).
- **129 / 129** have `scheduled_arrival` in hour **23 IST** and **129 / 129** have `scheduled_departure` in hour **00 IST**.
- `96` of the 129 have a non-null `actual_arrival` (all `arrival_reported=True`, `arrival_delay_min` in **`[−1,456, −881]`**); `33` have `actual_arrival = null`.
- **0** rows have `arrival_delay_min <= −360` *without* `scheduled_departure < scheduled_arrival`. The minimum non-inverted arrival delay is **`−162 min`** (Konkan Railway monsoon timetable slack on `2026-10-28`).
- **0** departure anomalies exist on the 129 rows (`departure_delay_min` is strictly in `[0, 559]`).
- **In the 12-station FogMode catalog:** `2` rows are affected — both train **`64019` at `NDLS`** (`2026-10-28` `−1,413m`, `2026-12-06` `−1,411m`, scheduled `23:50 → 00:10`).

**Rule change (raw values preserved — NO automatic `±1,440` shift):**
- Added separate `arrival_anomalies` / `has_arrival_anomaly` and `departure_anomalies` / `has_departure_anomaly` flags in `ingest.py` (`scheduled_arrival_after_departure`, `extreme_early_arrival <= −360m`, `extreme_early_departure <= −360m`).
- Raw `scheduled_*`, `actual_*`, and `*_delay_min` values are never altered.
- `extract_delay_outcomes()` isolates flagged rows into separate `arrival_anomalous_completed` (`123` rows) and `departure_anomalous_completed` (`0` rows) buckets while preserving the valid `departure` observation on affected stops.
- `evaluate_connection_pair()` screens `inbound.has_arrival_anomaly` (`inbound_arrival_anomaly`) and `outbound.has_departure_anomaly` (`outbound_departure_anomaly`) independently under `outcome = "ANOMALY_EXCLUDED"` (`anomalyExcludedCount`).

**Before vs. after hardening (reported, completed, minutes):**

| Cohort | Before (6D.3) | After (6D.3.1) | Change |
| --- | --- | --- | --- |
| National arrival (`n`) | 289,689 | **290,329** | +640 (+732 from 1-letter stations, −92 anomalous reported) |
| National arrival mean / std / p50 / min | `37.14 / 76.17 / 15.0 / −1,456.0` | **`37.68 / 72.06 / 16.0 / −162.0`** | `+0.54` mean, `−4.11` std, `+1.0` p50 |
| National departure (`n`) | 289,978 | **290,656** | +678 (0 departure anomalies) |
| National departure mean / std / p50 / min | `38.68 / 69.64 / 16.0 / −118.0` | **`38.73 / 69.81 / 16.0 / −118.0`** | `+0.05` mean, `+0.17` std |
| `NDLS` arrival (`n` / mean / std / min) | `464 / 50.61 / 144.93 / −1,413.0` | **`462 / 56.94 / 108.60 / −33.0`** | `+6.33` mean, `−36.33` std |
| Train `15508` mean / min | `−122.85 / −1,428.0` (`n=33`) | **`+7.43 / −20.0`** (`n=30`) | Artifact removed |
| Train `54047` mean / min | `−121.96 / −1,406.0` (`n=25`) | **`+48.95 / +14.0`** (`n=22`) | Artifact removed |
| Train `22958` mean / min | `−86.28 / −1,428.0` (`n=47`) | **`+5.00 / −21.0`** (`n=44`) | Artifact removed |

### 10.4 Connection-outcome sensitivity analysis

Recalculated across the 12 FogMode catalog stations (`0 < gap <= 720 min`, no missing outcomes inferred) and compared against the Phase 6D.3 baseline (`8.00%` missed rate):

| Mode | Rule | Evaluated | Successful | Missed | Missed % | Δ vs 8.00% | Disrupted | Not Started | Anomaly | Other |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **A. Original (6D.3)** | Completed, reported=True, unscreened | 156,008 | 143,525 | 12,483 | 8.00% | 0.00 pp | 8,899 | 0 | 0 | 5,318 |
| **B0. Incl. estimated** | Completed, allows `reported=False`, unscreened | 156,008 | 143,525 | 12,483 | 8.00% | 0.00 pp | 8,899 | 0 | 0 | 5,318 |
| **B. Strict reported** | Completed, strictly `reported=True`, unscreened | 156,008 | 143,525 | 12,483 | 8.00% | 0.00 pp | 8,899 | 0 | 0 | 5,318 |
| **C. Anomaly-screened (6D.3.1 default)** | Mode B + arrival/departure anomaly screening | 156,008 | 143,525 | 12,483 | 8.00% | 0.00 pp | 8,899 | 0 | 0 | 5,318 |
| **D. No ambiguous repeated stops** | Mode C + excludes all repeated `(train, start_date, station)` visits | 156,008 | 143,525 | 12,483 | 8.00% | 0.00 pp | 8,899 | 0 | 0 | 5,318 |
| **D2. Strictest (`run_quality == 1.0`)** | Mode D + both trains `run_quality == 1.0` | 40,609 | 37,498 | 3,111 | 7.66% | −0.34 pp | 37 | 0 | 0 | 0 |

**Why Modes A–D are identical (`156,008` / `8.00%`) on this 3-day sample:**
- Zero estimated completed observations (`reported=False` with non-null actual), zero `not_started` overlaps, and zero repeated-station-in-run stops occurred inside the 12 catalog stations' candidate pairs.
- The 2 anomalous catalog-station rows (`64019` at `NDLS`) had corrupted `scheduled_arrival` = `2026-10-28T23:50` and `2026-12-06T23:50` at the end of isolated, non-adjacent sample files, so no next-morning departures (`2026-10-29` / `2026-12-07`) were present to pair against. On a **contiguous** multi-week dataset, Mode C screening will actively block those spurious next-day pairs.
- Requiring `run_quality == 1.0` (Mode D2) drops `74%` of evaluated pairs (most long-distance trains have at least one unrecorded minor halt elsewhere along their route) yet moves the missed rate by only `−0.34 pp` (`8.00% → 7.66%`).

### 10.5 Unambiguous margin & duration summary keys

Replaced delay-oriented rate keys (`onTimeOrEarlyRate`, `delayedGt15Rate`, `delayedGt60Rate`) on non-delay distributions in `tools/historical_validation/metrics.py`:

- **`summarize_margins()` (`actualMarginSummary`):** `negativeMarginRate` (`0.08`, matching `missedRate`), `zeroOrNegativeMarginRate` (`0.0813`), `tightMargin0To15Rate` (`0.019`), `moderateMargin15To45Rate` (`0.039`), `comfortableMarginGt45Rate` (`0.862`). *(Note: `0.08 + 0.019 + 0.039 + 0.862 = 1.000`.)*
- **`summarize_durations()` (`scheduledGapSummary`):** `le15MinRate` (`0.0219`), `le60MinRate` (`0.0999`), `gt60MinRate` (`0.9001`).

### 10.6 Reproducibility & Phase 6D.3.1 verification

- **Manifest SHA-256 verification:** All 3 source Parquet files match `manifest.json` (`MANIFEST HASHES OK: True`).
- **Reproducibility rerun:** `run_pipeline(..., max_pairs=200000)` rerun into a temporary directory (deleted afterward) matched `report.json` identically excluding `generatedAtUtc` (`REPRODUCIBLE: True`, SHA-256 `dc023c8578efd7f24d03ebaf1c9199fa772815d1017c36fc4c1632f6950235eb`).
- **Sensitivity output (gitignored):** `reports/historical_validation/sensitivity_and_breakdown.json`.
- **Checks (Phase 6D.3.1):**
  - `py_compile` on all 5 updated `tools/historical_validation/*.py` modules — **Pass** (exit 0)
  - `pytest -q tests/test_historical_validation.py` — **10 passed** in 0.48s (+4 regression tests)
  - `pytest -q` (full Python 3.12 suite) — **362 passed** in 28.18s
  - `node --test web/tests/helpers.test.js web/tests/api.test.js web/tests/auth.test.js` — **25 passed, 0 failed** (11 suites)
  - `npm.cmd --prefix web run build` — **Pass** (`built in 8.76s`, 2,178 modules)
