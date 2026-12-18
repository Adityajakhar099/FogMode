# FogMode — Operations, Deployment & Runbook

---

## 1. Risk Methodology & Limitations

- **Uncalibrated heuristic:** `fogmode_risk.py` computes a normal-tail exceedance score over projected feeder delay (`mu`, `sigma`), connecting-train delay (`muConn`, `sigmaConn`), optional caller-supplied correlation `rho` in `[-1, 1]` (`Var(D1 - D2) = sigma1² + sigma2² - 2*rho*sigma1*sigma2`, clamped non-negative), scheduled gap, and pace-adjusted minimum connection time (`mctMin`). It is **not** calibrated against historical FogMode prediction-outcome pairs.
- **States:** `SAFE`, `WATCH`, `AT_RISK`, `DISRUPTED` (cancelled or disrupting short-termination; never treated as ordinary delay), and `UNKNOWN` (missing/invalid/insufficient data).
- **Missing & stale data:** Missing connecting-train data is never interpreted as zero delay; it is flagged explicitly (`conditionalOnLeg2Schedule`, `leg2DataStatus: MISSING`). Stale-data uncertainty is monotonic and bounded, using the worst freshness across both trains.
- **Anomalies & trends:** Duplicate-timestamp conflicts, implausible jumps, and oscillating reports trigger conservative deduplication, widen `sigma_conflict` (with a bounded floor for status-only conflicts), suppress optimistic recovery extrapolation, and require 3 post-anomaly consistent observations to clear.
- **Multi-leg journeys (up to 4 legs / 3 transfers):** Each transfer is evaluated independently; `overallState` / `overallRiskScore` is a worst-transfer heuristic, not a joint probability.
- **Alert rules:** `R1` escalation, `R2`/`R3` sustained/updated risk, `R4`/`R5` disruption/reason change, `R6` all-clear (requires fresh, verified `SAFE` across all relevant transfers), `R7` `UNKNOWN` advisory, `R8` confirmed live platform change (baseline established from first valid `observed` live reading; scheduled vs. live difference alone never triggers `R8`).
- **Inter-station transfers:** Intentionally **on hold**. Same-station MCT only.

---

## 2. Data Sources & Provider Configuration

| Provider | Purpose | Auth / Config | Live Guarantees |
| --- | --- | --- | --- |
| **RailRadar** | Train schedules, live running status, trains-between-stations alternatives | SSM Parameter Store `/fogmode/railradar_api_key` (or env `RAILRADAR_API_KEY`) | Third-party feed; cached in memory; backup candidate live status is not fetched per option (labeled unverified). |
| **Open-Meteo** | Hourly visibility forecast (next 6 IST hours, route-specific) | No API key required | Forecast, not runway/station sensor. Partial windows emit `isPartial: true` and `coverageWarning`. |
| **OSM Overpass** | Nearby lodging locations (`GET /hotels/{station}`) | No API key (`OVERPASS_URLS` comma-separated mirror list or `OVERPASS_URL` override) | **Locations only.** Default failover: `overpass-api.de`, `overpass.private.coffee`, `maps.vk.com` (`5s` per mirror, `14s` total budget, exact-equality query, 6h cache). Whitelist-only mirrors (e.g. `overpass.openstreetmap.fr`) are excluded by default. Live room availability, prices, and booking status are **not** verified. |
| **Demo Simulator & CSV** | Fast-forward replay scenarios (`src/data/scenarios/`) & `timetable_demo.csv` | Bundled | Explicitly labeled `Demo — not live` / `isDemo: true`. Never treated as real-world validation. |
| **Historical Parquet** | Offline validation (`pjay-in/indian-railways-delays`, config `2026-10-10_`, CC BY 4.0) | Offline dev only (`tools/historical_validation/`) | Excluded from Lambda bundle and git. See [phase-6d-14-day-analysis.md](phase-6d-14-day-analysis.md). |

---

## 3. AWS Deployment & Configuration

