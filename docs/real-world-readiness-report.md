# FogMode — Real-World Readiness Report & Capability Matrix

- **Branch:** `milestone-6/real-world-readiness`
- **Risk-engine status:** `fogmode-risk-3.6.0` adds an **optional, bounded Empirical-Bayes historical prior blend** (`blend_historical_prior`, capped at `MAX_HISTORICAL_PRIOR_WEIGHT = 0.30`, non-shrinking law-of-total-variance `sigma`, disabled when fresh & imminent or on `sim` trips), statistically evaluated on untouched `val`/`test` splits below. Core fog presets, drift weights, state thresholds, and recovery caps remain uncalibrated heuristics (`is_calibrated_probability = False`).
- **AWS deployment status:** **NOT YET DEPLOYED.** Automation, Cognito, DynamoDB `UserIdIndex`, prospective snapshots, and CloudWatch alarms/dashboard are not active in AWS until deployed and verified.

---

## 1. Capability Matrix

Statuses used strictly:
1. `Fully implemented and tested`
2. `Implemented but not live-verified`
3. `Partially implemented`
4. `Dependent on external API credentials`
5. `Not implemented`
6. `Blocked by unavailable data`

| Capability | Status | Data Kind | Notes / Blocker |
| --- | --- | --- | --- |
| Historical Parquet ingestion & IST schema validation (`tools/historical_validation/`) | **Fully implemented and tested** | `HISTORICAL` | Verified against 16 real Parquet files (2,529,467 rows) with SHA-256 checks. |
| Leakage-free chronological run-level splits & delay baselines (`baselines.py`) | **Fully implemented and tested** | `HISTORICAL` | Descriptive, uncalibrated (`isCalibrated=False`); train-run leakage verified `0`. |
| Statistical calibration of `P(miss)` risk model | **Blocked by unavailable data** | `UNAVAILABLE` | Post-run dataset lacks observation timestamps, intermediate live ETAs, concurrent visibility, and platform numbers. |
| Heuristic connection-risk engine (`fogmode_risk.py`) | **Fully implemented and tested** | `SIMULATED` / `LIVE` | Explicit `SAFE`/`WATCH`/`AT_RISK`/`CRITICAL`/`DISRUPTED`/`UNKNOWN`, stale bounds, conflict/oscillation detection, correlation variance. |
| RailRadar live status, schedules & trains-between (`railradar.py`) | **Dependent on external API credentials** | `LIVE` | Requires `RAILRADAR_API_KEY` (env or SSM `/fogmode/railradar_api_key`). Tested with mocks; skipped in live run. |
| RailRadar free-text train-name search | **Partially implemented** | `LIVE` | Number-based lookup (`/railradar/train/{number}`) and route-between exist; free-text search endpoint not yet verified against live RailRadar plan. |
| Open-Meteo route-specific 6h IST visibility (`weather.py`) | **Fully implemented and tested** | `LIVE` (forecast) | Live-verified on `CNB` (`7/7` hours matched, `1,125 ms`, `isPartial: False`). |
| Passenger guided workflow (stations, trains, date, times, pace, email) | **Implemented but not live-verified** | `LIVE` / `SIMULATED` | Journey Date (IST) picker, provenance/freshness bar (`LIVE`/`STALE`/`SIMULATED`/`UNAVAILABLE`), validation, and 401 handling implemented. |
| Multi-leg journey tracking (2–4 legs / 1–3 transfers) | **Implemented but not live-verified** | `LIVE` / `SIMULATED` | Independent per-transfer risk, worst-transfer heuristic overall, and non-mutating `priorTransferAffected` downstream banner. |
| Backup train recommendations (RailRadar + DynamoDB, no demo CSV in live) | **Implemented but not live-verified** | `LIVE` / `STATIC` / `UNAVAILABLE` | `allow_demo_fallback=False` suppresses static demo CSV for live trips; returns explicit `UNAVAILABLE` instead. |
| Nearby hotel location discovery & map pins (OSM Overpass) | **Implemented but not live-verified** | `STATIC` / `LIVE` | Coordinates, distance, phone (`tel:`), website, map markers, and disclaimers implemented. Live Overpass public instance timed out/errored in probe (gracefully returned `UNAVAILABLE`). |
| Live hotel room availability, pricing & booking | **Not implemented** | `UNAVAILABLE` | Legitimate APIs (Amadeus, Booking.com, Expedia) require paid/commercial partner contracts; none added without approval. |
| Live seat availability on Indian Railways trains | **Not implemented** | `UNAVAILABLE` | No verified source integrated; never fabricated or claimed. |
| Inter-station (cross-station) transfer intelligence | **Not implemented** | `UNAVAILABLE` | Intentionally on hold; same-station MCT only. |
| Platform-change detection & R8 alerts | **Implemented but not live-verified** | `LIVE` / `SIMULATED` | Baseline strictly from first valid live/simulated observation; simulated labeled explicitly. Live RailRadar `halt.platform` presence requires `RAILRADAR_API_KEY` verification. |
| EventBridge → Lambda → DynamoDB → SNS automated pipeline | **Implemented but not live-verified** | `LIVE` / `SIMULATED` | Tested end-to-end with mocks; requires `sam deploy` + confirmed `AlertEmail` + live verification. |
| Bounded HTTP retry & exponential backoff (`http_retry.py`) | **Fully implemented and tested** | N/A | Retries transient `429`/`5xx`/`URLError`/`TimeoutError` once (`0.2s` backoff, capped `1.5s`); never retries `400`/`401`/`403`/`404`. |
| Prospective prediction snapshots (`prospective.py`) | **Implemented but not live-verified** | `LIVE` / `SIMULATED` | Immutable conditional `PutItem`, 180-day TTL; live archival begins after AWS deploy. |
| Cognito authentication, ownership isolation & rate limiting | **Implemented but not live-verified** | N/A | Fail-closed JWT/ownership, atomic DDB rate limits, `64 KB` body cap, security headers, cross-user sign-out state clearing. |
| CloudWatch structured logging, EMF metrics, dashboard & 16 alarms | **Implemented but not live-verified** | N/A | Table-level DynamoDB `ReadThrottleEvents`/`WriteThrottleEvents`, quoted-secret redaction, `sam validate` passed. |

