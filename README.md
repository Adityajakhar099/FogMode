# Fog Mode — Intelligent Railway Connection Protection System

**Fog Mode** protects passengers travelling on two-train journeys with one interchange during winter fog. Instead of merely showing one train's delay, Fog Mode continuously computes the **probability of missing the connection** $P(\text{miss})$—accounting for **stale/patchy updates**, **route-aware fog visibility**, **independent connecting-train delays**, and **variable platform-change times**—and proactively alerts the passenger via AWS SNS along with the **next 3 catchable connecting trains**.

---

## Architecture (AWS Serverless — `ap-south-1`)

- **AWS Amplify Hosting:** Mobile-first React + Vite dashboard
- **Amazon API Gateway (HTTP API):** Public REST endpoints (`/trips`, `/trips/{id}`, `/trips/{id}/tick`, `/weather/{station}`, `/scenarios`)
- **AWS Lambda (`TripApi` & `Evaluator`):** Stateless API and periodic risk-evaluation loop
- **Amazon DynamoDB:** `FogTrips` (TTL), `FogSnapshots` (3-day TTL), `FogTimetable`
- **Amazon EventBridge Scheduler:** Per-trip heartbeat that auto-deletes on completion (`ActionAfterCompletion: DELETE`)
- **Amazon SNS:** Proactive email alerts with per-trip filter policies and claim-before-send deduplication
- **Amazon CloudWatch & AWS IAM:** Structured logs, 7-day retention, and least-privilege roles

---

## Quick Start (Local)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -v
```

## Deploy Backend to AWS

```powershell
aws configure          # region: ap-south-1
sam build
sam deploy --guided --stack-name fogmode --region ap-south-1 --capabilities CAPABILITY_IAM
# Seed demo timetable:
python scripts/seed_timetable.py <TimetableTableName> ap-south-1
```

## Teardown

```powershell
sam delete --stack-name fogmode --region ap-south-1
```

---

## Disclaimer
Fog Mode is **advisory only**. Train timetables and default simulator scenarios are illustrative. Live visibility forecasts are sourced from Open-Meteo where enabled. Always verify live running status, platform numbers, and ticket availability on official railway channels.