### Prerequisites
- AWS CLI configured with credentials and permissions for CloudFormation, SAM, Lambda, API Gateway, DynamoDB, Cognito, SNS, EventBridge Scheduler, IAM, SSM, and CloudWatch.
- RailRadar API key stored in SSM Parameter Store (`SecureString` at `/fogmode/railradar_api_key`) if using live mode.
- A monitored ops email address for `AlertEmail` (must click AWS's SNS confirmation link after deploy).

### Backend (AWS SAM)
```powershell
$env:SAM_CLI_TELEMETRY = 0
sam validate -t template.yaml --region ap-south-1
sam build
sam deploy --guided --region ap-south-1 --parameter-overrides AlertEmail=ops@example.com
```
Key optional parameters in `template.yaml`: `LogRetentionDays` (`30`), `SnapshotRetentionDays` (`180`), `SnapshotIntervalMinutes`, `LambdaErrorThreshold` (`1`), `LambdaDurationWarningMs` (`12000`), `Api5xxThreshold` (`5`), `ApiLatencyMsThreshold` (`5000`), `ProviderFailureThreshold` (`5`), `EvaluationFailureThreshold` (`3`).

### Frontend (AWS Amplify / Vite)
Set environment variables in Amplify Console (or local `web/.env.local`):
- `VITE_API_URL` = `HttpApiUrl` stack output
- `VITE_COGNITO_REGION` = e.g. `ap-south-1`
- `VITE_COGNITO_CLIENT_ID` = `CognitoUserPoolClientId` stack output

Build is defined in `amplify.yml` (`npm ci` → `npm run build`, artifact `web/dist`).

Recommended HTTP security headers (configure in Amplify Console Custom Headers):
- `Strict-Transport-Security: max-age=31536000; includeSubDomains`
- `X-Content-Type-Options: nosniff`
- `X-Frame-Options: DENY`
- `Referrer-Policy: strict-origin-when-cross-origin`
- `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: https://*.tile.openstreetmap.org https://*.tiles.openrailwaymap.org; connect-src 'self' https://*.execute-api.ap-south-1.amazonaws.com https://cognito-idp.ap-south-1.amazonaws.com; frame-ancestors 'none'`

---

## 4. Local Testing Instructions

All local tests run offline against mocked AWS/external services and require **zero AWS credentials**.

```powershell
# Python full test suite (pytest via Python 3.12 venv)
.\.venv\Scripts\python.exe -m pytest -q

# Optional live external provider tests (requires network; RailRadar also requires RAILRADAR_API_KEY)
$env:FOGMODE_RUN_LIVE_TESTS = "1"; .\.venv\Scripts\python.exe -m pytest -m live -v

# Python bytecode compilation (all .py under src, tests, tools)
$files = Get-ChildItem -Path src,tests,tools -Filter *.py -Recurse | Where-Object { $_.FullName -notmatch '__pycache__' } | ForEach-Object { $_.FullName }
.\.venv\Scripts\python.exe -m py_compile $files

# Frontend unit (node:test) + React component (Vitest) tests
npm.cmd --prefix web test

# Production frontend build
npm.cmd --prefix web run build

# SAM template validation
$env:SAM_CLI_TELEMETRY = 0; sam validate -t template.yaml --region ap-south-1

# Dependency security audit (production frontend deps)
npm.cmd --prefix web audit --omit=dev
```

---

## 5. Operational Runbook & Troubleshooting

- **Alarms firing on `OpsAlarmTopic`:**
  1. `EvaluatorErrorAlarm` / `TripApiErrorAlarm` / `SnsCleanupErrorAlarm`: query CloudWatch Logs Insights for `severity in ["ERROR","CRITICAL"]` grouped by `operation` and `errorCategory` (see [phase-6e-cloudwatch-monitoring.md](phase-6e-cloudwatch-monitoring.md#8-troubleshooting)).
  2. `RailRadarFailureAlarm`: verify SSM parameter `/fogmode/railradar_api_key` exists and check RailRadar upstream status; trips automatically degrade to `UNKNOWN` (never `SAFE`).
  3. `OpenMeteoFailureAlarm`: Open-Meteo unreachable; trips fall back to preset fog with `weatherIsPartial: true`.
  4. `TripsTableThrottleAlarm` / `SnapshotsTableThrottleAlarm`: tables use `PAY_PER_REQUEST`; inspect for hot-partition `tripId` or unexpected `RATELIMIT#` spikes and verify `TTL` is enabled.
  5. `SchedulerExecutionFailureAlarm`: inspect `default` group in EventBridge Scheduler for `fog-*` target errors or dropped invocations (note non-FogMode workloads in `default` also share this metric).
  6. `SnsDeliveryFailureAlarm`: check `AlertTopic` delivery status and unconfirmed/bounced email endpoints.
- **401 Unauthorized loops in frontend:** Confirm `VITE_COGNITO_CLIENT_ID` and `VITE_COGNITO_REGION` match the deployed `HttpApi` JWT authorizer `audience` and `issuer`. Confirm system clock skew is minimal.
- **Custom EMF metrics missing:** Trigger a trip creation or tick, confirm a single-line JSON log containing `"_aws"` exists in `/aws/lambda/<fn>`, and wait 1–2 minutes for ingestion into `FogMode/Application`.
- **Dashboard replacement on deploy:** `FogModeDashboard` was renamed to `!Sub '${AWS::StackName}-Dashboard'`; CloudFormation replaces the dashboard resource once on the first deploy of this branch (no data loss).

---

## 6. Known Limitations & Outstanding Deployment Prerequisites

1. **Not yet deployed:** Milestones 1–6 (including Cognito auth, `UserIdIndex` GSI, multi-leg `legs[]`/`transfers[]`, prospective snapshots, `SnsCleanupFunction`, and Phase 6E.1 CloudWatch alarms/dashboard) are not active in AWS until `sam deploy` and Amplify publish run.
2. **Legacy trips without `userId`:** Existing trips created before Phase 6B are inaccessible when auth is enabled (fail-closed). Backfill strategy is documented in [phase-6b-auth-setup.md](phase-6b-auth-setup.md).
3. **Prospective calibration pending:** Real-world calibration requires collecting live prospective snapshots over time and matching them against actual outcomes using `tools/historical_validation/`.
4. **Shared `default` schedule group:** EventBridge Scheduler metrics cannot isolate `fog-*` schedules from unrelated schedules in `default` without introducing a dedicated `ScheduleGroup`.
5. **Amplify CSP headers & `AlertEmail`:** Must be configured manually in Amplify Console and confirmed via SNS email link after deploy.
6. **RailRadar API key:** Must be provisioned in SSM Parameter Store for live train tracking.
