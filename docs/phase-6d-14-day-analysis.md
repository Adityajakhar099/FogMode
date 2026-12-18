# FogMode — Phase 6D.4: Contiguous 14-Day Historical Analysis

- **Branch:** `milestone-6/real-world-readiness`
- **Report generated (UTC):** `2026-12-18T10:40:06.069898+00:00`
- **Slice retrieved (UTC):** `2026-12-18T10:03:46.797814+00:00`
- **Phase 6D.4 Verdict:** **`READY FOR BROADER HISTORICAL ANALYSIS`** *(for descriptive/retrospective analysis on a larger approved slice of `2026-10-10_`, subject to two documented scaling recommendations in Section 9: 3-day right boundary for multi-day trains and vectorized/streaming ingestion before the full 67-file run)*
- **Genuine FogMode predictive validation status:** **`BLOCKED`** — `pjay-in/indian-railways-delays` (`2026-10-10_`) is collected post-run and lacks real-time observation/publication timestamps, intermediate live ETA snapshots, visibility/weather observations, and platform numbers.

> **Attribution (CC BY 4.0):** Source: `pjay-in/indian-railways-delays` (config `2026-10-10_`, NTES/CRIS post-run crawl), https://huggingface.co/datasets/pjay-in/indian-railways-delays, licensed under CC BY 4.0.
>
> **Methodological notice:** Every statistic in this report is a **retrospective, descriptive outcome summary**. No predictive accuracy metric (precision, recall, FPR, FNR, ROC-AUC, Brier score, or calibration) is claimed for FogMode.

---

## 1. Selected 14-Day Window, Boundary Files & Provenance

Checking the Hugging Face dataset tree across all 67 available files (`2026-10-10` → `2026-12-17`) confirmed only two missing dates in the entire dataset: `2026-10-26` and `2026-10-27`.

- **Analysis window (14 consecutive days):** **`2026-11-09` (Mon) → `2026-11-22` (Sun)** — two complete ISO weeks (10 weekdays + 4 weekend days), zero missing dates, 12 days clear of the October gap, and 25 days before the December 17 tail.
- **Boundary-only adjacent files (2 files):** **`2026-11-08` (Sun)** and **`2026-11-23` (Mon)** — used solely for cross-midnight transfer matching and multi-day run continuity; **excluded** from all 14-day analysis-window totals.
- **Storage check (pre-download):** `25,258,422` bytes (`25.26 MB`) across 16 files = **`1,578,651 B/day`** (`−0.9%` vs. documented `1,592,791 B/day`), within approved budget.
- **Preservation of 3-day sample:** Stored separately under gitignored `data/historical/2026-10-10_14d/` (reusing `2026-11-18.parquet` verbatim). The original 3-day sample (`data/historical/2026-10-10_/`) and its `manifest.json` remain untouched.

