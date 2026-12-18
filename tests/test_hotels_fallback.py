"""Mocked tests for Overpass timeout, throttling, Retry-After, mirror failover, and all-provider failure."""
from __future__ import annotations

import io
import json
import sys
import urllib.error
import urllib.parse
from email.message import Message
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from common import hotels


def _resp_bytes(raw: bytes) -> MagicMock:
    m = MagicMock()
    m.read.return_value = raw
    m.__enter__.return_value = m
    m.__exit__.return_value = False
    return m


def _http_err(code: int, retry_after: str | None = None) -> urllib.error.HTTPError:
    hdrs = Message()
    if retry_after is not None:
        hdrs["Retry-After"] = retry_after
    return urllib.error.HTTPError("https://overpass.example/api/interpreter", code, f"HTTP {code}", hdrs, io.BytesIO(b"err"))


def test_overpass_url_resolution_and_invalid_scheme_rejection(monkeypatch):
    monkeypatch.delenv("OVERPASS_URLS", raising=False)
    monkeypatch.delenv("OVERPASS_URL", raising=False)
    assert hotels._resolve_overpass_urls() == list(hotels.DEFAULT_OVERPASS_URLS)

    monkeypatch.setenv("OVERPASS_URL", "https://mirror1.example/api/interpreter")
    assert hotels._resolve_overpass_urls() == ["https://mirror1.example/api/interpreter"]

    monkeypatch.setenv(
        "OVERPASS_URLS",
        "https://a.example/i, file:///etc/passwd, javascript:alert(1), https://b.example/i, https://a.example/i",
    )
    assert hotels._resolve_overpass_urls() == ["https://a.example/i", "https://b.example/i"]


def test_single_endpoint_timeout_retries_once_and_logs_true_attempts(capsys):
    hotels._CACHE.clear()
    with patch("common.http_retry.time.sleep") as mock_sleep, patch(
        "urllib.request.urlopen", side_effect=TimeoutError("read timed out")
    ) as mock_open:
        res = hotels.find_nearby_hotels("NDLS", 28.6429, 77.2191, urls=["https://only.example/api"])
    assert res["status"] == "UNAVAILABLE"
    assert res["hotels"] == []
    assert res["availabilityVerified"] is False
    assert res["failureReason"] == "timeout"
    assert res["endpointsTried"] == 1
    assert mock_open.call_count == 2
    assert mock_sleep.call_count == 1
    logs = [json.loads(l) for l in capsys.readouterr().out.splitlines() if '"overpass_fetch"' in l]
    assert logs[-1]["attempts"] == 2
    assert logs[-1]["endpoint"] == "only.example"


def test_single_endpoint_throttling_429_honors_retry_after_and_categorizes(capsys):
    hotels._CACHE.clear()
    ok_payload = json.dumps({"elements": [{"type": "node", "id": 1, "lat": 28.643, "lon": 77.219, "tags": {"name": "Inn", "tourism": "hotel"}}]}).encode()
    sleeps = []
    with patch("common.http_retry.time.sleep", side_effect=sleeps.append), patch(
        "urllib.request.urlopen", side_effect=[_http_err(429, retry_after="0.8"), _resp_bytes(ok_payload)]
    ):
        res = hotels.find_nearby_hotels("NDLS", 28.6429, 77.2191, urls=["https://only.example/api"])
    assert res["status"] == "OK"
    assert res["providerEndpoint"] == "only.example"
    assert sleeps == [0.8]

    # Exhausted 429 -> UNAVAILABLE with failureReason="throttled" (Retry-After clamped to 1.5s)
    hotels._CACHE.clear()
    sleeps.clear()
    with patch("common.http_retry.time.sleep", side_effect=sleeps.append), patch(
        "urllib.request.urlopen", side_effect=[_http_err(429, retry_after="60"), _http_err(429)]
    ):
        res_fail = hotels.find_nearby_hotels("NDLS", 28.6429, 77.2191, urls=["https://only.example/api"])
    assert res_fail["status"] == "UNAVAILABLE"
    assert res_fail["failureReason"] == "throttled"
    assert res_fail["hotels"] == []
    assert sleeps == [1.5]
    logs = [json.loads(l) for l in capsys.readouterr().out.splitlines() if '"overpass_fetch"' in l]
    assert logs[-1]["errorCategory"] == "throttled"
    assert logs[-1]["httpStatus"] == 429
    assert logs[-1]["attempts"] == 2


def test_multi_endpoint_fallback_over_502_html200_and_remark_error():
    hotels._CACHE.clear()
    seen_queries = []
    ok_payload = json.dumps({"elements": [{"type": "way", "id": 9, "center": {"lat": 28.644, "lon": 77.220}, "tags": {"name": "Mirror Hotel", "tourism": "hotel"}}]}).encode()
    html_err = b"<html><body><strong>Error</strong>: runtime error: Unix_Socket::7</body></html>"
    remark_err = json.dumps({"elements": [], "remark": "runtime error: Query timed out"}).encode()
    responses = iter([_http_err(502), _resp_bytes(html_err), _resp_bytes(remark_err), _resp_bytes(ok_payload)])

    def _fake_open(req, timeout=None):
        seen_queries.append(urllib.parse.parse_qs(req.data.decode("utf-8"))["data"][0])
        item = next(responses)
        if isinstance(item, Exception):
            raise item
        return item

    with patch("urllib.request.urlopen", side_effect=_fake_open):
        res = hotels.find_nearby_hotels(
            "NDLS",
            28.6429,
            77.2191,
            urls=[
                "https://m1.example/api",
                "https://m2.example/api",
                "https://m3.example/api",
                "https://m4.example/api",
            ],
            total_budget_s=20.0,
        )
    assert res["status"] == "OK"
    assert res["providerEndpoint"] == "m4.example"
    assert res["endpointsTried"] == 4
    assert res["hotels"][0]["name"] == "Mirror Hotel"
    # Verify exact-equality query (no regex ~ operator, compatible with overpass-rust)
    assert seen_queries and all("~" not in q and 'node["tourism"="hotel"]' in q for q in seen_queries)


def test_all_providers_fail_returns_unavailable_never_fabricates():
    hotels._CACHE.clear()
    with patch(
        "urllib.request.urlopen",
        side_effect=[_http_err(502), TimeoutError("timed out"), _http_err(503)],
    ):
        res = hotels.find_nearby_hotels(
            "CNB",
            26.45,
            80.35,
            urls=["https://m1.example/api", "https://m2.example/api", "https://m3.example/api"],
            total_budget_s=20.0,
        )
    assert res["status"] == "UNAVAILABLE"
    assert res["hotels"] == []
    assert res["providerEndpoint"] is None
    assert res["endpointsTried"] == 3
    assert res["failureReason"] == "upstream_error"
    assert res["availabilityVerified"] is False
