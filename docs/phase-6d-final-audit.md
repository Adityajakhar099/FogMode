# FogMode — Phase 6D Final Independent Audit (6D.1–6D.5)

- **Branch:** `milestone-6/real-world-readiness`
- **Audit Date (UTC):** `2026-12-18`
- **Scope:** Phase 6D.1 (historical data source audit), 6D.2 (offline ingestion & validation pipeline), 6D.3 (3-day sample analysis), 6D.3.1 (data-quality hardening), and 6D.4 (contiguous 14-day analysis) + 6D.5 (prospective prediction data collection & validation framework).
- **Final Verdict:** **`PASS`** *(all 0 HIGH, 5 MEDIUM, and 4 LOW implementation defects found during this audit were fixed and covered by regression tests; remaining items are strictly deployment/data-collection/operational dependencies listed in Section 5)*.

> **Important disclaimer:** `PASS` applies to the **engineering quality, data integrity, leakage prevention, and collection readiness** of Phase 6D. Genuine live predictive validation of FogMode's risk engine remains **`BLOCKED`** until the updated stack is deployed and sufficient live predictions accumulate and are matched against future post-run actuals.

---

## 1. Areas Verified

| # | Audit Area | Result | Evidence |
| --- | --- | --- | --- |
| 1 | Historical ingestion, data integrity, anomaly handling & reproducibility | **Verified** | All 3-day (`2026-10-10_`, `469,396` rows → `469,391` clean, `5` excluded) and 16-file (`2026-10-10_14d`, `2,529,467` rows → `2,529,415` clean, `52` excluded) Parquet files matched manifest SHA-256 hashes (`19/19` verified, including shared `2026-11-18.parquet` identity). Zero duplicates, strict IST (`+05:30`), leading-zero strings preserved, single-letter uppercase IR codes (`R, G, D, J, S, Y`) retained, `not_started` isolated, midnight-crossing `scheduled_departure < scheduled_arrival` flagged without mutating raw values. |
| 2 | 14-day analysis calculations & boundary handling | **Verified** | Independent arithmetic assertions passed on both `reports/historical_validation/report.json` (`3D_REPORT_CONSISTENT: True`) and `fourteen_day_report.json` (`14D_REPORT_AND_MANIFESTS_CONSISTENT: True`): row counts, status sums, boundary-only pair exclusion (`191,895`), station/date/buffer/run-quality sums, and `missedRate` (`123,024 / 1,547,130 = 7.952%`) all reconcile exactly. |
| 3 | Prospective snapshot immutability, deduplication & retention | **Verified** | Content SHA-256 (`verify_snapshot_integrity`) passes after DynamoDB `Decimal` integral normalization and detects tampering; `dedupHash` skips identical evaluations within `SNAPSHOT_INTERVAL_MIN` (default `30m`); default TTL is `180` days (configurable `1..3650`, up from `3` days). |
| 4 | Prediction-time data provenance & leakage prevention | **Verified** | Every train/weather observation records `source`, timestamp, `freshnessMin`, and explicit `dataClass` (`live`, `estimated`, `simulated`, `stale`, `manual_preset`, `unavailable`). `minVisibilityM` is `null` when unavailable/preset. `platformVerifiedLive` is `true` only for non-simulator `observed`/`live` readings. `assert_snapshot_no_pii_or_leakage()` blocks PII and post-run outcome keys. `weather.py` has no local caching (freshness `0.0` at capture is accurate). |
| 5 | Outcome matching & train-run-aware validation | **Verified (after M1–M3 fixes)** | Matches on IST service date with cross-midnight support; separates `SUCCESSFUL`, `MISSED`, `DISRUPTED`, `UNKNOWN`, and `EXCLUDED`; never mutates original snapshots; rejects simulated, tampered, leaked, and post-event (`>= actual`) snapshots; screens anomalous post-run actuals; groups splits by `inboundTrainRunId` with embargo; gates metrics behind `min_runs_required=100` & `min_positives_required=20`. |
| 6 | DynamoDB key conditions, IAM permissions & ownership | **Verified (after M4, M5, L1 fixes)** | Explicit `ConditionExpression="attribute_not_exists(tripId) AND attribute_not_exists(ts)"` on `SNAPS.put_item`. `template.yaml` tightens `EvaluatorFunction` on `SnapshotsTable` from `DynamoDBCrudPolicy` to append-only (`PutItem`, `GetItem`, `Query`). `GET /trips/{id}` enforces Cognito JWT + `_is_owner` (403 for other users), no `email` is stored, and `ownerIdHash` is stripped from HTTP responses (top-level and nested). |
| 7 | Frontend, backend & multi-leg compatibility | **Verified (after L4 fix)** | `web/src/App.jsx` reads only `s.nowMin` and `s.p` from snapshots (fully compatible with additive fields). `src/common/fogmode_risk.py` diff contains only `MODEL_VERSION = "fogmode-risk-3.5.0"` (zero formula/threshold changes). Multi-leg trips capture and match every transfer independently (including `creation_no_data`). |
| 8 | Regression tests & documentation consistency | **Verified** | All 370 Python tests, 25 Node tests, `py_compile`, and Vite production build pass. All five Phase 6D docs (`phase-6d-historical-data-audit.md`, `phase-6d-validation-pipeline.md`, `phase-6d-three-day-analysis.md`, `phase-6d-14-day-analysis.md`, `phase-6d-prospective-validation.md`) are consistent with the code and report JSONs. |

