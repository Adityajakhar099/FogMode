# FogMode — Phase 6E.1: CloudWatch Monitoring & Observability

- **Branch:** `milestone-6/real-world-readiness`
- **Base commit:** `2f8abdb6996d7b6526afeea3668aa431babe1bd7` (Phase 6D)
- **Custom metric namespace:** `FogMode/Application` (overridable via `METRICS_NAMESPACE`)
- **Metric transport:** AWS CloudWatch **Embedded Metric Format (EMF)** via stdout JSON (zero external dependencies, zero extra network calls, zero added Lambda latency, and no `cloudwatch:PutMetricData` IAM permission required).
- **AWS deployment status:** **NOT YET DEPLOYED.** Monitoring, updated log retention, the upgraded dashboard, and the 15 new alarms are **not active in AWS** until `template.yaml` is deployed and verified in your AWS account.

---

## 1. Architecture & Reused Resources

No existing CloudWatch resources were duplicated; all Phase 6E.1 changes reuse and extend existing `template.yaml` resources:
- **Reused SNS ops topic:** `OpsAlarmTopic` + `OpsAlarmSubscription` (`AlertEmail` parameter).
- **Reused Lambda log groups:** `EvaluatorLogGroup`, `TripApiLogGroup`, `SnsCleanupLogGroup` (upgraded from hardcoded `7` days to parameterized `LogRetentionDays`, default **`30` days**).
- **Reused alarm:** `EvaluatorErrorAlarm` (upgraded from hardcoded `1` to `!Ref LambdaErrorThreshold`).
- **Reused dashboard:** `FogModeDashboard` (upgraded from 3 widgets to **11 widgets** and renamed to `!Sub '${AWS::StackName}-Dashboard'` to prevent cross-stack name collisions; note CloudFormation replaces the dashboard resource on name change).

---

## 2. Structured JSON Logging & Redaction (`src/common/observability.py`)

Every `log_event()` call writes a single-line JSON document to stdout with:
- `timestamp` (ISO-8601 UTC)
- `severity` (and backward-compatible `level` alias): `DEBUG` | `INFO` | `WARN` | `ERROR` | `CRITICAL`
- `service`: `fogmode-evaluator` | `fogmode-tripapi` | `fogmode-cleanup` | `fogmode-common`
- `operation`: e.g. `evaluate_trip`, `create_trip`, `http_request`, `railradar_fetch`, `open_meteo_fetch`, `sns_publish`, `sns_cleanup`, `scheduler_create`, `scheduler_delete`, `snapshot_put`, `timetable_query`
- `requestId`: extracted from `context.aws_request_id` or `event.requestContext.requestId`
- `outcome`: `success` | `failure` | `no_data` | `conflict` | `rate_limited` | `skipped` | `stopped`
- `errorCategory`: `validation` | `auth` | `not_found` | `conflict` | `throttled` | `timeout` | `upstream_error` | `dynamodb_error` | `sns_error` | `service_error` | `internal_error` | `null`
- `durationMs` (optional, non-negative finite float)

### Redaction & Fail-Safe Guarantees
- **Key redaction (recursive, case-insensitive):** `password`, `passwd`, `secret`, `token`, `accessToken`, `refreshToken`, `idToken`, `authorization`, `apiKey`, `api_key`, `x-api-key`, `cookie`, `email`, `phone`, `passengerName`, `pnr`, `userId`, `sub`, `privateKey`.
- **String-pattern redaction (inside messages/exceptions):** `Bearer ...`, `Basic ...`, JWTs (`eyJ...`), AWS access keys (`AKIA...`/`ASIA...`), inline `api_key=...`/`token=...`/`password=...`/`secret=...`, and email addresses.
- **Bounds & normalization:** Recursion capped at depth `8`, strings at `1,000` chars, lists at `50` items; `Decimal` converted to numeric; `NaN`/`Inf` converted to `null`; `_aws` key blocked in `log_event()`.
- **Fail-safe:** Both `log_event()` and `emit_metrics()` catch all exceptions and return `False`, guaranteeing logging or metric failures **never** interrupt passenger-facing operations.