---

## 2. Three-Category Validation & Test Report

### Category A — Historical Railway Data Tests (Real Data)
- **Data source:** `pjay-in/indian-railways-delays`, configuration `2026-10-10_` (post-run NTES/CRIS crawl, CC BY 4.0). Local 16-file slice (`data/historical/2026-10-10_14d/`, `2026-11-08` through `2026-11-23`).
- **Data nature:** **Real historical** (post-run, NOT live prediction-time).
- **Automated test:** `tests/test_historical_real_data.py` — SHA-256 checksum & strict IST Arrow schema verified on all **16/16** files; zero train-run leakage verified on run-level chronological split (`train` / `embargo` / `val` / `test` / `excluded_right_censored`).
- **Full 16-file empirical baseline summary (`train` split only, `2026-11-05` to `2026-11-12` `start_date`):**
  - Total rows scanned: **2,529,467**
  - Split counts: `train` **863,358** | `embargo` **319,170** | `val` **470,346** | `test` **634,576** | `excluded_right_censored` **242,017**
  - Train-run leakage conflicts across splits: **0** (`no_leakage: true`)
  - Clean reported arrival rows used in `train` baselines: **555,490**
  - Excluded from `train`: `unreported_arrival` 261,635 | `disrupted_status` 43,580 | `not_started` 2,395 | `extreme_early_anomaly` 202 | `missing_delay` 56
  - Unique entities covered: **10,290** trains | **6,451** stations | **151,843** train-station pairs
  - Overall arrival delay: median **15.0 min**, mean **40.07 min**, p75 **40.75 min**, p90 **101.0 min**, on-time (`<= 15 min`) **50.27%** (`HIGH` confidence)
  - Time-of-day (IST):
    - `morning_06_11` (n=171,677): median **14.0 min**, mean **35.02 min**, p90 **83.0 min**, on-time **52.85%**
    - `afternoon_12_17` (n=135,926): median **15.0 min**, mean **40.85 min**, p90 **106.0 min**, on-time **50.88%**
    - `evening_18_23` (n=156,628): median **17.0 min**, mean **41.75 min**, p90 **109.0 min**, on-time **48.03%**
    - `night_00_05` (n=91,259): median **17.0 min**, mean **45.55 min**, p90 **116.0 min**, on-time **48.35%**
