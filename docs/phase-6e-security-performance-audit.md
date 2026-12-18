# FogMode — Phase 6E.5 Security, Performance & Reliability Audit

- **Branch:** `milestone-6/real-world-readiness`
- **Scope:** Full backend (`src/`), infrastructure (`template.yaml`, `amplify.yml`), and frontend (`web/src/`, `web/vite.config.js`).
- **Verdict:** All **Critical, High, and Medium** findings identified across Phases 6E.1–6E.5 have been **fixed** and covered by regression tests. Remaining items are **Low** severity or operational prerequisites.

---

## 1. Findings Fixed (High & Medium)

| ID | Severity | Area | File | Finding | Fix & Verification |
| --- | --- | --- | --- | --- | --- |
| F-1 | **High** | CloudWatch Alarms | `template.yaml` | `TripsTableThrottleAlarm` and `SnapshotsTableThrottleAlarm` queried `AWS/DynamoDB` `ThrottledRequests` with `TableName` only (missing required `Operation` dimension), risking silent `OK` under `notBreaching`. | Replaced with Metric Math `FILL(read_throt, 0) + FILL(write_throt, 0)` over table-level `ReadThrottleEvents` and `WriteThrottleEvents`. Guarded in `tests/test_observability.py`. |
| F-2 | **Medium** | CloudWatch Dashboard | `template.yaml` | Widget 6 queried `ThrottledRequests` and `SystemErrors` with `TableName` only (missing `Operation`). | Switched to `ReadThrottleEvents`, `WriteThrottleEvents`, and `FogMode/Application` `DynamoDBOperationFailure` for all 3 tables. |
| F-3 | **Medium** | Log Redaction | `src/common/observability.py` | `_KV_SECRET_RE` did not redact quoted secrets (e.g. `api_key="secret"` or `{"password": "secret"}`) inside free-text/exception strings. | Updated `_KV_SECRET_RE` to support optional single/double quotes around keys and values. Regression test in `tests/test_observability.py`. |
| F-4 | **Medium** | Session Isolation | `web/src/App.jsx` | `handleSignOut()` and `onUnauthorized()` left `email`, `demoForm.email`, `train1Data`, `train2Data`, and `extraLegs` in React state, risking User A's alert email leaking to User B on a shared browser tab. | Cleared all user/form/hotel/map state in both `handleSignOut()` and `onUnauthorized()`. Regression test in `web/tests/App.test.jsx`. |
| F-5 | **Medium** | Multi-Leg UI Accuracy | `web/src/App.jsx` | When viewing Transfer 2+, status badges, `destArr`, `staleMin`, and `conditionalOnLeg2Schedule` read top-level `trip.*` instead of `activeTrip.*` (displaying Transfer 1's status). | Propagated `leg1Status`, `leg2Status`, `staleMin`, and `conditionalOnLeg2Schedule` onto `activeTrip` and switched card reads to `activeTrip.*`. |
| F-6 | **Medium** | Missing-Data Honesty | `web/src/JourneyMap.jsx` | Train 2 map pin displayed `"On time"` when `muConn == null` or `leg2DataStatus` was `MISSING`/`UNKNOWN`. | Changed to `"Sched."` when `muConn == null` or data status is `MISSING`/`UNKNOWN`. Regression test in `web/tests/JourneyMap.test.jsx`. |
| F-7 | **Medium** | Input DoS / Headers | `src/tripapi/app.py` | No request body size cap before `json.loads` (HTTP API allows 10 MB), no `question` length cap in `/explain`, and `_resp()` omitted `X-Content-Type-Options` and `Cache-Control`. | Added `64 KB` body limit (`413`), `500`-char `question` cap, and `X-Content-Type-Options: nosniff` + `Cache-Control: no-store` headers. Tested in `tests/test_backend_integration_6e3.py`. |
| F-8 | **Medium** | Accessibility | `web/src/App.jsx` | Mode `tablist` lacked `role="tab"`/`aria-selected`; pace `radiogroup` lacked `role="radio"`/`aria-checked`; clickable train cards lacked keyboard focus/`role="button"`; extra-leg text inputs and Ask input lacked `aria-label`; `hotelsError` lacked `role="alert"`. | Added all missing ARIA roles/attributes, keyboard Enter/Space handlers, `aria-label`s, and `role="alert"`. Verified in `web/tests/App.test.jsx`. |
| F-9 | **Medium** | Frontend Bundle Size | `web/vite.config.js` | Single production JS bundle exceeded `500 kB` (`772 kB`), triggering Vite chunk-size warning and forcing full re-download on app updates. | Added `build.rollupOptions.output.manualChunks` splitting `react-vendor`, `charts`, `map`, and `icons`. |

---

## 2. Areas Audited with No High/Medium Defects

- **Authentication & Authorization:** `HttpApi` enforces `CognitoJwt` (`audience` + `issuer`) by default; `TripApiFunction` fails closed when `sub` is missing. `PreventUserExistenceErrors: ENABLED`, `EnableTokenRevocation: true`, access/ID tokens 1h, refresh token 7d. Tokens stored in `sessionStorage` only (never `localStorage`), passwords never persisted.
- **Ownership & Mass Assignment:** `GET`/`PATCH`/`DELETE`/`tick`/`explain` and unknown-station `/hotels?tripId=` enforce `_is_owner` (`403`) plus conditional `attribute_exists(tripId) AND #uid = :uid` on writes. `_patch_trip` uses a strict allowlist (`fog`, `dropFeed`, `dropFeedLeg2`, `useLiveWeather`, `scenario`). `RATELIMIT#*` keys return `404`.
- **XSS & SSRF:** All HTML sinks in `JourneyMap.jsx` use `escapeHtml()`. External hotel websites pass through `getSafeHttpUrl()` (rejecting `javascript:`/`data:`). `HttpProvider` reads its base URL strictly from server env (never from client trip payload). Overpass uses server-resolved coordinates only.
- **CORS:** Restricted in `template.yaml` to the Amplify origin and `http://localhost:5173` (no wildcard `*`).
- **Rate Limiting & Concurrency:** Atomic DynamoDB conditional counters (`attribute_not_exists(#c) OR #c < :limit`) with TTL, excluded from sparse `UserIdIndex` GSI, fail-closed on DynamoDB errors. Evaluator uses optimistic locking (`#version = :expected`). Snapshots use conditional `attribute_not_exists`.
- **Lambda Timeouts & Retries:** `Timeout: 20s`, `MemorySize: 256 MB`, `arm64`, all external HTTP calls have explicit timeouts, multi-leg fetch has bounded parallel deadline (`ThreadPoolExecutor`). `SnsCleanupFunction` uses `ReportBatchItemFailures`, `BisectBatchOnFunctionError: true`, `MaximumRetryAttempts: 3`.
- **Production Frontend Dependencies:** `npm audit --omit=dev` reports **0 vulnerabilities**.

---

## 3. Remaining Low-Severity Observations & Limitations

1. **EventBridge Scheduler `default` group:** Shared at account/region level in `AWS/Scheduler` metrics (IAM already scopes actions to `schedule/default/fog-*`).
2. **CSP & HSTS headers:** Configured at Amplify Console hosting layer rather than Lambda; exact recommended values are documented in [operations-and-runbook.md](operations-and-runbook.md#frontend-aws-amplify--vite).
3. **`ALLOW_USER_PASSWORD_AUTH`:** Enabled on `FogModeUserPoolClient` for the zero-SDK browser client; consider migrating to `USER_SRP_AUTH` if a Cognito SDK is adopted later.
4. **Password policy:** `RequireSymbols: false` (8+ chars, upper, lower, number); acceptable for passenger UX, can be tightened if required.
5. **Minor observability gaps:** `_fetch_extra_legs_parallel()` (legs 3+ `ProviderDataUnavailable`), `sns_filters.py` `"error"` in `tripapi`/`evaluator`, and `HttpProvider`/Overpass latency metrics remain uninstrumented.
6. **Stale hotel/offline state on `handleStopTrip`:** Fixed alongside F-4 (`hotelsData`, `hotelsError`, `selectedTransferIdx`, `offlineMode`, `error` cleared).