---

## 3. Custom CloudWatch Metrics (`FogMode/Application`)

All dimensions are filtered against an explicit low-cardinality allowlist (`Service`, `Operation`, `Provider`, `Outcome`, `Table`, `ErrorCategory`). High-cardinality or sensitive keys (`tripId`, `userId`, `email`, `requestId`, `trainNumber`) are unconditionally dropped from EMF dimensions.

| Metric | Unit | Dimension(s) | Emitted From |
| --- | --- | --- | --- |
| `EvaluationSuccess` | `Count` | `Service=fogmode-evaluator` | `src/evaluator/app.py` |
| `EvaluationFailure` | `Count` | `Service=fogmode-evaluator` | `src/evaluator/app.py` (unhandled exception) |
| `EvaluationNoData` | `Count` | `Service=fogmode-evaluator` | `src/evaluator/app.py` (`_persist_no_data`) |
| `EvaluationDuration` | `Milliseconds` | `Service=fogmode-evaluator` | `src/evaluator/app.py` |
| `TripCreateSuccess` | `Count` | `Service=fogmode-tripapi` | `src/tripapi/app.py` (`POST /trips` 201) |
| `TripCreateFailure` | `Count` | `Service=fogmode-tripapi` | `src/tripapi/app.py` (`POST /trips` 500, counted once) |
| `ProviderRequestSuccess` | `Count` | `Provider` (`railradar`, `open-meteo`) | `src/common/railradar.py`, `src/common/weather.py` |
| `ProviderRequestFailure` | `Count` | `Provider` (`railradar`, `open-meteo`) | `src/common/railradar.py`, `src/common/weather.py` |
| `ProviderLatency` | `Milliseconds` | `Provider` (`railradar`, `open-meteo`) | `src/common/railradar.py`, `src/common/weather.py` |
| `ProviderDataUnavailable` | `Count` | `Provider` (`railradar`, `http`) | `src/evaluator/app.py` (missing live leg report) |
| `RecommendationFailure` | `Count` | `Service=fogmode-common` | `src/common/recommend.py` |
| `SnsPublishSuccess` | `Count` | `Service=fogmode-evaluator` | `src/evaluator/app.py` |
| `SnsPublishFailure` | `Count` | `Service=fogmode-evaluator` | `src/evaluator/app.py` |
| `SnsCleanupFailure` | `Count` | `Service=fogmode-cleanup` | `src/cleanup/app.py` |
| `SchedulerOperationFailure` | `Count` | `Service` (`fogmode-evaluator`, `fogmode-tripapi`) | `scheduler.create_schedule` / `delete_schedule` |
| `SnapshotWriteFailure` | `Count` | `Service=fogmode-evaluator` | `src/evaluator/app.py` (non-conflict `PutItem` error) |
| `DynamoDBThrottle` | `Count` | `Table` (`TripsTable`, `SnapshotsTable`, `TimetableTable`) | `emit_dynamodb_error()` |
| `DynamoDBOperationFailure` | `Count` | `Table` (`TripsTable`, `SnapshotsTable`, `TimetableTable`) | `emit_dynamodb_error()` |

---

## 4. Dashboard Widgets (`FogModeDashboard` — 11 Widgets)

| Row | Left (`x=0, w=12`) | Right (`x=12, w=12`) |
| --- | --- | --- |
| 1 (`y=0`) | Lambda Invocations & Errors (all 3 Lambdas) | Lambda Duration (Avg / p95 ms) & Throttles |
| 2 (`y=6`) | API Gateway Traffic, 4xx & 5xx | API Gateway Latency (Avg, p50, p95, p99) |
| 3 (`y=12`) | DynamoDB Consumed Capacity (RCU / WCU) | DynamoDB Throttling (`ReadThrottleEvents` / `WriteThrottleEvents`) & `DynamoDBOperationFailure` (all 3 tables) |
| 4 (`y=18`) | EventBridge Scheduler Health (`default` group) | SNS AlertTopic Delivery Health |
| 5 (`y=24`) | External Provider Health (RailRadar & Open-Meteo) | External Provider Latency (Avg / p95 ms) |
| 6 (`y=30`) | **Full-width (`w=24`):** Application Custom Metrics (Evaluations, Trips, Recommendations, SNS, Scheduler, Snapshots, DDB Throttles) | — |