- **What remains blocked:** Predictive calibration requires missing prediction-time features (observation timestamps, intermediate in-transit ETAs, concurrent visibility, live platform numbers, and disruption announcement times).
- **Chronological pre-trip delay prior validation (`tools/historical_validation/export_priors.py` → `src/data/historical_priors.json`, `854 KB`, 10,147 trains, 6,006 stations, 5,000 top route-stops):**
  - Fit strictly on `train` split (`2026-11-05`–`2026-11-12`, `0` leakage, `embargo_days=1`, `right_censor_days=2`, shrinkage `k=5.0`).
  - **Held-out `val` (n=297,933):** Zero-delay MAE `38.77 min` (RMSE `80.84`) | Global-median MAE `32.96 min` | Global-mean MAE `39.97 min` | **Hierarchical Empirical-Bayes Prior MAE `23.90 min`** (`-14.86 min` / `-38.3%` vs zero-delay; RMSE `50.56 min`; MedAE `10.48 min`).
  - **Held-out `test` (n=396,048):** Zero-delay MAE `44.27 min` (RMSE `94.78`) | Global-median MAE `38.00 min` | Global-mean MAE `43.82 min` | **Hierarchical Empirical-Bayes Prior MAE `27.33 min`** (`-16.94 min` / `-38.3%` vs zero-delay; RMSE `62.31 min`; MedAE `10.63 min`).
  - **Runtime usage:** Surfaced as read-only `historicalContext` (`dataKind="HISTORICAL"`, `isCalibratedForLivePMiss=False`) in `evaluator/app.py` (normal & `noData` paths), `explainer.py`, and `App.jsx`, **and** explicitly integrated into `fogmode_risk.py` (`fogmode-risk-3.6.0`) via `blend_historical_prior()` when `provider != "sim"` and a live leg is stale (`stale_min > 15`) or far from transfer (`run_left_min > 45`). Only `route_stop`/`train`/`station` priors with `HIGH` (n≥30) or `MEDIUM` (10≤n<30) confidence are eligible. Weight is capped at `maxW = 0.30` (selected on `val` only), and uncertainty uses the law-of-total-variance floor `sqrt(sigma_live^2 + w*(1-w)*(mu_live-mu_h)^2)` so blending never shrinks `sigma`.
  - **In-transit Empirical-Bayes blend evaluation (`tools/historical_validation/eval_blend.py`, `maxW = 0.30` chosen on `val`, evaluated once on untouched `test`):**
    - `val` sweep (n=83,927 lag 3; 46,151 lag 5; 17,912 lag 10): `maxW=0.30` beat or matched `0.15`/`0.50` on Brier & log-loss without the ECE degradation seen at `0.50` (lag 3: MAE `15.313→15.044`, Brier `0.10145→0.09863`; lag 5: MAE `19.902→19.172`, Brier `0.12574→0.11979`; lag 10: MAE `29.022→27.094`, Brier `0.16633→0.15268`).
    - Untouched `test` at `maxW=0.30` (live persistence baseline → blended):

| Upstream lag (stops) | Sample `n` | MAE (min) | RMSE (min) | Brier | Log-loss | ECE | FAR | MAR |
| --- | ---: | --- | --- | --- | --- | --- | --- | --- |
| 3 | 111,172 | `15.923 → 15.878` (`-0.045`) | `29.995 → 30.217` | `0.09933 → 0.09682` | `0.34728 → 0.32462` | `0.02854 → 0.02869` | `7.86% → 6.85%` | `22.30% → 23.67%` |
| 5 | 61,111 | `21.025 → 20.665` (`-0.360`) | `37.322 → 37.561` | `0.12467 → 0.11885` | `0.40653 → 0.38028` | `0.02357 → 0.03509` | `8.54% → 7.76%` | `31.42% → 30.82%` |
| 10 | 23,604 | `31.965 → 30.464` (`-1.501`) | `57.039 → 55.841` | `0.16831 → 0.15408` | `0.51041 → 0.46857` | `0.05026 → 0.04104` | `8.62% → 8.62%` | `47.62% → 42.83%` |