| File | Role | Day | Bytes | Rows Read | SHA-256 |
| --- | --- | --- | ---: | ---: | --- |
| `2026-11-08.parquet` | Boundary-only | Sun | 1,562,960 | 156,390 | `9705c3f02749875cfbb6ec8854a397375332faaa22cf354ac007bb21ba424244` |
| `2026-11-09.parquet` | Analysis | Mon | 1,597,634 | 159,904 | `9ccf9d0e9630edc6ff5e6eb35aeac28cf9e400e59ab53f650b048c4419aa60fe` |
| `2026-11-10.parquet` | Analysis | Tue | 1,587,431 | 160,580 | `ba535cf85218ca656865a6408f8bdb998c1d572db33735f272feb615d1d2fc97` |
| `2026-11-11.parquet` | Analysis | Wed | 1,542,160 | 155,244 | `5df65c6326889e443c34b04b33132ce048e1bf381d3a657e35717ad829ecface` |
| `2026-11-12.parquet` | Analysis | Thu | 1,593,601 | 158,703 | `1eeed47b16b734f4673b101b69117b5e600248691e937c13f1c50dd47d48908a` |
| `2026-11-13.parquet` | Analysis | Fri | 1,611,427 | 160,888 | `f4a2f1ad5b38f25be786da4ff18efda41406a788184dc3dd50d67f9e82dcca7d` |
| `2026-11-14.parquet` | Analysis | Sat | 1,593,793 | 159,142 | `4e063d306862b91eefcc33eebec1f203bc6a45e38237ce882bad9878b178ee2f` |
| `2026-11-15.parquet` | Analysis | Sun | 1,550,022 | 154,901 | `53afb38a4b7ade6d67e36360bcdcead456778c96c0ae451df553dfc605888878` |
| `2026-11-16.parquet` | Analysis | Mon | 1,582,690 | 158,099 | `4d9237ca66b8a0d59083756a32a68f5dca74b2ddb9a7433a2faf5f23dc673b10` |
| `2026-11-17.parquet` | Analysis | Tue | 1,578,298 | 158,812 | `59d912a6b65a243c28f41c085477163bd7cf3ab55d2d8304eb521d03e8e700b2` |
| `2026-11-18.parquet` | Analysis *(shared w/ 3-day)* | Wed | 1,569,053 | 158,803 | `64381baf85fd636bb43a98a438b66d26c015848bbb1effa32925513f0a4c64f4` |
| `2026-11-19.parquet` | Analysis | Thu | 1,576,432 | 158,462 | `51a7b1a63e1eb33934a199184be894d278b480c1e776359d9097f1cf1c935863` |
| `2026-11-20.parquet` | Analysis | Fri | 1,560,745 | 156,414 | `7005606bf8a3f00b82b8dae316527ee4c13010091b35de4b8de867ddcd121c8b` |
| `2026-11-21.parquet` | Analysis | Sat | 1,607,448 | 161,311 | `12f9f4a16b5d2254e8e5606511387f10f5faf6d078bdc08d449a63723ccce997` |
| `2026-11-22.parquet` | Analysis | Sun | 1,559,043 | 153,546 | `043e8ab2045126af8f1bbdc46b1d5aee87c72e777ed1bfea83fdeed01e86783b` |
| `2026-11-23.parquet` | Boundary-only | Mon | 1,585,685 | 158,268 | `944cf818e6ce6db60eff186566ac0c18c9b978870d32aed6393e40469af79184` |
| **Total** | **14 analysis + 2 boundary** | — | **25,258,422** | **2,529,467** | **16/16 verified (`manifestVerified: true`)** |

---

## 2. Hardened Ingestion & Anomaly Screening (All 16 Files)

| Metric | Value | Notes |
| --- | ---: | --- |
| Total rows read / file errors | 2,529,467 / 0 | All 16 files passed `validate_arrow_schema` (strict IST `+05:30`) |
| Clean rows retained | 2,529,415 | 99.998% retained |
| Excluded rows | 52 | **All 52** `non_monotonic_stop_times` (0.002%) |
| Duplicates `(train_number, start_date, seq)` | **0** | Zero within-file or cross-file duplicates across all 16 contiguous days |
| Invalid station codes / train numbers / delay mismatches / TZ errors | **0** | 1-letter uppercase IR codes cleanly retained |
| Distinct trains | 10,766 | Zero-padded strings preserved |
| Repeated station in same run | 568 | Loop/reversal stops |
| Catalog station matching (`src/data/stations.json`) | **12 / 12** | `8,598` extra dataset stations |
| `start_date` range | `2026-11-05` → `2026-11-23` | `file_date − start_date` lag: `0d` `1,643,511`, `1d` `663,967`, `2d` `194,282`, `3d` `27,655` |

### Run-status distribution (all 16 files, `2,529,415` clean rows)

| Status | Rows | Share |
| --- | ---: | ---: |
| `completed` | 2,405,845 | 95.11% |
| `partially_cancelled` | 41,690 | 1.65% |
| `incomplete` | 40,011 | 1.58% |
| `cancelled` | 28,775 | 1.14% |
| `diverted` | 7,357 | 0.29% |
| `not_started` | 5,737 | 0.23% |

### Anomaly flags (all 16 files, raw values preserved — NO `±1,440` shift)

