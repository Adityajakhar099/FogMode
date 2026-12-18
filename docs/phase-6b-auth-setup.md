# Phase 6B — Cognito Authentication, Hardening & AWS Setup Guide

This document describes the manual AWS configuration, hardening architecture, migration strategy, and remaining risks for Phase 6B and 6B.1. **No AWS resources have been deployed and no production data has been modified.**

## 1. Summary of Infrastructure Changes (`template.yaml`)

- **Amazon Cognito User Pool (`FogModeUserPool`)**
  - Email-based sign-in and automatic email verification (`UsernameAttributes: [email]`, `AutoVerifiedAttributes: [email]`).
  - Password policy: minimum 8 characters, requiring uppercase, lowercase, and at least one number.
  - Account recovery via `verified_email`.
- **Cognito App Client (`FogModeUserPoolClient`)**
  - Public SPA client (`GenerateSecret: false`), `PreventUserExistenceErrors: ENABLED`, `EnableTokenRevocation: true`.
  - Flows: `ALLOW_USER_PASSWORD_AUTH`, `ALLOW_USER_SRP_AUTH`, `ALLOW_REFRESH_TOKEN_AUTH`.
  - Token lifetimes: access/ID token `1 hour`, refresh token `7 days`.
- **API Gateway HTTP API JWT Authorizer (`CognitoJwt`)**
  - Configured as `DefaultAuthorizer` on `HttpApi`, reading `$request.header.Authorization`.
  - `GET /health` and `GET /scenarios` explicitly specify `Auth: { Authorizer: NONE }`.
  - `authorization` added to CORS `AllowHeaders`. `AllowOrigins` is restricted to `https://main.d360c8gxcgo7y0.amplifyapp.com` (no wildcard).
  - All private/quota-sensitive routes (`GET/POST /trips`, `GET/PATCH/DELETE /trips/{id}`, `tick`, `explain`, `GET /weather/{station}`, `GET /railradar/train/{number}`) inherit `CognitoJwt` and return `401` without a valid token.
- **DynamoDB `TripsTable` GSI (`UserIdIndex`) & Stream**
  - Partition key: `userId` (`S`), `ProjectionType: ALL` (sparse: rows without `userId`, such as internal `RATELIMIT#` counters, are never projected).
  - Used for per-user trip listing (`GET /trips`) and paginated enforcement of `MAX_ACTIVE_TRIPS_PER_USER`.
  - `StreamSpecification: { StreamViewType: OLD_IMAGE }` enabled so expired TTL-deleted trips trigger automated SNS cleanup.
- **SNS Cleanup Lambda (`SnsCleanupFunction`, `src/cleanup/app.py`)**
  - Triggered by `TripsTable` DynamoDB Stream (`StartingPosition: TRIM_HORIZON`, `BatchSize: 10`, `MaximumRetryAttempts: 3`, `BisectBatchOnFunctionError: true`, `FunctionResponseTypes: [ReportBatchItemFailures]`).
  - Event source mapping `FilterCriteria` restricts invocations to `REMOVE` events whose `tripId` does **not** begin with `RATELIMIT#`.
  - Log group: `SnsCleanupLogGroup` (`RetentionInDays: 7`).
- **IAM & Environment Variables**
  - `TripApiFunction`: `AUTH_REQUIRED: 'true'`, `COGNITO_USER_POOL_ID: !Ref FogModeUserPool`, `MAX_ACTIVE_TRIPS_PER_USER: '5'`, `MAX_SNS_TRIPS_PER_EMAIL: '5'`. Already holds `DynamoDBCrudPolicy` on `TripsTable` (includes `dynamodb:UpdateItem` for atomic rate-limit counters; no extra IAM permission required).
  - `EvaluatorFunction`: granted `sns:ListSubscriptionsByTopic`, `sns:GetSubscriptionAttributes`, and `sns:SetSubscriptionAttributes` scoped to `!Ref AlertTopic` so finished simulation trips prune their `tripId`.
  - `SnsCleanupFunction`: granted **only** `sns:ListSubscriptionsByTopic`, `sns:GetSubscriptionAttributes`, and `sns:SetSubscriptionAttributes` scoped to `!Ref AlertTopic` (AWS SAM automatically attaches DynamoDB Stream read permissions — `GetRecords`, `GetShardIterator`, `DescribeStream`, `ListStreams` — for the `Type: DynamoDB` event source).

