# FogMode — System Architecture & API Reference

> **Status:** Branch `milestone-6/real-world-readiness` (unreleased). Risk scores are **uncalibrated heuristic indicators**, not calibrated probabilities. Inter-station (cross-station) transfer intelligence is intentionally **on hold**; all transfers assume same-station platform changes.

---

## 1. System Architecture

```mermaid
flowchart LR
  User["Passenger Browser (React + Vite)"] -->|HTTPS + JWT| APIGW["API Gateway HTTP API (CognitoJwt)"]
  User -->|SignUp / SignIn / Refresh| Cognito["Amazon Cognito User Pool"]
  APIGW --> TripApi["TripApiFunction (Python 3.12)"]
  TripApi -->|CRUD + UserIdIndex + RATELIMIT#| TripsDB[("DynamoDB TripsTable + TTL + Stream")]
  TripApi -->|Read| SnapsDB[("DynamoDB SnapshotsTable + TTL")]
  TripApi -->|Read| TTDB[("DynamoDB TimetableTable")]
  TripApi -->|Create / Delete fog-*| Sched["EventBridge Scheduler (default group)"]
  TripApi -->|Subscribe / FilterPolicy| SNS["Amazon SNS AlertTopic"]
  TripApi -->|Schedule / Live / Alternatives| RailRadar["RailRadar API (SSM key)"]
  TripApi -->|Nearby lodging (coords only)| Overpass["OSM Overpass API"]
  TripApi -->|Initial / Manual Invoke| Eval["EvaluatorFunction (Python 3.12)"]
  Sched -->|Heartbeat 1m / 5m / 10m| Eval
  Eval -->|Read / Optimistic-Lock Update| TripsDB
  Eval -->|Immutable PutItem (180d TTL)| SnapsDB
  Eval -->|Read| TTDB
  Eval -->|Live status| RailRadar
  Eval -->|Hourly visibility| OpenMeteo["Open-Meteo API"]
  Eval -->|Publish (tripId FilterPolicy)| SNS
  TripsDB -->|REMOVE Stream| Cleanup["SnsCleanupFunction (Python 3.12)"]
  Cleanup -->|Prune FilterPolicy| SNS
  TripApi & Eval & Cleanup -->|Stdout JSON + EMF| CW["CloudWatch Logs, Metrics, Dashboard & 16 Alarms"]
  CW -->|Ops Alarms| OpsSNS["Amazon SNS OpsAlarmTopic"]
```

### Core Backend Modules (`src/`)
| Path | Responsibility |
| --- | --- |
| `src/tripapi/app.py` | HTTP API Lambda handler, JWT claim extraction, ownership checks, validation, DynamoDB rate limiting, trip CRUD, explain, weather/hotel/RailRadar proxies. |
| `src/evaluator/app.py` | Scheduled/manual/creation trip evaluator, multi-leg parallel fetch, risk assessment, platform-change detection (R8), alert rules (R1–R8), SNS publish, immutable prospective snapshots. |
| `src/cleanup/app.py` | DynamoDB Stream handler pruning expired trip IDs from SNS `FilterPolicy` without touching other active trips. |
| `src/common/fogmode_risk.py` | Delay trend estimation (Theil–Sen blend), contradiction/oscillation detection, correlation-aware variance, missing/stale uncertainty, `SAFE`/`WATCH`/`AT_RISK`/`DISRUPTED`/`UNKNOWN` states, alert hysteresis. |
| `src/common/recommend.py` | Backup train normalization, destination filtering, midnight/multi-day rollover, composite heuristic ranking, DynamoDB pagination + demo CSV fallback. |
| `src/common/railradar.py` | RailRadar HTTP client (SSM Parameter Store API key, in-memory TTL cache, non-finite JSON rejection, EMF telemetry). |
| `src/common/weather.py` | Open-Meteo 6-hour IST visibility windowing, route-specific weather separation, station/hour completeness flags (`isPartial`, `coverageWarning`). |
| `src/common/hotels.py` | On-demand OSM Overpass lookup (server-resolved coordinates only, never arbitrary client lat/lon; explicit non-verified availability disclaimer). |
| `src/common/prospective.py` | Immutable prediction snapshot builder and deduplication helper for future predictive validation. |
| `src/common/sns_filters.py` | Per-email SNS subscription management and `tripId` `FilterPolicy` pruning. |
| `src/common/historical_priors.py` | Lazy-loaded, fail-safe runtime lookup for `src/data/historical_priors.json` (hierarchical empirical-Bayes priors fit strictly on `train` split). |
| `src/common/http_retry.py` | Shared bounded HTTP retry with exponential backoff (`429`/`5xx`/`URLError`/`TimeoutError` only; honors `Retry-After`; never retries `400`/`401`/`403`/`404`). |
| `src/common/observability.py` | Structured JSON logging, recursive + regex secret/PII redaction, CloudWatch EMF metric emission (low-cardinality allowlist, fail-safe). |
| `src/common/explainer.py` / `messages.py` | Grounded passenger-facing explanations and SNS alert email templates. |

---