---

## 2. Findings Identified & Resolved

No **CRITICAL** or **HIGH** defects were found. All **5 MEDIUM** and **4 LOW** findings were fixed in this audit pass:

### MEDIUM (5 found — 5 fixed)

1. **M1 — `NaN` / `Inf` / `bool` `predictedRiskScore` silently coerced to `1.0`**
   - *Location:* `tools/historical_validation/prospective_eval.py` (`evaluate_prospective_predictions`)
   - *Issue:* Python's `min(1.0, float("nan"))` evaluates to `1.0`, so a corrupted `NaN` score passed `is not None` and was scored as `p = 1.0` (`100%` risk).
   - *Fix:* Added `_is_finite_score()` filter excluding `None`, `bool`, non-numeric, and non-finite (`NaN`/`Inf`) scores before `_binary_metrics()`.

2. **M2 — Empty `test` split when `distinctDates` is near `3 + 2 * embargo_days`**
   - *Location:* `tools/historical_validation/prospective_eval.py` (`assign_train_run_aware_splits`)
   - *Issue:* With `n_d = 7` and `embargo_days = 2` (passing the guard `n_d >= 7`), `round(7 * 0.6) - 1 = 3` pushed `te_start_idx` to `9 >= 7`, yielding `testStartInclusive: None` (0 test rows).
   - *Fix:* Clamped `val_end_idx <= n_d - 1 - embargo_days - 1` and `tr_end_idx <= max_val_end - embargo_days - 1` so `train`, `val`, and `test` each receive at least 1 day separated by `embargo_days`.

3. **M3 — Exact-second post-event acceptance & unscreened anomalous actuals**
   - *Location:* `tools/historical_validation/prospective_eval.py` (`match_snapshot_to_outcomes`)
   - *Issue:* Post-event leakage used `>` instead of `>=` (allowing a prediction at the exact second of actual arrival/departure), and did not check `has_arrival_anomaly` / `has_departure_anomaly` / inline `scheduled_departure < scheduled_arrival` on raw unscreened post-run rows.
   - *Fix:* Tightened comparison to `>=` and added anomaly screening (`UNKNOWN` with `anomalous_inbound_actual` / `anomalous_outbound_actual`).

4. **M4 — Nested `ownerIdHash` remained inside HTTP `snapshots[].prospective`**
   - *Location:* `src/tripapi/app.py` (`_fetch_latest_snapshots`)
   - *Issue:* Only top-level `s.pop("ownerIdHash", None)` was stripped; `s["prospective"]["ownerIdHash"]` remained in the `GET /trips/{id}` response.
   - *Fix:* Also stripped `ownerIdHash` from `s["prospective"]` when returning HTTP responses (asserted across full serialized JSON in tests).

5. **M5 — Transient `SNAPS.put_item` failure could drop a committed SNS alert**
   - *Location:* `src/evaluator/app.py` (`handler` and `_persist_no_data`)
   - *Issue:* Only `ConditionalCheckFailedException` was caught on `SNAPS.put_item`. Because `TRIPS.update_item` commits `alert=True` beforehand, a transient DynamoDB `PutItem` error would abort the handler before `sns.publish()`.
   - *Fix:* Caught non-conditional `ClientError` on `SNAPS.put_item`, logged a structured error (`snapshot_put_failed`), recorded `snapshotSkippedReason = "write_failed"`, and allowed SNS alert delivery to proceed.

### LOW (4 found — 4 fixed)