## 2. Pre-Deployment Checklist

1. **Deploy the updated SAM stack** (requires valid AWS credentials):
   ```powershell
   sam build
   sam deploy
   ```
   Wait for `TripsTable` `UserIdIndex` GSI creation to reach `ACTIVE`.

2. **Record the stack outputs:** `CognitoUserPoolId`, `CognitoUserPoolClientId`, `CognitoRegion`.

3. **Configure AWS Amplify environment variables** and trigger a rebuild:
   - `VITE_API_URL` — HTTP API invoke URL
   - `VITE_COGNITO_REGION` — `CognitoRegion` output
   - `VITE_COGNITO_CLIENT_ID` — `CognitoUserPoolClientId` output

4. **Cognito email delivery:** Cognito's built-in email sender has a low daily sandbox quota. For production traffic, attach an Amazon SES verified identity via `FogModeUserPool.Properties.EmailConfiguration`.

5. **Configure security response headers (CSP) in Amplify** (see Section 7).

## 3. SNS `FilterPolicy` Cleanup & Isolation (`src/common/sns_filters.py`)

All passengers share one `AlertTopic` partitioned by `MessageAttributes.tripId`.

- On `POST /trips` (with email): `ensure_email_subscription` verifies the address matches the authenticated user's verified email (via JWT `email` claim or `cognito-idp:GetUser(AccessToken=...)` when `COGNITO_USER_POOL_ID` is set), enforces `MAX_SNS_TRIPS_PER_EMAIL` (ignoring `__none__`), and appends `tripId`.
- On `DELETE /trips/{id}`, when `evaluator/app.py` marks a simulation `ENDED` (`finished_sim`), and when `SnsCleanupFunction` (`src/cleanup/app.py`) receives a DynamoDB Stream `REMOVE` event (such as TTL expiration): `remove_trip_from_email_subscription` removes **only** the ended/expired `tripId`, leaving all other active `tripId`s intact.
- **Idempotency & retries:** Repeated cleanup (e.g., `DELETE` followed later by TTL deletion, or stream replay) returns `"not_present"` without issuing `SetSubscriptionAttributes`. Transient SNS `ClientError`s are returned in `batchItemFailures` so only the failed record is retried (up to 3 times with batch bisection).
- **Why `__none__` sentinel instead of `{}` or `[]`:**
  - `FilterPolicy: {"tripId": []}` is rejected by Amazon SNS (`InvalidParameterException`).
  - `FilterPolicy: {}` removes filtering entirely and would broadcast **every** user's alerts to that subscriber.
  - Writing `{"tripId": ["__none__"]}` (which cannot match any 32-char hex UUID `tripId`) keeps the confirmed email subscription silent without leaking alerts or forcing the user to re-click the SNS confirmation email on their next trip.
- **TTL timing note:** AWS DynamoDB deletes TTL-expired items asynchronously (typically within 48 hours of `expiresAt`). Live trips are pruned as soon as DynamoDB emits the `REMOVE` record; explicit *End Journey* (`DELETE`) prunes immediately.

## 4. RailRadar Rate Limiting (Atomic DynamoDB Counter)