---

## 5. CloudWatch Alarms (16 Total — All Route to `OpsAlarmTopic`)

All alarms use `TreatMissingData: notBreaching` to avoid noisy alerts during idle periods.

| Alarm | Metric | Stat | Period × Eval | Default Threshold | Parameter |
| --- | --- | --- | --- | ---: | --- |
| `EvaluatorErrorAlarm` *(reused)* | `AWS/Lambda` `Errors` (Evaluator) | Sum | 5m × 1 | `1` | `LambdaErrorThreshold` |
| `TripApiErrorAlarm` | `AWS/Lambda` `Errors` (TripApi) | Sum | 5m × 1 | `1` | `LambdaErrorThreshold` |
| `SnsCleanupErrorAlarm` | `AWS/Lambda` `Errors` (SnsCleanup) | Sum | 5m × 1 | `1` | `LambdaErrorThreshold` |
| `EvaluatorThrottleAlarm` | `AWS/Lambda` `Throttles` (Evaluator) | Sum | 5m × 1 | `1` | — |
| `TripApiThrottleAlarm` | `AWS/Lambda` `Throttles` (TripApi) | Sum | 5m × 1 | `1` | — |
| `EvaluatorDurationAlarm` | `AWS/Lambda` `Duration` (Evaluator) | p95 | 5m × 2 | `12000` ms | `LambdaDurationWarningMs` |
| `TripApiDurationAlarm` | `AWS/Lambda` `Duration` (TripApi) | p95 | 5m × 2 | `12000` ms | `LambdaDurationWarningMs` |
| `HttpApi5xxAlarm` | `AWS/ApiGateway` `5xx` | Sum | 5m × 1 | `5` | `Api5xxThreshold` |
| `HttpApiLatencyAlarm` | `AWS/ApiGateway` `Latency` | p95 | 5m × 2 | `5000` ms | `ApiLatencyMsThreshold` |
| `TripsTableThrottleAlarm` | `AWS/DynamoDB` `FILL(ReadThrottleEvents,0) + FILL(WriteThrottleEvents,0)` | Sum | 5m × 1 | `1` | — |
| `SnapshotsTableThrottleAlarm` | `AWS/DynamoDB` `FILL(ReadThrottleEvents,0) + FILL(WriteThrottleEvents,0)` | Sum | 5m × 1 | `1` | — |
| `SchedulerExecutionFailureAlarm` | `AWS/Scheduler` `FILL(TargetErrorCount,0) + FILL(InvocationDroppedCount,0)` | Sum | 5m × 1 | `1` | — |
| `SnsDeliveryFailureAlarm` | `AWS/SNS` `NumberOfNotificationsFailed` | Sum | 5m × 1 | `1` | — |
| `RailRadarFailureAlarm` | `FogMode/Application` `ProviderRequestFailure` (`railradar`) | Sum | 5m × 2 (2/2) | `5` | `ProviderFailureThreshold` |
| `OpenMeteoFailureAlarm` | `FogMode/Application` `ProviderRequestFailure` (`open-meteo`) | Sum | 5m × 2 (2/2) | `5` | `ProviderFailureThreshold` |
| `CriticalEvaluationFailureAlarm` | `FogMode/Application` `EvaluationFailure` (`fogmode-evaluator`) | Sum | 5m × 1 | `3` | `EvaluationFailureThreshold` |

