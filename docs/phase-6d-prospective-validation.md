# FogMode — Phase 6D.5: Prospective Prediction Data Collection & Validation

- **Branch:** `milestone-6/real-world-readiness`
- **Risk-engine version (`MODEL_VERSION`):** `fogmode-risk-3.5.0`
- **Snapshot schema version (`SNAPSHOT_SCHEMA_VERSION`):** `1.0.0`
- **Default snapshot retention (`SNAPSHOT_RETENTION_DAYS`):** **`180` days** (configurable `1..3650`, up from hardcoded `3` days)
- **Default duplicate-suppression interval (`SNAPSHOT_INTERVAL_MIN`):** **`30` minutes** (configurable `1..1440` in `template.yaml`)
- **Live predictive validation status:** **`NOT YET ACHIEVED (COLLECTION READY)`** — this phase installs the immutable capture, matching, and evaluation pipeline. No live predictive accuracy or calibration claims are made until sufficient independent, matched live predictions accumulate after deployment.

---

## 1. Architecture Audit & Reuse

Before Phase 6D.5, FogMode already had:
- `SnapshotsTable` in `template.yaml` (partition key `tripId` `S`, sort key `ts` `N`, DynamoDB TTL attribute `ttl` enabled).
- Per-trip EventBridge Scheduler heartbeat (`fog-{tripId}`, `1 min` sim, `5 min` http, `10 min` railradar).
- `EvaluatorFunction` writing flat chart/alert rows to `SnapshotsTable` with a hardcoded **3-day TTL** and **no** `ConditionExpression`.
- `TripApiFunction` enforcing Cognito JWT + `_is_owner` on `GET /trips/{id}` before calling `_fetch_latest_snapshots(tripId)`.

**Gaps closed without adding new DynamoDB tables or external dependencies:**
1. Added `MODEL_VERSION = "fogmode-risk-3.5.0"` in `src/common/fogmode_risk.py` (no risk-formula changes).
2. Created `src/common/prospective.py` (pure Python, zero dependencies) to build immutable, content-hashed prediction snapshots with explicit prediction-time observations.
3. Extended `src/evaluator/app.py` to write additive prospective metadata and `prospective` envelope into `SnapshotsTable` (preserving all existing chart/alert keys for backward compatibility with the frontend and existing tests).
4. Extended `src/tripapi/app.py` to pass explicit `trigger` (`"creation"`, `"manual"`, `"scheduled"`) and strip internal `ownerIdHash` from HTTP responses.
5. Updated `template.yaml` (NOT deployed) with `SnapshotRetentionDays` (default `180`), `SnapshotIntervalMinutes` (default `30`), and an **append-only** IAM policy (`PutItem`, `GetItem`, `Query` — removing `UpdateItem`/`DeleteItem`) for `EvaluatorFunction` on `SnapshotsTable`.
6. Created offline `tools/historical_validation/prospective_eval.py` for leak-free outcome matching, chronological train-run-aware splits, and gated validation metrics.

---

## 2. Data Flow & Capture Policy

```text
POST /trips (trigger="creation") ──┐
EventBridge fog-{tripId} (sched) ──┼──► EvaluatorFunction ──► assess_connection() (unchanged)
POST /trips/{id}/tick (manual)   ──┘            │
                                                ├─ build_transfer_prediction() (all legs/transfers)
                                                ├─ build_prediction_snapshot() + SHA-256 + PII/leakage check
                                                ├─ should_capture_snapshot() (dedup + interval)
                                                └─ SNAPS.put_item(ConditionExpression="attribute_not_exists(tripId) AND attribute_not_exists(ts)")
                                                                │
                                                   (TTL = 180 days default)
                                                                │
Offline Export (DynamoDB) + Post-Run Actuals ──► tools/historical_validation/prospective_eval.py
                                                                │
                                    ├─ match_snapshot_to_outcomes() (never mutates snapshot)
                                    ├─ assign_train_run_aware_splits() (grouped by inboundTrainRunId + embargo)
                                    └─ evaluate_prospective_predictions() (gated by min runs & positives)
```

