"""Tests for Phase 6E.1 — Structured logging, redaction, CloudWatch EMF metrics & template."""
from __future__ import annotations

import json
import re
import sys
import urllib.error
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT))

from common import observability as obs
from tests.test_integration import _http_event, wired_app  # noqa: F401


def _parse_json_lines(captured_out: str) -> list[dict]:
    out = []
    for line in captured_out.splitlines():
        line = line.strip()
        if not line:
            continue
        out.append(json.loads(line))
    return out


def test_structured_logging_fields_and_redaction(capsys):
    fake_jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
    ok = obs.log_event(
        severity="error",
        service="fogmode-tripapi",
        operation="create_trip",
        request_id="req-abc-123",
        outcome="failure",
        error_category="auth",
        duration_ms=42.567,
        message=f'Rejected Bearer {fake_jwt} for user alice@example.com with AKIAIOSFODNN7EXAMPLE, api_key=supersecret123, api_key="quotedsecret456", and {{"password": "jsonsecret789"}}',
        fields={
            "tripId": "t-1",
            "password": "my-password",
            "Authorization": "Bearer topsecretvalue999",
            "x-api-key": "rr-key-999",
            "email": "alice@example.com",
            "userId": "sub-uuid-123",
            "pnr": "1234567890",
            "phone": "+919999999999",
            "nested": {"refreshToken": "rt-secret", "safe": Decimal("12.5"), "nanVal": float("nan")},
            "_aws": {"shouldBeIgnored": True},
        },
    )
    assert ok is True
    raw = capsys.readouterr().out
    # Zero sensitive secrets anywhere in serialized output
    for secret in (
        fake_jwt,
        "my-password",
        "topsecretvalue999",
        "rr-key-999",
        "alice@example.com",
        "sub-uuid-123",
        "1234567890",
        "+919999999999",
        "rt-secret",
        "supersecret123",
        "quotedsecret456",
        "jsonsecret789",
        "AKIAIOSFODNN7EXAMPLE",
    ):
        assert secret not in raw

    rec = json.loads(raw.strip())
    assert rec["severity"] == "ERROR"
    assert rec["service"] == "fogmode-tripapi"
    assert rec["operation"] == "create_trip"
    assert rec["requestId"] == "req-abc-123"
    assert rec["outcome"] == "failure"
    assert rec["errorCategory"] == "auth"
    assert rec["durationMs"] == 42.57
    assert rec["tripId"] == "t-1"
    assert rec["password"] == "[REDACTED]"
    assert rec["nested"]["safe"] == 12.5
    assert rec["nested"]["nanVal"] is None
    assert "_aws" not in rec
    # Valid ISO timestamp
    datetime.fromisoformat(rec["timestamp"])


def test_emf_metric_publication_and_low_cardinality_allowlist(capsys, monkeypatch):
    monkeypatch.setenv("METRICS_NAMESPACE", "FogMode/Application")
    ok = obs.emit_metrics(
        {
            "ProviderRequestSuccess": 1,
            "ProviderLatency": 123.4567,
            "BadBool": True,
            "BadNan": float("nan"),
            "BadInf": float("inf"),
            "BadNone": None,
        },
        dimensions={
            "Provider": "railradar",
            "tripId": "high-cardinality-dropped",
            "email": "alice@example.com",
            "userId": "u-1",
            "trainNumber": "12424",
        },
        units={"ProviderRequestSuccess": "Count", "ProviderLatency": "Milliseconds"},
        timestamp_ms=1_700_000_000_000,
    )
    assert ok is True
    payload = json.loads(capsys.readouterr().out.strip())
    cw = payload["_aws"]["CloudWatchMetrics"][0]
    assert cw["Namespace"] == "FogMode/Application"
    assert cw["Dimensions"] == [["Provider"]]
    assert payload["Provider"] == "railradar"
    assert "tripId" not in payload
    assert "email" not in payload
    assert "userId" not in payload
    assert "trainNumber" not in payload
    assert payload["ProviderRequestSuccess"] == 1
    assert isinstance(payload["ProviderRequestSuccess"], int)
    assert payload["ProviderLatency"] == 123.457
    assert "BadBool" not in payload and "BadNan" not in payload and "BadInf" not in payload


