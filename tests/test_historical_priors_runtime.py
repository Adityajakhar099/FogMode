"""Tests for runtime historical priors, validation metrics, static-input removal, and recommendation fields."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from tests.test_integration import _http_event, wired_app  # noqa: F811


def test_real_exported_priors_artifact_and_hierarchical_lookup(tmp_path):
    from common import historical_priors as hp

    hp.clear_cache()
    artifact = hp.load_priors()
    assert artifact is not None, "Expected src/data/historical_priors.json to be exported"
    assert artifact["dataKind"] == "HISTORICAL"
    assert artifact["isPostRunPrior"] is True
    assert artifact["isCalibratedForLivePMiss"] is False
    # Verify held-out chronological validation beats zero-delay and global-mean baselines
    for split_name in ("val", "test"):
        ev = artifact["validation"][split_name]
        assert ev["count"] > 100_000
        assert ev["maeImprovementVsZeroMin"] > 10.0
        assert ev["maeImprovementVsGlobalMeanMin"] > 10.0

    # Lookup on a known major train/station
    ctx = hp.lookup_historical_context("12424", "CNB", "14:00")
    assert ctx["available"] is True
    assert ctx["dataKind"] == "HISTORICAL"
    assert ctx["isCalibratedForLivePMiss"] is False
    assert ctx["matchLevel"] in ("route_stop", "train", "station", "time_of_day", "overall")
    assert ctx["count"] > 0
    assert ctx["confidence"] in ("HIGH", "MEDIUM", "LOW", "INSUFFICIENT")

    # Unknown train & unknown station falls back gracefully to time_of_day / overall
    unk = hp.lookup_historical_context("ZZZZZ", "XXXXX", "08:30")
    assert unk["available"] is True
    assert unk["matchLevel"] in ("time_of_day", "overall")

    # Missing or corrupt artifact degrades gracefully (never raises)
    hp.clear_cache()
    miss = hp.lookup_historical_context("12424", "CNB", priors_path=tmp_path / "missing.json")
    assert miss["available"] is False
    assert miss["matchLevel"] == "unavailable"

    bad_file = tmp_path / "corrupt.json"
    bad_file.write_text("{broken", encoding="utf-8")
    corrupt = hp.lookup_historical_context("12424", "CNB", priors_path=bad_file)
    assert corrupt["available"] is False


def test_historical_context_persisted_on_normal_and_nodata_and_explained(wired_app, monkeypatch):  # noqa: F811
    api, ev, trips, *_ = wired_app

    # 1. Normal sim trip persists historicalContext + evaluatedAt
    r = api.handler(
        _http_event(
            "POST",
            "/trips",
            {
                "leg1": {"train": "12424", "date": "2026-12-18", "schedArr": "14:00"},
                "leg2": {"train": "12418", "schedDep": "14:45"},
                "transferStn": "CNB",
                "destStn": "PRYJ",
                "scenario": "normal_journey",
            },
        ),
        None,
    )
    assert r["statusCode"] == 201
    tid = json.loads(r["body"])["tripId"]
    stored = trips.get_item(Key={"tripId": tid})["Item"]
    assert stored["historicalContext"]["available"] is True
    assert stored["historicalContext"]["dataKind"] == "HISTORICAL"
    assert stored["evaluatedAt"]

    # Explainer includes HISTORICAL prior bullet
    exp = json.loads(
        api.handler(_http_event("POST", f"/trips/{tid}/explain", {"question": "Why this risk?"}, path_params={"id": tid}), None)["body"]
    )
    assert any("Historical prior (HISTORICAL" in f for f in exp["facts"])

    # 2. noData trip also persists historicalContext while staying UNKNOWN
    class _EmptyProv:
        def clock(self, trip, now_epoch):
            return 0.0, {}

        def fetch(self, *a, **kw):
            return None

    monkeypatch.setattr(ev, "get_provider", lambda _t: _EmptyProv())
    r2 = api.handler(
        _http_event(
            "POST",
            "/trips",
            {
                "leg1": {"train": "12424", "date": "2026-12-18", "schedArr": "14:00"},
                "leg2": {"train": "12418", "schedDep": "14:45"},
                "transferStn": "CNB",
                "destStn": "PRYJ",
                "provider": "http",
                "useLiveWeather": False,
            },
        ),
        None,
    )
    assert r2["statusCode"] == 201
    tid2 = json.loads(r2["body"])["tripId"]
    st2 = trips.get_item(Key={"tripId": tid2})["Item"]
    assert st2["state"] == "UNKNOWN"
    assert st2["historicalContext"]["available"] is True


def test_live_trips_reject_omitted_static_defaults_and_weather_requires_station(wired_app):  # noqa: F811
    api, *_ = wired_app

    # Omitting transferStn/destStn on live provider must return 400 (not default to CNB/PRYJ)
    r_no_stn = api.handler(
        _http_event("POST", "/trips", {"provider": "http", "leg1": {"train": "12424"}, "leg2": {"train": "12418"}}),
        None,
    )
    assert r_no_stn["statusCode"] == 400

    # Omitting train numbers on live provider must return 400 (not default to 12424/12418)
    r_no_tr = api.handler(
        _http_event("POST", "/trips", {"provider": "railradar", "transferStn": "CNB", "destStn": "PRYJ"}),
        None,
    )
    assert r_no_tr["statusCode"] == 400

    # GET /weather/ with missing station param -> 400 (not default to CNB)
    r_wx = api.handler(_http_event("GET", "/weather/", path_params={}), None)
    assert r_wx["statusCode"] == 400


def test_recommendation_fields_why_recommended_and_estimated_arrival():
    from common.recommend import normalize_and_recommend_rows

    res = normalize_and_recommend_rows(
        raw_rows=[
            {
                "station": "CNB",
                "train": "12394",
                "name": "Sampoorna Kranti",
                "depMin": 960,
                "destination": "PRYJ",
                "arrLabel": "18:30",
                "isDemo": False,
            }
        ],
        station="CNB",
        eta_min_of_day=840.0,
        mct_min=20.0,
        destination="PRYJ",
        source="railradar-live",
        status_lookup={"12394": {"status": "RUNNING", "delay_min": 25.0, "t_min": 100.0, "source": "railradar-live"}},
        now_min=105.0,
    )
    assert res.fetchedAt
    assert res.bookabilityVerified is False
    assert res.seatAvailabilityVerified is False
    assert len(res.options) == 1
    opt = res.options[0]
    assert "Direct to PRYJ" in opt["whyRecommended"]
    assert "live status verified" in opt["whyRecommended"]
    assert opt["estimatedArrLabel"] == "18:55"


def test_v4_connection_model_artifact_loads_and_scores():
    from common import connection_model as cm

    cm.clear_cache()
    summary = cm.get_model_summary()
    assert summary["available"] is True
    assert summary["schemaVersion"] == "4.0"
    assert summary["isCalibratedForLiveFogTelemetry"] is False
    b = summary["untouchedTestBenchmarks"]["bothLive_approach45m_F1opt"]
    assert b["f1"] >= 89.0 and b["accuracy"] >= 97.5 and b["rocAuc"] >= 0.99

    model = cm.load_connection_model()
    n_feat = len(model["logregWeights"])
    res = cm.score_feature_vector([0.0] * n_feat)
    assert res["available"] is True
    assert 0.0 <= res["offlineCalibratedProb"] <= 1.0
    det = cm.score_feature_vector([0.0] * n_feat, train2_already_departed=True)
    assert det["offlineCalibratedProb"] >= 0.999