### When a snapshot is captured (duplicate prevention)
`should_capture_snapshot()` writes a new snapshot when **any** of these holds:
1. `trigger == "creation"` (including an explicit `creation_no_data` record when no provider data exists yet).
2. `alert is True` (state transition, disruption, platform change, or all-clear).
3. First snapshot for the trip (`lastSnapshotEpoch is None`).
4. `dedupHash != lastSnapshotHash` — material change in prediction or observed inputs (excluding wall-clock `freshnessMin`, `leadTime*`, `predictedAtUtc`, and `ttl`).
5. `now_epoch - lastSnapshotEpoch >= SNAPSHOT_INTERVAL_MIN * 60`.

Otherwise, the write is skipped (`snapshotWritten: false`, `snapshotSkippedReason: "duplicate_within_interval"`). Every `PutItem` also includes `ConditionExpression="attribute_not_exists(tripId) AND attribute_not_exists(ts)"` on composite key `(tripId, ts)`; collisions return `snapshotSkippedReason: "already_exists"` without overwriting, and transient `PutItem` failures are logged (`write_failed`) without blocking passenger SNS alerts.

---

## 3. Immutable Snapshot Schema & Observation Provenance

Every snapshot envelope (`prospective` attribute) includes:
- **Identity & integrity:** `schemaVersion`, `modelVersion`, `snapshotId`, `contentSha256` (SHA-256 over canonical JSON with integral-number normalization so DynamoDB `Decimal("15")` matches `15.0`), `dedupHash`, `recordKind: "PREDICTION_SNAPSHOT"`, `immutable: true`, `trigger`.
- **Timestamps:** `predictedAtUtc` (ISO-8601 UTC), `predictedAtEpoch`, `nowMin`, `scheduledArrivalIst` / `scheduledDepartureIst` (explicit `+05:30`, handling cross-midnight rollover), `leadTimeToDepartureMin`.
- **Eligibility:** `provider`, `isSimulated`, `isEligibleForValidation` (`true` **only** when `not isSimulated`, at least one `live`/`estimated`/`stale` train observation exists, and at least one transfer has a numeric `riskScore` or disruption). Simulator/demo snapshots are automatically excluded from live validation.
- **Per-transfer predictions (`transfers[]`, supports 2-leg and 3+-leg journeys):** `transferIndex`, `station`, `destStation`, `inboundTrainRunId` (`"{train}#{serviceDate}"`), `outboundTrainRunId`, `gapMin`, `mctMin`, `plannedBufferMin`, `prediction` (`state`, `riskScore`, `riskScoreRange`, `isCalibratedProbability: false`, `predictedDelayInboundMin`, `predictedSigmaInboundMin`, `predictedDelayOutboundMin`, `predictedSigmaOutboundMin`, `uncertaintyLevel`, `confidence`, `disrupted`, `disruptionReason`, `dataSufficient`, `conditionalOnLeg2Schedule`).
- **Prediction-time `observations`:**
  - `inboundTrain` / `outboundTrain`: `trainNumber` (zero-padded string), `source`, `rawKind`, `dataClass` (`live`, `estimated`, `simulated`, `stale`, `manual_preset`, `unavailable`), `observedAtMin`, `observedAtUtc`, `freshnessMin`, `isStale`, `operationalStatus`, `dataStatus`, `delayMin`, `runLeftMin`, `platform`, `platformVerifiedLive` (`true` **only** for non-simulator `observed`/`live` readings), `terminatedAt`.
  - `inboundWeather` / `outboundWeather`: `scope`, `source`, `dataClass`, `observedAtUtc`, `freshnessMin`, `isStale`, `isPartial`, `fogCategory`, `minVisibilityM` (`null` when unavailable/preset — never fabricated), `routeSpecific`, `stationsRequested`, `stationsMatched`, `coverageWarning`.

---

## 4. Retention, Ownership & PII Hygiene

- **Retention:** `SnapshotsTable.ttl` is now `int(now_epoch) + SNAPSHOT_RETENTION_DAYS * 86400` (default **`180` days**). `TripsTable.expiresAt` intentionally remains short (~1–2 days after journey completion) so active-trip housekeeping and SNS cleanup run promptly without deleting longitudinal snapshots.
- **Ownership:** `GET /trips/{id}` continues to enforce Cognito JWT + `_is_owner(t, user_id)` before querying `SnapshotsTable`. `ownerIdHash` (SHA-256 of opaque Cognito `sub`, optional `SNAPSHOT_OWNER_HASH_SALT`) is stored in DynamoDB so ownership remains verifiable without raw PII, and is stripped from HTTP snapshot responses as defense-in-depth.
- **Zero unnecessary PII:** `email`, `phone`, `phoneNumber`, `passengerName`, `pnr`, `token`, `accessToken`, `refreshToken`, `idToken`, `authorization`, and `password` are explicitly rejected by `assert_snapshot_no_pii_or_leakage()`.