- `arrival_scheduled_after_departure`: **`710`** (`527` with non-null `actual_arrival`, `183` null)
- `arrival_extreme_early` (`<= −360 min`): **`531`** (`4` standalone without `sched_dep < sched_arr`)
- `arrival_any_anomaly`: **`714`** (`600` on completed runs inside the 14-day window)
- `departure_extreme_early` (`<= −360 min`): **`4`** (all `4` on completed runs inside the 14-day window)

### Observation counts (all 16 files)

- Arrival: `1,641,409` reported, `755` estimated, `887,251` null actual (`18` `reported_but_null_actual`).
- Departure: `1,642,960` reported, `775` estimated, `885,680` null actual (`6` `reported_but_null_actual`).

---

## 3. Windowed Train-Delay Analysis (`2026-11-09` → `2026-11-22`)

Filtered strictly to IST `service_date ∈ [2026-11-09, 2026-11-22]` (`completed` runs only; anomalous rows excluded without modifying raw values; estimated rows kept separate). Mean 95% CIs are **cluster-robust by `(train_number, start_date)` train-run** so correlated stops on the same train are not treated as independent.

| Cohort | Count | Mean (min) | Train-Run Cluster 95% CI | Std | Min | p10 | p25 | p50 | p75 | p90 | p95 | Max | `<=0m` | `>15m` | `>60m` |
| --- | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Arrival — Reported** | 1,393,950 | 39.27 | `[38.68, 39.86]` (`112,407` runs) | 78.19 | −120 | 0 | 5 | 16 | 41 | 98 | 161 | 2,863 | 11.29% | 50.65% | 17.20% |
| Arrival — Estimated | 548 | 130.51 | — | 93.66 | 50 | 75 | 90 | 109 | 130.25 | 169.3 | 322.65 | 873 | 0.00% | 100.00% | 98.54% |
| **Departure — Reported** | 1,394,629 | 40.24 | `[39.67, 40.81]` (`112,156` runs) | 75.52 | −44 | 1 | 5 | 17 | 42 | 98 | 160 | 2,611 | 8.08% | 52.06% | 17.35% |
| Departure — Estimated | 569 | 128.98 | — | 92.31 | 49 | 74 | 89 | 106 | 129 | 167.2 | 314.2 | 872 | 0.00% | 100.00% | 98.24% |

- Additional window exclusions (completed runs): `598,440` missing actual arrivals, `600` anomalous arrivals; `597,979` missing actual departures, `4` anomalous departures.
- Note that `min = −120 min` for reported arrivals (compared to `−162 min` on `2026-10-28`) reflects the Konkan Railway post-monsoon timetable transition starting November 1.

---

## 4. Connecting-Train Outcome Analysis (`2026-11-09` → `2026-11-22`)

Evaluated across the 12 FogMode catalog stations (`0 < scheduled_gap <= 720 min`) using `evaluate_connection_pair(screen_anomalies=True, require_reported=True)`, filtered strictly to IST `transfer_date = DATE(scheduled_arrival) ∈ [2026-11-09, 2026-11-22]`.

| Metric | Count | Share |
| --- | ---: | ---: |
| Total candidate pairs (all 16 files) | 1,857,514 | — |
| — Boundary-only pairs excluded (`transfer_date` `11-08` or `11-23`) | 191,895 | — |
| **Window candidate pairs (`11-09..11-22`)** | **1,665,619** | **100.00%** |
| **Primary evaluated pairs** | **1,547,130** | **92.89%** of window pairs |
| — Cross-midnight primary pairs *(of which `18,244` depart on `11-23`)* | 386,138 | 24.96% of primary pairs |
| — **Successful (`actual_margin >= 0`)** | **1,424,106** | **92.048%** of primary pairs |
| — **Missed (`actual_margin < 0`)** | **123,024** | **7.952%** of primary pairs |
| Excluded pairs (total) | 118,489 | 7.11% of window pairs |
| — Disrupted (`DISRUPTED_EXCLUDED`) | 79,666 | 4.78% |
| — Not started (`NOT_STARTED_EXCLUDED`) | 1,833 | 0.11% (`954` in / `879` out) |
| — Anomaly (`ANOMALY_EXCLUDED`) | 116 | 0.01% (all `inbound_arrival_anomaly`) |
| — Other (missing actual timestamp) | 36,874 | 2.21% (`14,394` in / `22,480` out) |