- `_check_railradar_rate_limit(user_id)` enforces `20` requests per fixed 1-minute UTC epoch bucket per authenticated user atomically across **all** concurrent Lambda instances using the existing `TripsTable` (no Redis/ElastiCache required):
  - Key: `tripId = "RATELIMIT#railradar#{sanitizedUserId}#{epochMinute}"` (non-`[A-Za-z0-9._-]` characters replaced with `_` to prevent `#` delimiter collisions).
  - Update expression: `SET #ttl = if_not_exists(#ttl, :ttl), #rk = :rk ADD #c :one` with `:ttl = (epochMinute + 2) * 60` and `:rk = "rate_limit"`.
  - Condition expression: `attribute_not_exists(#c) OR #c < :limit`.
  - **Isolation:** `userId` is deliberately omitted so counter rows are never projected into the sparse `UserIdIndex` GSI. `_query_user_trips` also filters out `RATELIMIT#` / `recordKind == "rate_limit"`, and `handler()` returns `404` for any `/trips/{id}` starting with `RATELIMIT#`.
  - **Fail-closed:** Non-conditional DynamoDB errors (e.g., throttling) return `False` (rate-limited) and log only `errCode`.
  - **Enforced on:** `GET /railradar/train/{number}` (`429`), `POST /trips` when `provider == "railradar"` (`429`, after train-number and active-trip quota checks), and `GET /trips/{id}` / `POST /trips/{id}/explain` live backup lookups (graceful fallback to timetable data with a warning).
- **Fixed-window note:** A user could make 20 requests at `:59` and 20 at `:01` (40 across a 2-second boundary). API Gateway `DefaultRouteSettings` (`ThrottlingRateLimit: 10`, `ThrottlingBurstLimit: 20`) caps burst spikes.

## 5. Legacy Trips Without `userId` — Safe Migration / Backfill Strategy

Pre-Phase-6B rows in `TripsTable` lack a `userId` attribute. Under `AUTH_REQUIRED=true`, `TripApiFunction` fails closed and returns `403 Forbidden` for any user attempting to read or modify them.

### Recommended strategy (no production data modified)
1. **Default — let ephemeral trips expire naturally:** Most trips carry `expiresAt` TTL (`+6h` to `+36h`). If no active legacy trips need to survive cutover, simply deploy during a low-traffic window and allow DynamoDB TTL to remove legacy rows automatically (typically within 48 hours).
2. **Optional audited backfill (if active trips must be preserved):**
   - **Step A (Read-only inventory):** Run a one-off script with `ProjectionExpression="tripId, email, #s, expiresAt"` and `FilterExpression="attribute_not_exists(userId)"` to count affected rows without printing/storing PII unnecessarily.
   - **Step B (Dry-run matching):** Only match rows where `email` is non-empty against Cognito `ListUsers(Filter='email = "..."')` where `email_verified == "true"` and **exactly 1** Cognito user matches.
   - **Step C (Conditional write):** Backfill `userId = sub` with `ConditionExpression="attribute_not_exists(userId)"` (never overwrite an existing owner).
   - **Step D (Unmatched / anonymous rows):** **Never** assign a shared/default owner or guess from unverified fields. Leave them unowned so they remain blocked (`403`) until TTL expiration, or mark `status = "ENDED"` and delete their EventBridge schedule (`fog-{tripId}`) after notifying operators.

## 6. Session Lifecycle, Logout & Token Validation Notes

- **Token storage:** `web/src/auth.js` stores `accessToken`, `idToken`, `refreshToken`, `expiresAtMs`, `email`, and `sub` in `sessionStorage` only (cleared when the tab/window closes; never in `localStorage`; passwords are never stored).
- **Offline trip cache (`localStorage`):** Only stores non-secret trip payload. Restore is gated on `!authConfigured || session` and verifies `cached.trip.userId === session.sub`. Cleared on sign-in, sign-out, owner mismatch, and `401`.
- **Concurrent refresh:** `refreshSession()` deduplicates concurrent in-flight `REFRESH_TOKEN_AUTH` calls via a shared promise and clears the session if refresh fails.
- **Logout:** `signOut()` clears `sessionStorage` first, calls `GlobalSignOut`, and falls back to `RevokeToken` on the `refreshToken` if `GlobalSignOut` fails (e.g., when the access token has already expired).
- **401 handling:** `api.js` strips query strings before checking `PUBLIC_PATHS` (`/health`, `/scenarios`), never sends `Authorization` to public routes, and calls `onUnauthorized()` on `401` for protected routes only.
- **Handler registration ordering:** `App.jsx` registers `setAuthHandlers` in the first `useEffect`, ahead of mount and polling effects.
- **Access token vs. ID token (`token_use`):** API Gateway `CognitoJwt` accepts both Cognito access tokens (`client_id`) and ID tokens (`aud`) signed by `FogModeUserPool`. Both are trusted; the frontend sends the `accessToken`.