---

## 5. Offline Outcome Matching & Genuine Validation Framework

Implemented in `tools/historical_validation/prospective_eval.py`:

- **Outcome matching (`match_snapshot_to_outcomes`):**
  - Never mutates the original snapshot; outputs a separate matched record carrying `snapshotId` and `snapshotContentSha256`.
  - Matches on `(train_number, station_code, service_date_ist)` using `DATE(scheduled_arrival)` / `DATE(scheduled_departure)` in IST (not `start_date`), supporting cross-midnight transfers.
  - Classifies outcomes distinctly as `SUCCESSFUL` (`actual_margin_min >= 0`), `MISSED` (`< 0`), `DISRUPTED` (`cancelled`, `partially_cancelled`, `short_terminated`, `diverted`, `incomplete`), `UNKNOWN` (missing actuals, estimated/unreported actuals, `not_started`, unmatched, ambiguous — never inferred as `MISSED`), or `EXCLUDED`.
  - **Leakage prevention:** Rejects snapshots with `snapshot_integrity_mismatch`, `snapshot_contains_outcome_leakage:*`, `post_event_prediction_leakage` (`predictedAtEpoch > actual_arrival` or `actual_departure`), or `simulated_snapshot_excluded`.
- **Chronological train-run-aware splits (`assign_train_run_aware_splits`):** Groups all snapshots sharing `inboundTrainRunId` into the exact same chronological split (`train` / `val` / `test`) with `embargo_days` gaps (default `2`), clamping split boundaries so all three splits are non-empty whenever `distinctDates >= 3 + 2 * embargo_days`. Never randomly splits correlated observations. *(Note: grouping is on `inboundTrainRunId`, which dominates clustering with `DEFF ≈ 63.5` vs. `4.1` for outbound runs; `outboundTrainRunId` is not jointly grouped.)*
- **Validation metrics (`evaluate_prospective_predictions`):**
  - Precision, recall, FPR, FNR, confusion matrix, Brier score, Brier skill score vs. climatology, cluster-robust 95% Brier CI (by `inboundTrainRunId`), ECE, and calibration bins.
  - Comparison against the pre-run schedule-only baseline (`plannedBufferMin < 0`).
  - Stratifications by forecast lead time, planned transfer margin, and weather/fog condition.
  - **Publication gate:** Defaults to `min_runs_required = 100` distinct inbound train-runs and `min_positives_required = 20` missed connections. Below either threshold, `status = "INSUFFICIENT_DATA"` and `readyForAccuracyClaims = false`.

---

## 6. Remaining Provider & Infrastructure Dependencies

1. **AWS SAM deployment (not performed):** `template.yaml` changes (`SnapshotRetentionDays`, `SnapshotIntervalMinutes`, append-only `SnapshotsTable` IAM) must be deployed before production snapshots accrue with 180-day retention.
2. **Live RailRadar API key & quota:** Real `isEligibleForValidation = true` snapshots require the configured `RAILRADAR_SSM_PARAM` (`/fogmode/railradar_api_key`) and real passenger trips using `provider = "railradar"`.
3. **Offline export & ground-truth feed:** Accumulating matched outcomes requires periodically exporting `SnapshotsTable` (e.g., DynamoDB Export to S3 or Point-in-Time Recovery) and matching against a post-run actuals source covering those same future dates (e.g., `pjay-in/indian-railways-delays` `2026-10-10_` or verified NTES/RailRadar post-run status).
4. **Optional future GSI / TTL-aware `SnapshotsTable` access:** If a direct `GET /snapshots/{tripId}` endpoint is later added for expired trips (after `TripsTable` TTL), verify `hash_owner_id(user_id) == item["ownerIdHash"]`.
5. **No existing historical artifacts modified:** Both `data/historical/2026-10-10_/` (3-day sample) and `data/historical/2026-10-10_14d/` (14-day slice) and their reports remain preserved and gitignored.