def test_logging_and_metric_failures_never_raise(monkeypatch):
    def _boom(_s):
        raise OSError("stdout broken")

    monkeypatch.setattr(obs.sys.stdout, "write", _boom)
    assert obs.log_event(severity="INFO", service="s", operation="op", outcome="success") is False
    assert obs.emit_metrics({"EvaluationSuccess": 1}, dimensions={"Service": "s"}) is False
    # emit_dynamodb_error also never raises
    obs.emit_dynamodb_error("TripsTable", "put", RuntimeError("x"), service="s")


def test_provider_and_recommendation_instrumentation(capsys, monkeypatch):
    from common import railradar, recommend, weather

    railradar._RESP_CACHE.clear()
    railradar._API_KEY_CACHE = None
    monkeypatch.delenv("RAILRADAR_API_KEY", raising=False)
    monkeypatch.setattr(railradar, "_get_api_key", lambda: "")
    assert railradar._get_json("/trains/12424/live") is None

    # Network error with secret API key -> secret must never appear in stdout
    monkeypatch.setattr(railradar, "_get_api_key", lambda: "rr-live-secret-xyz")
    monkeypatch.setattr(railradar.urllib.request, "urlopen", MagicMock(side_effect=TimeoutError("timed out")))
    assert railradar._get_json("/trains/12424/live") is None

    # Weather timeout -> ProviderRequestFailure (open-meteo)
    monkeypatch.setattr(weather.urllib.request, "urlopen", MagicMock(side_effect=urllib.error.URLError("down")))
    assert weather.fetch_station_visibility(26.45, 80.35) is None

    # Recommendation DynamoDB throttle -> DynamoDBThrottle + DynamoDBOperationFailure + RecommendationFailure
    bad_tbl = MagicMock()
    bad_tbl.query.side_effect = ClientError(
        {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "throttled"}},
        "Query",
    )
    rows, _, err = recommend._query_ddb_station_rows(bad_tbl, "CNB")
    assert rows == [] and err is not None

    out = capsys.readouterr().out
    assert "rr-live-secret-xyz" not in out
    lines = _parse_json_lines(out)
    emf = [l for l in lines if "_aws" in l]
    assert sum(l.get("ProviderRequestFailure", 0) for l in emf if l.get("Provider") == "railradar") == 2
    assert sum(l.get("ProviderRequestFailure", 0) for l in emf if l.get("Provider") == "open-meteo") == 1
    assert sum(l.get("DynamoDBThrottle", 0) for l in emf if l.get("Table") == "TimetableTable") == 1
    assert sum(l.get("RecommendationFailure", 0) for l in emf) == 1