### Category B — Synthetic & Mocked Tests
- **Data nature:** **Simulated / mocked** (deterministic scenarios, in-memory `FakeDynamoTable`, mocked AWS clients and HTTP responses).
- **Coverage:** Backend unit/risk/scenario/auth/integration/E2E/observability tests + `test_real_world_readiness.py` + frontend `node:test` (25) + Vitest/RTL (`App.test.jsx`, `JourneyMap.test.jsx`). Exact counts reported in the final verification run.

### Category C — Live External Provider Integration Tests (`tests/test_live_providers.py`)
- **Command:** `$env:FOGMODE_RUN_LIVE_TESTS="1"; .\.venv\Scripts\python.exe -m pytest -m live -v tests\test_live_providers.py`
- **Data nature:** **Live external API calls** (no mocks, zero cost).
- **Results (observed 2026-12-18):**
  - `test_live_open_meteo_station_visibility` (Open-Meteo, `CNB`): **PASSED** (`1,125 ms`, `currentVisibilityM=7800.0`, `minVisibilityM=6080.0`, `tempC=16.3`, `fogCategory=clear`, `7/7` hours matched, `isPartial=False`).
  - `test_live_overpass_nearby_hotels` (OSM Overpass, `NDLS`, default 3-mirror failover): **FAILED** (all 3 open public mirrors were experiencing upstream outages/capacity limits at probe time — `overpass-api.de`: `502` / `TimeoutError` `5.4s`; `overpass.private.coffee`: `HTTP 200` HTML `Unix_Socket::7` error `1.0s`; `maps.vk.com`: `HTTP 504` `1.3s`. Completed failover in `7.7s` and degraded gracefully to `status="UNAVAILABLE"`, `endpointsTried=3`, `hotels=[]`, `failureReason="timeout"` without fabricating data. Whitelist-only `overpass.openstreetmap.fr` was intentionally excluded from defaults after returning `"This service is only available to white-listed usages"`).
  - `test_live_railradar_schedule_and_status` (RailRadar): **SKIPPED** (`RAILRADAR_API_KEY` not set).

---

## 3. Hotel Availability, Timetable Providers & Platform Data Assessments

- **Alternative Indian Railways timetable providers investigated:**
  - **RailRadar** (already integrated, requires `RAILRADAR_API_KEY`): `/trains/{no}`, `/trains/{no}/live`, `/trains/between/{from}/{to}`.
  - **IRCTC / CRIS official partner APIs:** Authoritative for schedules, PNR, and seat availability, but restricted to approved commercial partners/B2B contracts.
  - **Commercial third-party APIs (RapidAPI Indian Rail wrappers, RailwayAPI, ConfirmTkt, RailYatri):** Require paid subscriptions/API keys; not integrated without approval.
  - **Static `data.gov.in` timetable CSV dumps:** Public/open, but often outdated and lack live cancellation/delay status; not substituted silently for live schedules.
  - Until a verified live key is provisioned, FogMode returns explicit `UNAVAILABLE` (never static demo CSV trains) for live `railradar`/`http` trips when no verified timetable exists in RailRadar or DynamoDB.

- **Hotel availability APIs:** Free public APIs do not provide real-time Indian hotel room availability or booking confirmations. Legitimate providers (Amadeus Self-Service/Enterprise Hotel API, Booking.com Connectivity/Demand API, Expedia Rapid API) require paid tiers or commercial affiliate/partner contracts. FogMode retains OSM Overpass for **locations only** with explicit disclaimers (`availabilityVerified: false`) and supports `OVERPASS_URL` override for faster mirrors.
- **Platform-change data:** `railradar.py` parses `halt.platform` and `halt.provenance` when supplied. However, live verification of whether RailRadar returns real-time (versus scheduled or `null`) platforms for Indian trains is blocked until `RAILRADAR_API_KEY` is configured and live responses are inspected. Official NTES/CRIS real-time feed remains the authoritative source.
