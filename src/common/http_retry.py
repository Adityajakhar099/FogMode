"""Bounded HTTP retry with exponential backoff for external provider clients (zero deps).

Retries ONLY transient network/server errors:
- HTTP 429, 500, 502, 503, 504
- `urllib.error.URLError`, `TimeoutError`, and `OSError`

Permanent 4xx errors (400, 401, 403, 404) are never retried.
Calls `urllib.request.urlopen` directly so existing unit tests that patch
`urllib.request.urlopen` work without modification.
"""
from __future__ import annotations

import time
import urllib.error
import urllib.request
from typing import Callable, Optional, Tuple

TRANSIENT_HTTP_CODES = frozenset({429, 500, 502, 503, 504})
DEFAULT_MAX_RETRIES = 1
DEFAULT_BASE_BACKOFF_S = 0.2
MAX_BACKOFF_S = 1.5


def _is_transient(exc: BaseException) -> bool:
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in TRANSIENT_HTTP_CODES
    if isinstance(exc, (urllib.error.URLError, TimeoutError, OSError)):
        return True
    return False


def _retry_after_seconds(exc: BaseException) -> float | None:
    if not isinstance(exc, urllib.error.HTTPError) or exc.code not in (429, 503):
        return None
    headers = getattr(exc, "headers", None)
    if headers is None:
        return None
    raw = headers.get("Retry-After")
    if not raw:
        return None
    try:
        val = float(str(raw).strip())
        return val if val >= 0.0 else None
    except (TypeError, ValueError):
        return None


def urlopen_with_retry(
    req: urllib.request.Request,
    *,
    timeout_s: float,
    max_retries: int = DEFAULT_MAX_RETRIES,
    base_backoff_s: float = DEFAULT_BASE_BACKOFF_S,
    sleeper: Optional[Callable[[float], None]] = None,
) -> Tuple[bytes, int]:
    """Execute `urllib.request.urlopen` with bounded retries on transient errors.

    Returns `(response_bytes, attempts)` where `attempts >= 1`.
    Re-raises the final exception when retries are exhausted or the error is permanent.
    """
    retries = max(0, min(3, int(max_retries)))
    sleep_fn = time.sleep if sleeper is None else sleeper
    attempts = 0
    while True:
        attempts += 1
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                return resp.read(), attempts
        except Exception as exc:
            if attempts > retries or not _is_transient(exc):
                try:
                    setattr(exc, "_http_attempts", attempts)
                except Exception:
                    pass
                raise
            exp_delay = max(0.0, float(base_backoff_s)) * (2 ** (attempts - 1))
            ra = _retry_after_seconds(exc)
            delay = min(MAX_BACKOFF_S, max(exp_delay, ra) if ra is not None else exp_delay)
            if delay > 0.0:
                sleep_fn(delay)