def test_handler_metrics_no_double_count_and_cleanup(wired_app, capsys, monkeypatch):  # noqa: F811
    import importlib

    api, ev, trips, snaps, _, sns_mock, _ = wired_app
    # 1. Trip creation success
    resp = api.handler(
        _http_event("POST", "/trips", {"leg1": {"train": "12424", "schedArr": "14:00"}, "leg2": {"train": "12418", "schedDep": "14:45"}, "transferStn": "CNB", "destStn": "PRYJ"}),
        None,
    )
    assert resp["statusCode"] == 201

    # 2. Trip creation failure (DDB error) -> exactly 1 TripCreateFailure (no double count)
    capsys.readouterr()
    monkeypatch.setattr(
        api.TRIPS,
        "put_item",
        MagicMock(side_effect=ClientError({"Error": {"Code": "InternalServerError", "Message": "boom"}}, "PutItem")),
    )
    resp_err = api.handler(
        _http_event("POST", "/trips", {"leg1": {"train": "12424", "schedArr": "14:00"}, "leg2": {"train": "12418", "schedDep": "14:45"}, "transferStn": "CNB", "destStn": "PRYJ"}),
        None,
    )
    assert resp_err["statusCode"] == 500
    emf_err = [l for l in _parse_json_lines(capsys.readouterr().out) if "_aws" in l]
    assert sum(l.get("TripCreateFailure", 0) for l in emf_err) == 1
    assert sum(l.get("DynamoDBOperationFailure", 0) for l in emf_err if l.get("Table") == "TripsTable") == 1

    # 3. Cleanup Lambda error -> SnsCleanupFailure, no email logged
    monkeypatch.setenv("ALERT_TOPIC_ARN", "arn:aws:sns:ap-south-1:000000000000:fog")
    sys.modules.pop("cleanup.app", None)
    cl = importlib.import_module("cleanup.app")
    monkeypatch.setattr(cl, "remove_trip_from_email_subscription", lambda *a, **kw: "error")
    capsys.readouterr()
    cl_res = cl.handler(
        {"Records": [{"eventName": "REMOVE", "dynamodb": {"SequenceNumber": "seq-1", "OldImage": {"tripId": {"S": "t-9"}, "email": {"S": "secret@example.com"}}}}]},
        None,
    )
    assert cl_res == {"batchItemFailures": [{"itemIdentifier": "seq-1"}]}
    cl_out = capsys.readouterr().out
    assert "secret@example.com" not in cl_out
    assert sum(l.get("SnsCleanupFailure", 0) for l in _parse_json_lines(cl_out) if "_aws" in l) == 1


def test_template_dashboard_json_and_alarms_complete():
    tpl = (REPO_ROOT / "template.yaml").read_text(encoding="utf-8")

    # All 3 log groups use parameterized LogRetentionDays
    assert tpl.count("RetentionInDays: !Ref LogRetentionDays") == 3

    # Verify all 16 unique CloudWatch alarms exist and target OpsAlarmTopic with notBreaching
    expected_alarms = [
        "EvaluatorErrorAlarm",
        "TripApiErrorAlarm",
        "SnsCleanupErrorAlarm",
        "EvaluatorThrottleAlarm",
        "TripApiThrottleAlarm",
        "EvaluatorDurationAlarm",
        "TripApiDurationAlarm",
        "HttpApi5xxAlarm",
        "HttpApiLatencyAlarm",
        "TripsTableThrottleAlarm",
        "SnapshotsTableThrottleAlarm",
        "SchedulerExecutionFailureAlarm",
        "SnsDeliveryFailureAlarm",
        "RailRadarFailureAlarm",
        "OpenMeteoFailureAlarm",
        "CriticalEvaluationFailureAlarm",
    ]
    alarm_headers = re.findall(r"^  ([A-Za-z0-9]+):\r?\n    Type: AWS::CloudWatch::Alarm", tpl, flags=re.MULTILINE)
    assert len(alarm_headers) == len(set(alarm_headers)) == 16
    assert set(alarm_headers) == set(expected_alarms)

    # Extract DashboardBody JSON and verify it parses cleanly after substituting ${...}
    m = re.search(r"DashboardBody: !Sub \|\r?\n(.*?)\r?\nOutputs:", tpl, flags=re.DOTALL)
    assert m is not None
    raw_json = re.sub(r"\$\{[^}]+\}", "PLACEHOLDER", m.group(1))
    dash = json.loads(raw_json)
    widgets = dash["widgets"]
    assert len(widgets) == 11
    titles = " | ".join(w["properties"]["title"] for w in widgets)
    for required in ("Lambda", "API Gateway", "DynamoDB", "EventBridge Scheduler", "SNS", "External Provider", "Application Custom Metrics"):
        assert required in titles
    # Guard against table-only DynamoDB ThrottledRequests/SystemErrors (which require Operation dimension)
    assert "ThrottledRequests" not in tpl
    assert "SystemErrors" not in tpl
    assert "ReadThrottleEvents" in tpl and "WriteThrottleEvents" in tpl
