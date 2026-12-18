"""Structured JSON logging, sensitive-data redaction, and CloudWatch EMF metrics (Phase 6E.1).

Pure Python, zero external dependencies.
- Emits consistent single-line JSON logs to stdout for CloudWatch Logs Insights.
- Emits CloudWatch Embedded Metric Format (EMF) payloads to stdout (zero extra network
  calls, zero added Lambda latency, no `cloudwatch:PutMetricData` IAM permission required).
- Redacts passwords, JWTs, Bearer tokens, Authorization headers, API keys, AWS access keys,
  emails, phone numbers, PNRs, and user identifiers recursively and inside free-text strings.
- Enforces an explicit low-cardinality dimension allowlist to prevent metric cardinality
  explosion and accidental PII leakage into CloudWatch dimensions.
- Fail-safe: logging and metric serialization errors are swallowed so observability can
  never interrupt passenger-facing operations.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import date, datetime, timezone
from decimal import Decimal
from math import isfinite
from typing import Any, Dict, Mapping, Optional, Sequence

DEFAULT_METRIC_NAMESPACE = "FogMode/Application"

VALID_SEVERITIES = frozenset({"DEBUG", "INFO", "WARN", "ERROR", "CRITICAL"})
VALID_UNITS = frozenset({"Count", "Milliseconds", "Seconds", "Percent", "None"})

# Explicit low-cardinality dimension allowlist (never allow tripId, userId, email, requestId, trainNumber).
ALLOWED_DIMENSIONS = frozenset({
    "Service",
    "Operation",
    "Provider",
    "Outcome",
    "Table",
    "ErrorCategory",
})

_DIM_VAL_RE = re.compile(r"[^A-Za-z0-9_.:/-]+")

# Case-insensitive key substrings/names whose values are unconditionally redacted.
_SENSITIVE_KEY_EXACT = frozenset({
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "accesstoken",
    "access_token",
    "refreshtoken",
    "refresh_token",
    "idtoken",
    "id_token",
    "authorization",
    "auth",
    "apikey",
    "api_key",
    "x-api-key",
    "cookie",
    "set-cookie",
    "email",
    "claim_email",
    "phone",
    "phonenumber",
    "phone_number",
    "passengername",
    "passenger_name",
    "pnr",
    "userid",
    "user_id",
    "sub",
    "privatekey",
    "private_key",
})

_SENSITIVE_KEY_SUBSTRINGS = (
    "password",
    "secret",
    "token",
    "apikey",
    "api_key",
    "authorization",
    "cookie",
    "email",
    "pnr",
    "private_key",
)

# Regex patterns redacted even inside free-text messages / exception strings.
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\b")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")
_BASIC_RE = re.compile(r"(?i)\bBasic\s+[A-Za-z0-9+/=]{8,}")
_EMAIL_RE = re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b")
_KV_SECRET_RE = re.compile(r"""(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|id[_-]?token|token|password|passwd|secret)(["']?)\s*([=:])\s*(["']?)([^\s&"'`,;}\]]+)\4""")
_AWS_KEY_RE = re.compile(r"\b(?:AKIA|ASIA|AIDA|AROA)[0-9A-Z]{16}\b")

_MAX_DEPTH = 8
_MAX_STR_LEN = 1000
_MAX_SEQ_LEN = 50


def metric_namespace() -> str:
    val = os.environ.get("METRICS_NAMESPACE", "").strip()
    return val if val else DEFAULT_METRIC_NAMESPACE


def _is_sensitive_key(key: str) -> bool:
    low = key.strip().lower()
    if low in _SENSITIVE_KEY_EXACT:
        return True
    return any(sub in low for sub in _SENSITIVE_KEY_SUBSTRINGS)


def redact_string(text: str) -> str:
    """Redact sensitive tokens, emails, and credentials from an arbitrary string."""
    s = _BEARER_RE.sub("Bearer [REDACTED]", text)
    s = _BASIC_RE.sub("Basic [REDACTED]", s)
    s = _JWT_RE.sub("[REDACTED_JWT]", s)
    s = _AWS_KEY_RE.sub("[REDACTED_AWS_KEY]", s)
    s = _KV_SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{m.group(3)}{m.group(4)}[REDACTED]{m.group(4)}", s)
    s = _EMAIL_RE.sub("[REDACTED_EMAIL]", s)
    if len(s) > _MAX_STR_LEN:
        s = s[:_MAX_STR_LEN] + "...[truncated]"
    return s


def redact_value(obj: Any, _depth: int = 0) -> Any:
    """Recursively redact sensitive keys/values and normalize to JSON-safe primitives."""
    if _depth > _MAX_DEPTH:
        return "[MAX_DEPTH]"
    if obj is None or isinstance(obj, (bool, int)):
        return obj
    if isinstance(obj, float):
        return obj if isfinite(obj) else None
    if isinstance(obj, Decimal):
        f = float(obj)
        return (int(f) if f.is_integer() and "." not in str(obj) else f) if isfinite(f) else None
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, bytes):
        try:
            return redact_string(obj.decode("utf-8", errors="replace"))
        except Exception:
            return "[BYTES]"
    if isinstance(obj, str):
        return redact_string(obj)
    if isinstance(obj, Mapping):
        out: Dict[str, Any] = {}
        for k, v in obj.items():
            ks = str(k)
            if _is_sensitive_key(ks):
                out[ks] = "[REDACTED]"
            else:
                out[ks] = redact_value(v, _depth + 1)
        return out
    if isinstance(obj, (list, tuple, set, frozenset)):
        items = list(obj)[:_MAX_SEQ_LEN]
        return [redact_value(v, _depth + 1) for v in items]
    return redact_string(str(obj))


def extract_request_id(event: Any = None, context: Any = None) -> Optional[str]:
    """Safely extract AWS Lambda or API Gateway request ID without failing on mocks."""
    try:
        if context is not None:
            rid = getattr(context, "aws_request_id", None)
            if isinstance(rid, str) and rid.strip():
                return rid.strip()[:128]
        if isinstance(event, Mapping):
            rc = event.get("requestContext")
            if isinstance(rc, Mapping):
                rid = rc.get("requestId")
                if isinstance(rid, str) and rid.strip():
                    return rid.strip()[:128]
    except Exception:
        return None
    return None


def is_throttle_error(exc: BaseException) -> bool:
    code = _client_error_code(exc)
    return code in (
        "ProvisionedThroughputExceededException",
        "ThrottlingException",
        "Throttling",
        "RequestLimitExceeded",
        "LimitExceededException",
        "TooManyRequestsException",
    )


def _client_error_code(exc: BaseException) -> str:
    resp = getattr(exc, "response", None)
    if isinstance(resp, Mapping):
        err = resp.get("Error")
        if isinstance(err, Mapping):
            return str(err.get("Code") or "")
    return ""


def categorize_error(exc_or_code: Any) -> str:
    """Map an exception or error code string to a low-cardinality error category."""
    if isinstance(exc_or_code, BaseException):
        code = _client_error_code(exc_or_code)
        if code:
            return categorize_error(code)
        if isinstance(exc_or_code, TimeoutError) or "timeout" in type(exc_or_code).__name__.lower() or "timed out" in str(exc_or_code).lower():
            return "timeout"
        if isinstance(exc_or_code, (ValueError, TypeError, KeyError)):
            return "validation"
        name = type(exc_or_code).__name__.lower()
        http_code = getattr(exc_or_code, "code", None)
        if "httperror" in name and isinstance(http_code, int):
            if http_code == 429:
                return "throttled"
            if http_code in (401, 403):
                return "auth"
            if http_code in (408, 504):
                return "timeout"
            return "upstream_error"
        if "urlerror" in name or "httperror" in name or "connection" in name:
            return "upstream_error"
        return "internal_error"

    code_s = str(exc_or_code or "").strip()
    if code_s in ("ProvisionedThroughputExceededException", "ThrottlingException", "Throttling", "RequestLimitExceeded", "LimitExceededException", "TooManyRequestsException"):
        return "throttled"
    if code_s == "ConditionalCheckFailedException":
        return "conflict"
    if code_s in ("ResourceNotFoundException", "NotFoundException"):
        return "not_found"
    if code_s in ("AccessDeniedException", "UnauthorizedException", "NotAuthorizedException", "UnrecognizedClientException"):
        return "auth"
    if code_s in ("ValidationException", "InvalidParameterException"):
        return "validation"
    if code_s in ("ServiceUnavailable", "InternalServerError"):
        return "upstream_error"
    if code_s:
        return "service_error"
    return "internal_error"


def _write_line(line: str) -> bool:
    try:
        sys.stdout.write(line + "\n")
        return True
    except Exception:
        return False


def log_event(
    *,
    severity: str,
    service: str,
    operation: str,
    outcome: str,
    request_id: Optional[str] = None,
    error_category: Optional[str] = None,
    duration_ms: Optional[float] = None,
    message: Optional[str] = None,
    fields: Optional[Mapping[str, Any]] = None,
) -> bool:
    """Emit a single redacted structured JSON log line. Never raises."""
    try:
        sev = str(severity or "INFO").strip().upper()
        if sev not in VALID_SEVERITIES:
            sev = "INFO"
        record: Dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "severity": sev,
            "level": sev,  # backward-compatible alias for existing log parsers
            "service": redact_string(str(service or "fogmode"))[:64],
            "operation": redact_string(str(operation or "unknown"))[:64],
            "requestId": redact_string(str(request_id))[:128] if request_id else None,
            "outcome": redact_string(str(outcome or "unknown"))[:64],
            "errorCategory": redact_string(str(error_category))[:64] if error_category else None,
        }
        if duration_ms is not None and not isinstance(duration_ms, bool):
            df = float(duration_ms)
            if isfinite(df) and df >= 0.0:
                record["durationMs"] = round(df, 2)
        if message is not None:
            record["message"] = redact_string(str(message))
        if isinstance(fields, Mapping):
            reserved = set(record.keys())
            for k, v in fields.items():
                ks = str(k)
                if ks in reserved or ks == "_aws":
                    continue
                if _is_sensitive_key(ks):
                    record[ks] = "[REDACTED]"
                else:
                    record[ks] = redact_value(v)
        return _write_line(json.dumps(record))
    except Exception:
        return False


def _sanitize_dimensions(dimensions: Optional[Mapping[str, Any]]) -> Dict[str, str]:
    clean: Dict[str, str] = {}
    if not isinstance(dimensions, Mapping):
        return clean
    for k, v in dimensions.items():
        ks = str(k).strip()
        if ks not in ALLOWED_DIMENSIONS or v is None:
            continue
        vs = _DIM_VAL_RE.sub("_", redact_string(str(v).strip()))[:64].strip("_")
        if vs:
            clean[ks] = vs
    return clean


def emit_metrics(
    metrics: Mapping[str, Any],
    *,
    dimensions: Optional[Mapping[str, Any]] = None,
    units: Optional[Mapping[str, str]] = None,
    namespace: Optional[str] = None,
    timestamp_ms: Optional[int] = None,
) -> bool:
    """Emit CloudWatch Embedded Metric Format (EMF) JSON to stdout. Never raises.

    `metrics` maps metric name -> finite numeric value (booleans/NaN/Inf are skipped).
    `dimensions` are filtered against `ALLOWED_DIMENSIONS` to enforce low cardinality.
    """
    try:
        if not isinstance(metrics, Mapping) or not metrics:
            return False
        clean_dims = _sanitize_dimensions(dimensions)
        clean_metrics: Dict[str, float] = {}
        metric_defs = []
        unit_map = units or {}
        for name, raw_val in metrics.items():
            if raw_val is None or isinstance(raw_val, bool):
                continue
            try:
                f = float(raw_val)
            except (TypeError, ValueError):
                continue
            if not isfinite(f):
                continue
            m_name = _DIM_VAL_RE.sub("_", str(name).strip())[:128]
            if not m_name or m_name == "_aws" or m_name in clean_dims:
                continue
            unit = str(unit_map.get(name, "Count"))
            if unit not in VALID_UNITS:
                unit = "Count"
            clean_metrics[m_name] = int(f) if (unit == "Count" and f.is_integer()) else round(f, 3)
            metric_defs.append({"Name": m_name, "Unit": unit})
        if not metric_defs:
            return False

        dim_keys: Sequence[str] = sorted(clean_dims.keys())
        ns = str(namespace or metric_namespace()).strip()[:255] or DEFAULT_METRIC_NAMESPACE
        ts_ms = int(time.time() * 1000) if timestamp_ms is None else int(timestamp_ms)

        payload: Dict[str, Any] = {
            "_aws": {
                "Timestamp": ts_ms,
                "CloudWatchMetrics": [
                    {
                        "Namespace": ns,
                        "Dimensions": [list(dim_keys)] if dim_keys else [[]],
                        "Metrics": metric_defs,
                    }
                ],
            },
            **clean_dims,
            **clean_metrics,
        }
        return _write_line(json.dumps(payload, separators=(",", ":")))
    except Exception:
        return False


def emit_dynamodb_error(table: str, operation: str, exc: BaseException, *, service: str, request_id: Optional[str] = None) -> None:
    """Emit DynamoDB throttle/failure EMF metrics and a structured WARN/ERROR log. Never raises."""
    try:
        throttled = is_throttle_error(exc)
        cat = "throttled" if throttled else "dynamodb_error"
        m: Dict[str, Any] = {"DynamoDBOperationFailure": 1}
        if throttled:
            m["DynamoDBThrottle"] = 1
        emit_metrics(m, dimensions={"Table": table})
        log_event(
            severity="WARN" if throttled else "ERROR",
            service=service,
            operation=operation,
            request_id=request_id,
            outcome="failure",
            error_category=cat,
            fields={"table": table, "errorCode": _client_error_code(exc) or type(exc).__name__},
        )
    except Exception:
        pass