- **Exact disrupted breakdown:** `outbound_partially_cancelled` `16,138`, `inbound_partially_cancelled` `15,431`, `inbound_diverted` `13,159`, `outbound_diverted` `13,078`, `outbound_cancelled` `6,059`, `inbound_incomplete` `5,315`, `outbound_incomplete` `5,289`, `inbound_cancelled` `5,197`.
- **Arrival-anomaly screen actively prevented bogus successes:** All `116` `ANOMALY_EXCLUDED` pairs came from weekly special train **`04610` at `LKO`** (`60` on `2026-11-13` Fri, `56` on `2026-11-20` Fri). Unscreened, **`115` of those 116 would have been falsely counted as `SUCCESSFUL`** (`1` excluded) because its `+24 h`-shifted `scheduled_arrival` made it appear a day early.
- **Sensitivity (14-day window):**
  - Hardened default: `1,547,130` eval / `123,024` missed = **`7.952%`**
  - Unscreened anomalies: `1,547,245` eval / `123,024` missed = **`7.951%`** (`−0.001 pp`)
  - Including estimated actuals: `1,547,130` eval / `123,024` missed = **`7.952%`** (`0.000 pp`)
  - Excluding repeated-station visits: `1,547,130` eval / `123,024` missed = **`7.952%`** (`0.000 pp`)
- **Transfer margins (`summarize_margins`, minutes):** mean `337.70`, std `267.68`, p10 `20.0`, p25 `146.0`, p50 `339.0`, p75 `531.0`, p90 `657.0`, min `−1,825.0`, max `3,189.0`; `negativeMarginRate` `0.0795`, `zeroOrNegativeMarginRate` `0.0805`, `tightMargin0To15Rate` `0.0157`, `moderateMargin15To45Rate` `0.0328`, `comfortableMarginGt45Rate` `0.8720`.
- **Scheduled gaps (`summarize_durations`, minutes):** mean `361.53`, std `208.36`, p10 `72.0`, p50 `362.0`, p90 `650.0`; `le15MinRate` `0.0186`, `le60MinRate` `0.0848`, `gt60MinRate` `0.9152`.
- **Schedule-only baseline (`planned gap < mct`):** flagged `31,805` pairs (`18,536` missed = `58.28%`), leaving **`104,488` of `123,024` (`84.93%`)** realized misses unflagged (captures `15.07%`).

---

## 5. Stratifications

### 5.1 By planned transfer margin (`scheduled_gap − mct_min`)

| Planned Buffer | Successful | Missed | Total | Missed % (14d) | Missed % (3d) |
| --- | ---: | ---: | ---: | ---: | ---: |
| `below_mct (<0m)` | 13,269 | 18,536 | 31,805 | 58.28% | 60.17% |
| `tight (0–15m)` | 24,113 | 17,048 | 41,161 | 41.42% | 41.81% |
| `moderate (15–45m)` | 48,476 | 19,754 | 68,230 | 28.95% | 26.71% |
| `comfortable (>45m)` | 1,338,248 | 67,686 | 1,405,934 | 4.81% | 4.30% |
| **Total** | **1,424,106** | **123,024** | **1,547,130** | **7.95%** | **8.00%** |

### 5.2 By station (12 FogMode catalog stations)