1. **L1 — Explicit composite-key `ConditionExpression`** (`src/evaluator/app.py`, `tests/test_integration.py`): Changed `attribute_not_exists(tripId)` to `attribute_not_exists(tripId) AND attribute_not_exists(ts)` (and updated `FakeDynamoTable.put_item`) so composite-key immutability is unmistakable.
2. **L2 — `snapshotId` alignment on same-millisecond `ts` bump** (`src/evaluator/app.py`): Updated `prospective_env["snapshotId"]` whenever `snap_ts` is bumped by `+1` ms (does not affect `contentSha256`).
3. **L3 — Explicit finite-number check on `now_epoch`** (`src/common/prospective.py`): Rejected `NaN`/`Inf`/`bool` with a clear `ValueError("now_epoch must be finite")` in `compute_snapshot_ttl()` and `build_prediction_snapshot()`.
4. **L4 — Multi-leg `creation_no_data` coverage** (`src/evaluator/app.py`): `_persist_no_data()` now records unavailable-data `transfer_predictions` for all transfers on 3+-leg journeys and includes `snapshotWritten` in its return payload.

---

## 3. Accepted Non-Blocking Limitations (Documented)

- **`PyYAML` not installed in local `.venv`:** `template.yaml` was verified by manual diff inspection and regex assertions rather than `yaml.safe_load` / `sam validate`. Run `sam validate` before deploying.
- **`outboundTrainRunId` not jointly grouped in splits:** `assign_train_run_aware_splits()` groups on `inboundTrainRunId` (which dominates clustering, `DEFF = 63.55` vs. `4.14` for outbound runs).
- **Optional `SNAPSHOT_OWNER_HASH_SALT`:** Cognito `sub` UUIDs are already 128-bit random identifiers; configure `SNAPSHOT_OWNER_HASH_SALT` in Lambda env/SSM if extra salting is desired.
- **Offline ingestion scaling for full 67-file run:** `inspect_and_load()` builds per-row Python dicts; promote the vectorized `pyarrow.compute` path and a 3-day right boundary (`D+1..D+3`) into `tools/historical_validation/` before processing all 67 files (`10.85M` rows).
- **In-run repeated-station flag:** `ingest.py` marks the 2nd+ occurrence of `(train_number, start_date, station_code)`; full-window analyses should count all occurrences when excluding loop/reversal stops (as done in Phase 6D.3.1 and 6D.4).

---

## 4. Verification Results

| Check | Result |
| --- | --- |
| `py_compile` (`fogmode_risk.py`, `prospective.py`, `evaluator/app.py`, `tripapi/app.py`, `prospective_eval.py`) | **Pass** (exit 0) |
| Full Python 3.12 test suite (`pytest -q`) | **370 passed** *(369 existing + 1 new audit-regression suite; `tests/test_prospective_validation.py` rerun verified 8/8 passed)* |
| Frontend Node tests (`node --test web/tests/helpers.test.js web/tests/api.test.js web/tests/auth.test.js`) | **25 passed, 0 failed** (11 suites) |
| Vite production build (`npm.cmd --prefix web run build`) | **Pass** (`built in 10.06s`, 2,178 modules) |
| Historical data & reports preserved & gitignored | **Pass** (`data/historical/2026-10-10_`, `data/historical/2026-10-10_14d`, `reports/historical_validation/`) |

---

## 5. Items Still Requiring Live AWS Deployment or Future Data Collection

1. **AWS SAM deployment (`sam validate && sam build && sam deploy`):** Deploy `template.yaml` so `SnapshotRetentionDays=180`, `SnapshotIntervalMinutes=30`, and the append-only `SnapshotsTable` IAM policy take effect in AWS.
2. **Live RailRadar credentials & real trips:** Ensure `/fogmode/railradar_api_key` is populated in SSM and real journeys run with `provider="railradar"` to produce `isEligibleForValidation=true` snapshots.
3. **Longitudinal accumulation:** Collect prospective snapshots over multiple weeks/months until **at least 100 distinct inbound train-runs and 20 missed connections** are recorded across varied lead times and weather conditions (including winter fog).
4. **Offline DynamoDB export & post-run actuals matching:** Export `SnapshotsTable` (e.g. PITR / Export to S3) and run `tools/historical_validation/prospective_eval.py` against post-run actual outcomes for those same future dates (e.g. `pjay-in/indian-railways-delays` or verified NTES/RailRadar actuals) to unlock `readyForAccuracyClaims=true`.
5. **Model calibration (only after step 4 passes):** Do not adjust risk-engine presets, weights, or claim calibrated probabilities until the prospective evaluation passes its sample-size gate on held-out chronological train-run splits.