*(Note: `SchedulerExecutionFailureAlarm` monitors the account's `default` EventBridge Scheduler group because schedules are created there with `fog-*` prefixes; if unrelated workloads share `default`, isolate FogMode into its own `ScheduleGroup` in a future phase. `TimetableTable` throttling is plotted on the dashboard without a dedicated alarm because it is read-only and degrades to the CSV fallback.)*

---

## 6. Estimated Monthly AWS Cost (ap-south-1, approximate)

- **CloudWatch Dashboard:** 1 dashboard (first 3 dashboards with <=50 metrics are free under AWS Free Tier; otherwise `$3.00/month`).
- **Standard CloudWatch Alarms:** 16 alarms (first 10 free; 6 extra × `$0.10` ≈ `$0.60/month`; `TripsTableThrottleAlarm`, `SnapshotsTableThrottleAlarm`, and `SchedulerExecutionFailureAlarm` each use 2 underlying metric queries).
- **Custom EMF Metrics:** ~20–24 unique low-cardinality `(Namespace, MetricName, Dimension)` time series (first 10 free; ~10–14 extra × `$0.30` ≈ `$3.00–$4.20/month` only while actively emitting).
- **CloudWatch Logs (`30`-day retention):** `$0.50/GB` ingested (first 5 GB/month free); low-volume serverless workload is typically `$0.00/month`.
- **Estimated total (outside free tier):** **~`$4–$8/month`** (under `$1/month` when only simulator/low traffic runs inside free tier).

---

## 7. Deployment Prerequisites & Verification Checklist

1. Confirm `AlertEmail` parameter is set to a monitored ops inbox; **click the SNS confirmation link** sent by AWS after deployment (otherwise alarms cannot deliver emails).
2. Run `sam validate -t template.yaml --region ap-south-1 && sam build && sam deploy` (pass any custom threshold overrides via `--parameter-overrides`).
3. Verify in the AWS Console:
   - Log groups show `30 days` retention and emit valid single-line JSON + `_aws` EMF lines.
   - `FogMode/Application` namespace populates under CloudWatch → Metrics after triggering `/trips` or `/trips/{id}/tick`.
   - Dashboard `${AWS::StackName}-Dashboard` renders all 11 widgets with no metric-syntax errors.
   - All 16 alarms transition from `INSUFFICIENT_DATA` to `OK` (and optionally test one alarm with `aws cloudwatch set-alarm-state` to confirm email delivery).

---

## 8. Troubleshooting

- **Custom metrics missing in `FogMode/Application`:** EMF metrics are created lazily on first emission. Trigger a request (`/trips` or `/trips/{id}/tick`), then inspect the Lambda log stream for a single-line JSON object containing `"_aws"`. If the `_aws` line is present and valid JSON, verify `METRICS_NAMESPACE` wasn't overridden and wait 1–2 minutes for CloudWatch ingestion.
- **Alarms stay in `INSUFFICIENT_DATA`:** Newly deployed alarms evaluate after the first complete 5-minute period. All 16 alarms use `TreatMissingData: notBreaching`, so they report `OK` once evaluated during idle periods.
- **No alarm emails received:** Check the SNS `OpsAlarmTopic` subscription status in the AWS Console. `PendingConfirmation` means the recipient has not clicked AWS's confirmation link. Also verify `AlertEmail` was passed to `sam deploy`.
- **Elevated `ProviderRequestFailure` or `ProviderDataUnavailable`:** Inspect `WARN` logs filtered by `operation in ["railradar_fetch", "open_meteo_fetch"]` to distinguish `timeout`, `throttled`, `upstream_error`, or missing `RAILRADAR_API_KEY` (keys are never logged).
- **Sample CloudWatch Logs Insights query (errors and failures):**

  ```sql
  fields @timestamp, service, operation, outcome, errorCategory, requestId, durationMs, message
  | filter severity in ["WARN", "ERROR", "CRITICAL"] or outcome = "failure"
  | sort @timestamp desc
  | limit 50
  ```