| Station | Primary Pairs | Missed | Missed % (14d) | Missed % (3d) | Share of All Misses | Arr Mean (m) | Arr p50 (m) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `ANVT` | 6,911 | 1,009 | 14.60% | 17.89% | 0.82% | 111.62 | 40.0 |
| `DDU` | 201,317 | 21,645 | 10.75% | 8.76% | 17.59% | 96.73 | 29.0 |
| `BSB` | 116,476 | 10,622 | 9.12% | 8.43% | 8.63% | 82.32 | 29.0 |
| `NDLS` | 187,227 | 15,685 | 8.38% | 11.43% | 12.75% | 54.32 | 20.0 |
| `PNBE` | 134,060 | 10,598 | 7.91% | 7.04% | 8.61% | 74.79 | 39.0 |
| `TDL` | 73,070 | 5,612 | 7.68% | 7.63% | 4.56% | 74.56 | 29.0 |
| `GZB` | 247,887 | 18,529 | 7.47% | 8.21% | 15.06% | 69.46 | 31.0 |
| `ALJN` | 57,449 | 4,232 | 7.37% | 8.46% | 3.44% | 81.06 | 41.0 |
| `LKO` | 98,770 | 7,061 | 7.15% | 7.32% | 5.74% | 65.47 | 30.0 |
| `PRYJ` | 104,653 | 7,437 | 7.11% | 7.19% | 6.05% | 68.70 | 27.0 |
| `CNB` | 271,251 | 18,170 | 6.70% | 6.56% | 14.77% | 59.07 | 28.0 |
| `ETW` | 48,059 | 2,424 | 5.04% | 5.72% | 1.97% | 51.70 | 27.0 |

### 5.3 By date (`2026-11-09` → `2026-11-22`)

| Date | Day | Primary Pairs | Missed | Missed % | Cross-Mid | Anom Excl | Nat'l Arr Mean (m) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `2026-11-09` | Mon | 114,243 | 7,631 | 6.680% | 28,474 | 0 | 32.79 |
| `2026-11-10` | Tue | 102,856 | 6,895 | 6.704% | 24,573 | 0 | 32.26 |
| `2026-11-11` | Wed | 110,334 | 10,381 | 9.409% | 28,831 | 0 | 38.45 |
| `2026-11-12` | Thu | 118,156 | 10,421 | 8.820% | 30,578 | 0 | 42.76 |
| `2026-11-13` | Fri | 123,105 | 11,408 | 9.267% | 30,948 | 60 | 41.82 |
| `2026-11-14` | Sat | 117,976 | 10,188 | 8.636% | 29,306 | 0 | 40.60 |
| `2026-11-15` | Sun | 111,084 | 7,607 | 6.848% | 28,042 | 0 | 36.73 |
| `2026-11-16` | Mon | 113,716 | 7,692 | 6.764% | 28,641 | 0 | 36.53 |
| `2026-11-17` | Tue | 111,027 | 8,145 | 7.336% | 27,994 | 0 | 36.30 |
| `2026-11-18` | Wed | 108,746 | 8,568 | 7.879% | 27,525 | 0 | 39.85 |
| `2026-11-19` | Thu | 108,100 | 8,277 | 7.657% | 27,810 | 0 | 41.69 |
| `2026-11-20` | Fri | 112,522 | 9,592 | 8.525% | 28,456 | 56 | 45.77 |
| `2026-11-21` | Sat | 108,234 | 9,666 | 8.931% | 26,716 | 0 | 43.42 |
| `2026-11-22`* | Sun | 87,031 | 6,553 | 7.530% | 18,244 | 0 | 41.00 |

*\*`2026-11-22` shows a `~20%` drop in primary pairs (`87,031` vs. `108k–123k`) because multi-day trains running through `Nov 22–23` that terminate on `Nov 24–25` live in files beyond the single `2026-11-23` right boundary (`file_date − start_date` reaches `3` days). On the uncensored **interior 12 days (`Nov 09–20`)**, the missed rate is **`7.901%`** (`106,805 / 1,351,865`, 95% CI `[7.242%, 8.559%]`) — only `−0.051 pp` lower.*

### 5.4 By run quality (`min(inbound.run_quality, outbound.run_quality)`)

| `min(run_quality)` Bucket | Primary Pairs | Share of Primary | Missed | Missed % |
| --- | ---: | ---: | ---: | ---: |
| `1.00 (complete)` | 429,439 | 27.76% | 34,679 | 8.08% |
| `0.90–0.99` | 567,242 | 36.66% | 44,446 | 7.84% |
| `0.75–0.89` | 283,272 | 18.31% | 23,132 | 8.17% |
| `0.50–0.74` | 207,183 | 13.39% | 15,752 | 7.60% |
| `<0.50` | 59,994 | 3.88% | 5,015 | 8.36% |