## 7. Frontend XSS Audit & Recommended Content Security Policy (CSP)

- **Audit finding (fixed in 6B.1):** `web/src/JourneyMap.jsx` previously interpolated upstream RailRadar/trip strings into HTML strings passed to Leaflet `L.divIcon`, `.bindPopup()`, and `.bindTooltip()`. All dynamic values are now escaped through `escapeHtml()` (`web/src/helpers.js`). No `dangerouslySetInnerHTML`, `innerHTML`, `eval`, or `document.write` calls exist in `web/src/`.
- **Recommended Amplify `customHttp.yml` headers** (adjust `connect-src` if using a custom API domain or non-`ap-south-1` region):
  ```yaml
  customHeaders:
    - pattern: '**/*'
      headers:
        - key: Strict-Transport-Security
          value: 'max-age=31536000; includeSubDomains'
        - key: X-Content-Type-Options
          value: nosniff
        - key: X-Frame-Options
          value: DENY
        - key: Referrer-Policy
          value: strict-origin-when-cross-origin
        - key: Permissions-Policy
          value: 'camera=(), microphone=(), geolocation=()'
        - key: Content-Security-Policy
          value: >-
            default-src 'self';
            script-src 'self';
            style-src 'self' 'unsafe-inline';
            img-src 'self' data: https://tile.openstreetmap.org https://*.tiles.openrailwaymap.org;
            connect-src 'self' https://*.execute-api.ap-south-1.amazonaws.com https://cognito-idp.ap-south-1.amazonaws.com;
            font-src 'self';
            object-src 'none';
            base-uri 'self';
            frame-ancestors 'none';
  ```
  *Note:* `'unsafe-inline'` in `style-src` is required because Leaflet applies inline CSS transforms/styles to map panes and markers. `script-src` remains strictly `'self'` (no `'unsafe-inline'` or `'unsafe-eval'`).

## 8. Remaining Unresolved Risks

- **No AWS WAF:** Public `/health` and `/scenarios` rely on API Gateway route throttling only.
- **DynamoDB TTL deletion lag:** Expired live trips without explicit `DELETE` are pruned automatically by `SnsCleanupFunction` once DynamoDB TTL removes them (AWS SLA: typically within 48 hours of `expiresAt`).
- **Fixed-window rate-limit boundary:** Per-minute epoch buckets allow up to `2x` the limit across a minute boundary (bounded by API Gateway burst throttling).
- **SNS `FilterPolicy` concurrent read-modify-write:** `ensure_email_subscription` and `remove_trip_from_email_subscription` read and rewrite the `FilterPolicy` without a version lock (SNS provides no optimistic lock on `SetSubscriptionAttributes`). Two simultaneous `POST`/`DELETE` calls for the exact same email could race; in practice `BatchSize: 10` on the single shard stream processes removals sequentially.
- **No forgot-password UI or MFA flow:** Sign-in, sign-up, and email verification are implemented; password reset and MFA remain future enhancements.
- **SPA `sessionStorage` trade-off:** Any future XSS bug could read tokens from `sessionStorage`; deploy with the strict CSP above and keep dependencies patched.
- **Unvalidated live stack:** `template.yaml` has not been run through `sam validate` or deployed (no local AWS credentials; deployment paused).