## 2. DynamoDB Data Model (`PAY_PER_REQUEST`)

| Table | Keys | Indexes / Features | Purpose |
| --- | --- | --- | --- |
| `TripsTable` | PK: `tripId` (S) | GSI `UserIdIndex` (PK `userId`), TTL `expiresAt`, Stream `NEW_AND_OLD_IMAGES` | Active/ended trips (2-leg + `legs[]`/`transfers[]` up to 4 legs) plus sparse-excluded `RATELIMIT#{ns}#{user}#{epochMin}` counters. |
| `SnapshotsTable` | PK: `tripId` (S), SK: `ts` (S) | TTL `expiresAt` (default 180d) | Immutable evaluation & prospective prediction snapshots (written with `attribute_not_exists`). |
| `TimetableTable` | PK: `station` (S), SK: `depKey` (S) | — | Station backup timetable (falls back to `src/data/timetable_demo.csv` tagged `isDemo: true`). |

---

## 3. HTTP API Reference

- **Base URL:** `https://<api-id>.execute-api.<region>.amazonaws.com` (output `HttpApiUrl`).
- **Authentication:** API Gateway `CognitoJwt` authorizer (`Authorization: Bearer <accessToken>`), plus fail-closed `sub` extraction inside `TripApiFunction`.
- **Standard response headers:** `Content-Type: application/json`, `X-Content-Type-Options: nosniff`, `Cache-Control: no-store`.
- **CORS:** Restricted to `https://main.d360c8gxcgo7y0.amplifyapp.com` and `http://localhost:5173` (`GET, POST, PATCH, DELETE, OPTIONS`; `content-type, authorization`).
- **Body limits:** Max `64 KB` JSON object (`413` if exceeded, `400` on invalid/non-object JSON). `RATELIMIT#*` IDs always return `404`.
- **Global API Gateway throttle:** `10 req/s` steady, `20` burst.

### Public Routes (no auth)
| Method & Path | Description | Responses |
| --- | --- | --- |
| `GET /health` | Liveness check (`{"ok": true, "service": "fogmode"}`). | `200` |
| `GET /scenarios` | List bundled demo replay scenarios and station catalog. | `200` |

### Protected Routes (JWT required; `401` if missing/invalid)
| Method & Path | Rate Limit / Ownership | Description | Responses |
| --- | --- | --- | --- |
| `GET /trips` | Owner (`UserIdIndex`, bounded pagination) | List authenticated user's trips (rate-limit rows excluded). | `200`, `401` |
| `POST /trips` | `MAX_ACTIVE_TRIPS_PER_USER=5`, `MAX_SNS_TRIPS_PER_EMAIL=5` | Create 2–4 leg trip (`sim`, `http`, or `railradar`), verify email against Cognito if supplied, schedule EventBridge heartbeat, run initial evaluation. | `201`, `400`, `401`, `403`, `413`, `429`, `500` |
| `GET /trips/{id}` | Owner (`403` otherwise) | Fetch trip detail, `snapshots`, `alerts`, `recommendations` (`?transferIndex=0..2` for multi-leg). | `200`, `400`, `401`, `403`, `404` |
| `PATCH /trips/{id}` | Owner | Update allowlisted fields only: `fog`, `dropFeed`, `dropFeedLeg2`, `useLiveWeather`, `scenario`. | `200`, `400`, `401`, `403`, `404` |
| `DELETE /trips/{id}` | Owner | Mark trip `ENDED`, delete EventBridge schedule, prune SNS `FilterPolicy`. | `200`, `401`, `403`, `404` |
| `POST /trips/{id}/tick` | Owner | Trigger manual evaluation tick. | `200`, `401`, `403`, `404` |
| `POST /trips/{id}/explain` | Owner | Ask grounded question (`question` capped at 500 chars). | `200`, `400`, `401`, `403`, `404` |
| `GET /weather/{station}` | Auth required | Live Open-Meteo corridor visibility & fog classification (`2–10` alnum station). | `200`, `400`, `401` |
| `GET /railradar/train/{number}` | Atomic DDB per-user limit (`?live=1` optional) | Fetch train schedule and optional live running summary (`3–10` alnum). | `200`, `400`, `401`, `404`, `429` |
| `GET /hotels/{station}` | Atomic DDB per-user limit; `tripId` ownership checked for non-catalog stations | Nearby OSM Overpass lodging (`?tripId=&radius=&limit=`). Server resolves coordinates only. | `200`, `400`, `401`, `403`, `404`, `429` |

---

## 4. Related Documentation
- [Authentication & Cognito Setup](phase-6b-auth-setup.md)
- [Historical Data & Automation](historical-data-and-automation.md)
- [Phase 6D Prospective Validation](phase-6d-prospective-validation.md)
- [Phase 6E.1 CloudWatch Monitoring](phase-6e-cloudwatch-monitoring.md)
- [Phase 6E.5 Security, Performance & Reliability Audit](phase-6e-security-performance-audit.md)
- [Real-World Readiness Report & Capability Matrix](real-world-readiness-report.md)
- [Operations, Deployment & Runbook](operations-and-runbook.md)