The missed rate is remarkably flat (`7.60%–8.36%`) across all five run-quality tiers, showing no severe selection bias from trains that merely omit minor unrecorded halts elsewhere on their route.

### 5.5 By train (key corridor trains & highest-missed inbound trains)

**Key FogMode corridor trains (as inbound):** `12004` (`0.36%`, `16/4,472`), `12424` (`2.01%`, `64/3,181`), `12418` (`2.73%`, `104/3,807`), `12302` (`5.98%`, `166/2,778`), `12802` (`6.11%`, `115/1,883`), `12310` (`6.28%`, `268/4,266`), `22438` (`6.87%`, `60/873`), `64019` (`0` evaluated).

**Top 10 inbound trains by missed count** (out of `1,556` distinct inbound trains):

| Train | Eval | Missed | Missed % | Share of All Misses |
| --- | ---: | ---: | ---: | ---: |
| `04051` | 2,693 | 2,559 | 95.02% | 2.08% |
| `04053` | 2,727 | 2,501 | 91.71% | 2.03% |
| `02563` | 2,683 | 1,596 | 59.49% | 1.30% |
| `04089` | 1,773 | 1,579 | 89.06% | 1.28% |
| `02569` | 2,601 | 1,374 | 52.83% | 1.12% |
| `15658` | 7,349 | 1,334 | 18.15% | 1.08% |
| `04071` | 5,653 | 1,311 | 23.19% | 1.07% |
| `04095` | 4,745 | 1,285 | 27.08% | 1.04% |
| `04409` | 1,757 | 1,095 | 62.32% | 0.89% |
| `04097` | 1,149 | 944 | 82.16% | 0.77% |

> **Domain insight:** **9 of the top 10** inbound trains by missed count — and **all 10 of the top 10** by missed rate among `n >= 200` (`04051` `95.02%`, `09072` `94.87%`, `01046` `93.87%`, `04053` `91.71%`, `04089` `89.06%`, `01123` `88.76%`, `04097` `82.16%`, `07316` `77.62%`, `01912` `75.54%`, `04132` `75.00%`) — are **`0xxxx` zero-padded special/clone trains** (reflecting mid-November post-festival peak congestion). Preserving leading zeros directly exposes this structural gap vs. regular express/Rajdhani trains.

---

## 6. Daily Variability & Cluster-Robust Uncertainty

Treating the `1,547,130` pairs as independent would yield a misleading naive binomial SE of **`0.0218%`**. Using cluster-robust ratio estimators accounts for correlation within train-runs and calendar days:

| Clustering Level | Clusters | SE (%) | Design Effect (DEFF) | Multiplier | 95% CI (%) |
| --- | ---: | ---: | ---: | ---: | --- |
| *Naive binomial (invalid — ignores correlation)* | *1,547,130* | *0.0218%* | *1.00* | *1.96* | *[7.909, 7.995]* |
| Outbound train-run `(train, start_date)` | 11,358 | 0.0443% | 4.14 | 1.96 | `[7.865, 8.039]` |
| Inbound train-run `(train, start_date)` | 11,231 | 0.1734% | 63.55 | 1.96 | `[7.612, 8.292]` |
| **Calendar day (14 days, primary)** | **14** | **0.2703%** | **154.48** | **2.1604** (`t_13`) | **`[7.368, 8.536]`** |
| Calendar day (interior 12 days, `Nov 09–20`) | 12 | 0.2991% | 166.17 | 2.2010 (`t_11`) | `[7.242, 8.559]` |

- **Unweighted 14-day distribution:** mean `7.927%`, SD `0.993%`, min `6.680%` (`Nov 09` Mon), max `9.409%` (`Nov 11` Wed).
- **Weekday vs. weekend:** 10 weekdays mean `7.904%` vs. 4 weekends mean `7.986%` (`+0.082 pp` — negligible).

---

## 7. Comparison With Original Three-Day Sample (Phase 6D.3.1)

