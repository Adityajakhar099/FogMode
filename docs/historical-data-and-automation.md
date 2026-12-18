# FogMode — Deployment Verification, Historical Data & Automation Audit (Phase 6A)

> **Calibration status:** FogMode's risk score is an **uncalibrated heuristic** (`isCalibratedProbability = false`). No historical railway delay dataset is stored in this repository, and no synthetic scenario is used to claim real-world accuracy.

---

## 1. Deployment Verification (Phase 6A)

### Checks completed from this environment
- **Live HTTP API health (`GET /health`):**
  - Endpoint: `https://9xi29q1tv3.execute-api.ap-south-1.amazonaws.com/health`
  - Result: `{"ok":true,"service":"fogmode"}` (reachable and responding).
- **Frontend dependency audit (`npm audit`):**
  - Production dependencies (`npm audit --omit=dev`): **`0` vulnerabilities**.
  - Dev-only dependencies (`npm audit`): `2` advisories (`1 moderate`, `1 critical` in `esbuild <=0.24.2` / `vite <=6.4.5` dev server). Fixing requires a breaking upgrade to `vite@8.x` (deferred for explicit approval in Phase 6E; does not affect the built static bundle served by Amplify).
- **Git / Amplify branch alignment:**
  - `origin/main` (`f835bbc`) includes Milestones 1–5 plus the 7 RailRadar/Leaflet commits (`2f455b0..f835bbc`).
  - Local `aws` CLI (`2.44.1`) is installed, **but no AWS credentials are configured** (`NoCredentials`).

### Commands to verify AWS state (run after `aws login` or setting credentials)
```powershell
aws cloudformation describe-stacks --stack-name fogmode --region ap-south-1 `
  --query "Stacks[0].{Status:StackStatus,Updated:LastUpdatedTime}"

aws ssm get-parameter --name /fogmode/railradar_api_key --region ap-south-1 `
  --query "Parameter.{Name:Name,Type:Type,Version:Version,LastModified:LastModifiedDate}"

aws amplify list-apps --region ap-south-1 `
  --query "apps[*].{name:name,appId:appId,branch:productionBranch.branchName,status:productionBranch.status,lastDeploy:productionBranch.lastDeployTime}"
```
*(Note: do not pass `--with-decryption` in shared logs; metadata alone confirms whether `/fogmode/railradar_api_key` exists. If it is encrypted with a customer-managed KMS key rather than `aws/ssm`, Lambda IAM roles also need `kms:Decrypt`.)*

---

## 2. Historical Railway Data Sources

### Current state
- **0 historical railway datasets** exist in the repository.
- `src/scenarios/*.json` (7 files) are **synthetic** scenarios for deterministic testing and demos.
- `src/data/timetable_demo.csv` (15 rows) is a **demo** timetable fallback.
- `SnapshotsTable` uses a **3-day TTL** and is not a long-term calibration archive.

### Recommended real-data acquisition paths (no fabricated data)
1. **Self-archived live snapshots (recommended first step):** Enable a DynamoDB Stream on `SnapshotsTable` / `TripsTable` (or a daily scheduled export) writing completed anonymized trip evaluations to an S3 archive bucket (`s3://<bucket>/archive/YYYY/MM/DD/*.jsonl.gz`) before TTL expiry.
2. **Approved third-party / licensed historical API or CSV exports:** Request historical running-status records from an approved Indian Railways data vendor (or verify RailRadar's terms of service before persisting historical records).
3. **Public/academic open datasets:** Only use datasets with clear provenance, licensing, and documented sampling bias; never mix synthetic rows into calibration splits.

### Minimum schema required for Phase 6D calibration
| Column | Type | Notes |
| --- | --- | --- |
| `trip_id` | string | Anonymized journey identifier |
| `train_no` | string | Feeder train number |
| `journey_date` | YYYY-MM-DD | Scheduled departure/arrival date |
| `station` | string | Transfer station code |
| `observed_at_utc` | ISO-8601 | Observation timestamp (for lead-time and staleness calculation) |
| `scheduled_arr_utc` | ISO-8601 | Feeder scheduled arrival |
| `actual_arr_utc` | ISO-8601 | Ground-truth feeder arrival |
| `delay_min` | float | Observed delay at `observed_at_utc` |
| `status` | enum | `RUNNING`, `CANCELLED`, `SHORT_TERMINATED`, `UNKNOWN` |
| `visibility_m` | float (nullable) | Observed/forecast visibility near observation time |
| `leg2_train_no` | string | Connecting train number |
| `leg2_actual_dep_utc` | ISO-8601 (nullable) | Ground-truth connecting train departure |
| `connection_missed` | 0 / 1 | Ground-truth label (`actual_arr + mct > leg2_actual_dep` or disrupted) |

---

## 3. Prediction Pipeline Automation Audit

| Step | Current Mechanism | Gap / Phase 6A Change |
| --- | --- | --- |
| Periodic evaluation | EventBridge Scheduler (`1m` sim, `5m` http, `10m` railradar) | **Fixed in 6A:** Live schedule `EndDate` is now computed from scheduled leg-2 departure + 6h buffer (clamped to `[now + 6h, now + 36h]`), and `TripsTable.expiresAt` is aligned to `max(now + 24h, end_utc + 12h)`. Simulator runs remain at `+6h`. |
| Schedule cleanup | `ActionAfterCompletion: DELETE` + `DELETE /trips/{id}` + evaluator auto-stop | Working as designed. |
| Threshold alerts | `EvaluatorFunction` → SNS (claim-before-send) | Working for R0–R7; platform-change rule planned in Phase 6C. |
| `PATCH` re-evaluation | `PATCH /trips/{id}` updates DynamoDB only | Takes effect on next scheduled tick (not immediately). |
| Long-term archival | Not yet implemented | Requires S3 bucket + stream/export approval in `template.yaml` (Phase 6D/6E). |
