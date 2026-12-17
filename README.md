# Fog Mode — Intelligent Railway Connection Protection System

**Live App (AWS Amplify):** https://main.d360c8gxcgo7y0.amplifyapp.com  
**Live Backend API (AWS `ap-south-1`):** https://9xi29q1tv3.execute-api.ap-south-1.amazonaws.com

---

## What Problem Does Fog Mode Solve?
During winter fog across Northern India, train delays cascade and live running updates become patchy or go silent for over an hour. Existing apps only tell you how late **one train** is—they never answer the question that actually matters on a **two-train connecting journey**:

> **“Will I make my connection at the interchange, and if not, what are my next catchable trains?”**

Fog Mode continuously computes the **missed-connection probability** $P(\text{miss})$ using:
- **Two-train probabilistic modeling:** Feeder arrival $(\mu_1, \sigma_1)$ vs. connecting train departure $(\mu_2, \sigma_2)$ and uncertain platform-change time $(m, \sigma_m)$.
- **Stale-data intelligence:** Uncertainty $\sigma$ widens as reports age; hysteresis prevents alert flapping and never steps down without a fresh report ("no news $\neq$ good news").
- **Route-aware fog visibility:** Live hourly visibility forecasts from **Open-Meteo** across corridor stations (e.g., `TDL → ETW → CNB`).
- **Proactive alerting (claim-before-send):** Per-trip **EventBridge Scheduler** + **Lambda** + conditional **DynamoDB** writes + **SNS** email alerts with next-3 catchable alternatives.
- **Focused Grounded Explainer:** Answers passenger questions strictly from verified backend state—never inventing live data.

---

## AWS Serverless Architecture (`ap-south-1`)

![Fog Mode AWS Architecture](docs/architecture.png)

| AWS Service | Role in Fog Mode |
|---|---|
| **AWS Amplify Hosting** | CI/CD hosting + CDN for the mobile-first React + Recharts dashboard |
| **Amazon API Gateway (HTTP API)** | Public REST API (`/trips`, `/trips/{id}/tick`, `/trips/{id}/explain`, `/weather/{station}`, `/scenarios`) with CORS & throttling (`10 req/s`) |
| **AWS Lambda (`TripApi` & `Evaluator`)** | Stateless API + periodic two-train risk evaluation loop (`arm64`, Python 3.12) |
| **Amazon DynamoDB** | `FogTrips` (TTL + optimistic locking), `FogSnapshots` (3-day TTL), `FogTimetable` |
| **Amazon EventBridge Scheduler** | Dynamic per-trip heartbeat with `ActionAfterCompletion: DELETE` |
| **Amazon SNS** | Proactive email alerts with per-trip `FilterPolicy` + separate `OpsAlarmTopic` |
| **Amazon CloudWatch & AWS IAM** | Structured logs (7-day retention), `EvaluatorErrorAlarm`, `FogMode-Dashboard`, least-privilege IAM roles |

---

## Try the 7 Built-In Demo Scenarios
1. **Fog Patch (Silent Feed):** Feeder loses time in dense fog, goes silent for 70 min → warns ~100 min before a naive delay-vs-buffer rule + fires a *Running Blind* alert.
2. **Normal Clear Journey:** Stays `SAFE` with zero unnecessary alerts.
3. **Feeder Train Delay:** Steady delay accumulation crosses `AT_RISK`.
4. **Future Fog Deterioration:** Dense fog ahead raises risk early before delay spikes.
5. **Both Trains Delayed:** Connecting train is also delayed, saving the connection.
6. **Critical Disruption:** Crosses `80%` (`CRITICAL`) and surfaces next-3 backup trains.
7. **Risk Recovery (All Clear):** Fresh updates confirm recovery → hysteresis steps down → sends *All Clear*.

---

## Local Tests, Deploy & Teardown

```powershell
# 1. Run all 18 unit & scenario tests locally (no AWS needed)
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -v

# 2. Deploy / update AWS backend stack (ap-south-1)
powershell -ExecutionPolicy Bypass -File scripts\deploy.ps1 -AlertEmail you@example.com

# 3. Seed demo corridor timetable into DynamoDB
.\.venv\Scripts\python.exe scripts\seed_timetable.py <TimetableTableName> ap-south-1

# 4. Clean teardown after judging
sam delete --stack-name fogmode --region ap-south-1
```

---

## Disclaimer & Data Provenance
Fog Mode is **advisory only**. Default scenarios and demo corridor timetables are illustrative and explicitly tagged (`simulated` / `timetable`). Live visibility forecasts are fetched from **Open-Meteo** (`forecast`). Always confirm live running status, platforms, and seat availability on official railway channels.