| Metric | 3-Day Isolated (`10-28, 11-18, 12-06`) | 14-Day Contiguous (`11-09..11-22`) | Notes |
| --- | ---: | ---: | --- |
| Reported arrival mean / p50 (min) | `37.68 / 16.0` (`n=290,329`) | **`39.27 / 16.0`** (`n=1,393,950`) | Mid-Nov festival peak slightly higher |
| Reported departure mean / p50 (min) | `38.73 / 16.0` (`n=290,656`) | **`40.24 / 17.0`** (`n=1,394,629`) | Consistent +1.5m mean |
| Primary evaluated pairs | 156,008 (~52k/day) | **1,547,130 (~111k/day)** | **~2.1×** pairs/day once multi-day & cross-midnight links are contiguous |
| Primary coverage rate | 91.65% | **92.89%** | +1.24 pp |
| **Missed-connection rate** | **8.000%** | **7.952%** | **−0.048 pp** (well inside 95% CI `[7.368%, 8.536%]`) |
| `not_started` excluded pairs | 0 | **1,833** | Active on contiguous window |
| `ANOMALY_EXCLUDED` pairs | 0 | **116** | `04610` at `LKO` (115 false successes blocked) |
| Schedule-only capture of misses | 18.29% | **15.07%** | 84.93% of misses have planned gap `>= MCT` |

---

## 8. Dominance Checks

The 14-day missed-connection rate is **not** dominated by any single train, run, date, or station:

- **Trains (`1,556` inbound):** Top 1 (`04051`) = **`2.08%`** of all misses; top 5 = **`7.81%`**; top 10 = **`12.66%`**. Top 5 *single train-runs* = **`1.90%`** (largest: `04051` starting `2026-11-12`, `510/511` missed).
- **Stations (`12`):** Top 1 (`DDU`) = **`17.59%`** of misses; top 3 (`DDU`, `GZB`, `CNB`) = **`47.42%`** (broadly proportional to traffic volume). Leave-one-station-out missed-rate range: **`[7.533%, 8.218%]`**.
- **Dates (`14`):** Leave-one-date-out missed-rate range: **`[7.838%, 8.053%]`** (`±0.11 pp` max shift).

---

## 9. Scaling Notes & Recommendations Before Full 67-File Download

1. **Use a 3-day right boundary (`D+1..D+3`):** Because `file_date − start_date` reaches 3 days for long-distance trains, a 1-day right boundary caused a `~20%` pair-count drop on `2026-11-22`. Adding 2 extra trailing boundary days eliminates this cleanly.
2. **Vectorize `inspect_and_load()` for multi-million-row runs:** Materializing 2.5M rows as per-row Python dicts caused heavy RAM paging on Windows. For Phase 6D.4, the full-network scan was executed via vectorized `pyarrow.compute` (`75s` for 2.53M rows, matching all Phase 6D.3.1 validation/anomaly rules) while passing all `30,589` catalog-station rows through the exact `inspect_and_load()` and `evaluate_connection_pair()` functions (`~8 min` for `1.86M` candidate pairs with `bisect_right`). Before running the full 67-file (`10.85M`-row) dataset, promote vectorized ingestion and batch pair evaluation into `tools/historical_validation/`.

---

## 10. Verification & Artifacts

- **Machine-readable output (gitignored):** `reports/historical_validation/fourteen_day_report.json` (content SHA-256 excluding `generatedAtUtc`: `710abba68846c0f75e78ef93fe2089f480ef4d2e378957a92e2f014b36701fac`).
- **Downloaded data (gitignored):** `data/historical/2026-10-10_14d/` (16 Parquet files + `manifest.json`). Original `data/historical/2026-10-10_/` preserved untouched.
- **No production or test code modified** (`src/`, `web/`, `template.yaml`, `tools/`, and `tests/` unchanged from Phase 6D.3.1).
- **Test & build suite:**
  - `.\.venv\Scripts\python.exe -m pytest -q` — **362 passed** in 26.14s
  - `node --test web/tests/helpers.test.js web/tests/api.test.js web/tests/auth.test.js` — **25 passed, 0 failed** (11 suites)
  - `npm.cmd --prefix web run build` — **Pass** (`built in 14.03s`, 2,178 modules)
