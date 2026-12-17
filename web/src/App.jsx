import React, { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  Bell,
  CloudFog,
  FastForward,
  Info,
  MessageSquare,
  Pause,
  Play,
  PlusCircle,
  Radio,
  RefreshCw,
  ShieldCheck,
  Train,
  WifiOff,
  X
} from "lucide-react";
import {
  Area,
  AreaChart,
  CartesianGrid,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis
} from "recharts";
import { api } from "./api";
import {
  STATE_META,
  dedupeUncertaintyReasons,
  fmtCachedTime,
  fmtClock,
  fmtMinutes,
  formatConnectingDelay,
  formatDisruptionReason,
  formatFogParamSource,
  formatMarginBadge,
  formatOptionVerification,
  formatRhoSource,
  formatRouteBasis,
  formatTrainDataStatus,
  formatUncertaintyReason,
  isSimulatedTrip,
  validateJourneyForm
} from "./helpers";

const CACHE_KEY = "fogmode_last_trip_v1";

export default function App() {
  const [apiOk, setApiOk] = useState(null);
  const [scenarios, setScenarios] = useState([]);
  const [stations, setStations] = useState({});
  const [weather, setWeather] = useState(null);
  const [weatherLoading, setWeatherLoading] = useState(false);
  const [weatherError, setWeatherError] = useState("");
  const [metaWarning, setMetaWarning] = useState("");
  const [fieldErrors, setFieldErrors] = useState({});

  const [form, setForm] = useState({
    leg1Train: "12424",
    schedArr: "14:00",
    transferStn: "CNB",
    leg2Train: "12418",
    schedDep: "14:45",
    destStn: "PRYJ",
    profile: "normal",
    fog: "dense",
    provider: "railradar",
    scenario: "fog_patch",
    email: "",
    useLiveWeather: true,
    leg2OriginatesAtTransfer: false
  });
  const [fetchingSched, setFetchingSched] = useState(false);
  const [schedNote, setSchedNote] = useState("");

  const [tripId, setTripId] = useState(null);
  const [subStatus, setSubStatus] = useState(null);
  const [data, setData] = useState(null);
  const [offlineMode, setOfflineMode] = useState(false);
  const [loading, setLoading] = useState(false);
  const [ticking, setTicking] = useState(false);
  const [autoPlay, setAutoPlay] = useState(false);
  const [error, setError] = useState("");

  const [question, setQuestion] = useState("");
  const [explanation, setExplanation] = useState(null);
  const [explaining, setExplaining] = useState(false);

  const autoRef = useRef(null);
  const skipNextFetchRef = useRef(false);

  // Initial metadata load
  useEffect(() => {
    api
      .health()
      .then(() => setApiOk(true))
      .catch(() => setApiOk(false));

    api
      .scenarios()
      .then((res) => {
        setScenarios(res.scenarios || []);
        setStations(res.stations || {});
      })
      .catch(() => {
        setMetaWarning("Could not load station and scenario list from server — showing fallback defaults.");
      });

    // Restore cached trip if available
    try {
      const cached = JSON.parse(localStorage.getItem(CACHE_KEY) || "null");
      if (cached?.trip?.tripId && cached.trip.status === "ACTIVE") {
        setTripId(cached.trip.tripId);
        setData(cached);
      }
    } catch {}
  }, []);

  // Fetch live Open-Meteo corridor weather preview for selected interchange
  const activeStn = data?.trip?.transferStn || form.transferStn;
  const loadWeather = (stn) => {
    if (!stn) return;
    setWeatherLoading(true);
    setWeatherError("");
    api
      .weather(stn)
      .then((res) => {
        setWeather(res);
      })
      .catch((err) => {
        setWeather(null);
        setWeatherError(err?.message || "Unable to fetch live weather preview.");
      })
      .finally(() => {
        setWeatherLoading(false);
      });
  };
  useEffect(() => {
    loadWeather(activeStn);
  }, [activeStn]);

  // Poll active trip every 15 seconds
  const refreshTrip = async (id = tripId) => {
    if (!id) return;
    try {
      const res = await api.getTrip(id);
      setData(res);
      setOfflineMode(false);
      localStorage.setItem(CACHE_KEY, JSON.stringify({ ...res, cachedAt: new Date().toISOString() }));
      if (res.trip?.status === "ENDED") {
        setAutoPlay(false);
      }
    } catch (err) {
      setOfflineMode(true);
    }
  };

  useEffect(() => {
    if (!tripId) return;
    if (skipNextFetchRef.current) {
      skipNextFetchRef.current = false;
    } else {
      refreshTrip(tripId);
    }
    const handle = setInterval(() => refreshTrip(tripId), 15000);
    return () => clearInterval(handle);
  }, [tripId]);

  // Auto-play fast-forward for live demo
  useEffect(() => {
    if (!autoPlay || !tripId) {
      clearInterval(autoRef.current);
      return;
    }
    autoRef.current = setInterval(async () => {
      try {
        const res = await api.tickTrip(tripId);
        await refreshTrip(tripId);
        if (res.stopped || (res.nowMin && res.nowMin >= 240)) {
          setAutoPlay(false);
        }
      } catch (err) {
        setAutoPlay(false);
        setError(err?.message ? `Auto-play paused: ${err.message}` : "Auto-play paused due to a network error.");
      }
    }, 1400);
    return () => clearInterval(autoRef.current);
  }, [autoPlay, tripId]);

  const formCheck = validateJourneyForm(form, stations);

  const handleCreate = async (e) => {
    e.preventDefault();
    setError("");
    const check = validateJourneyForm(form, stations);
    if (Object.keys(check.errors).length > 0) {
      setFieldErrors(check.errors);
      setError("Please fix the highlighted journey details before starting.");
      return;
    }
    setFieldErrors({});
    setLoading(true);
    setExplanation(null);
    setAutoPlay(false);
    try {
      const leg2Payload = {
        train: form.leg2Train.trim(),
        schedDep: form.schedDep
      };
      if (form.leg2OriginatesAtTransfer) {
        leg2Payload.origin = form.transferStn;
        leg2Payload.originatesAtTransfer = true;
      }
      const res = await api.createTrip({
        email: form.email.trim(),
        leg1: {
          train: form.leg1Train.trim(),
          date: new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" }),
          schedArr: form.schedArr
        },
        leg2: leg2Payload,
        transferStn: form.transferStn,
        destStn: form.destStn,
        profile: form.profile,
        fog: form.fog,
        provider: form.provider,
        scenario: form.scenario,
        useLiveWeather: form.useLiveWeather
      });
      skipNextFetchRef.current = true;
      setTripId(res.tripId);
      setSubStatus(res.subscriptionStatus);
      await refreshTrip(res.tripId);
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  const handleFetchRealSchedules = async () => {
    setFetchingSched(true);
    setSchedNote("");
    setError("");
    try {
      const [s1, s2] = await Promise.all([
        api.railradarTrain(form.leg1Train.trim()).catch(() => null),
        api.railradarTrain(form.leg2Train.trim()).catch(() => null)
      ]);
      const stn = form.transferStn.toUpperCase();
      const h1 = s1?.halts?.find((h) => String(h.code || "").toUpperCase() === stn);
      const h2 = s2?.halts?.find((h) => String(h.code || "").toUpperCase() === stn);
      const updates = {};
      const notes = [];
      if (h1?.arrival || h1?.departure) {
        updates.schedArr = (h1.arrival || h1.departure).slice(0, 5);
        notes.push(`${s1.name || form.leg1Train} arrives ${stn} at ${updates.schedArr}`);
      } else if (s1) {
        notes.push(`Train ${form.leg1Train} (${s1.name}) does not halt at ${stn}`);
      }
      if (h2?.departure || h2?.arrival) {
        updates.schedDep = (h2.departure || h2.arrival).slice(0, 5);
        notes.push(`${s2.name || form.leg2Train} departs ${stn} at ${updates.schedDep}`);
      } else if (s2) {
        notes.push(`Train ${form.leg2Train} (${s2.name}) does not halt at ${stn}`);
      }
      if (Object.keys(updates).length > 0) {
        setForm((prev) => ({ ...prev, ...updates }));
      }
      setSchedNote(notes.join(" · ") || "Could not find halt timings for those train numbers.");
    } catch (err) {
      setError(err.message);
    } finally {
      setFetchingSched(false);
    }
  };

  const handleTick = async () => {
    if (!tripId || ticking) return;
    setTicking(true);
    setError("");
    try {
      await api.tickTrip(tripId);
      await refreshTrip(tripId);
    } catch (err) {
      setError(err.message);
    } finally {
      setTicking(false);
    }
  };

  const handlePatch = async (patch) => {
    if (!tripId) return;
    try {
      await api.patchTrip(tripId, patch);
      await refreshTrip(tripId);
    } catch (err) {
      setError(err.message);
    }
  };

  const handleStopTrip = async () => {
    setAutoPlay(false);
    if (tripId) {
      try {
        await api.deleteTrip(tripId);
      } catch {
        setMetaWarning("Could not notify the server to end the previous trip; your local view was cleared.");
      }
    }
    localStorage.removeItem(CACHE_KEY);
    setTripId(null);
    setData(null);
    setExplanation(null);
    setSubStatus(null);
    setOfflineMode(false);
  };

  const handleExplain = async (qText) => {
    if (!tripId) return;
    const q = qText !== undefined ? qText : question;
    setExplaining(true);
    try {
      const res = await api.explainTrip(tripId, q);
      setExplanation(res);
    } catch (err) {
      setError(err.message);
    } finally {
      setExplaining(false);
    }
  };

  const trip = data?.trip;
  const snapshots = data?.snapshots || [];
  const alerts = data?.alerts || [];
  const options = data?.options || [];
  const recommendations = data?.recommendations || null;

  const chartData = snapshots.map((s) => ({
    time: fmtClock(s.nowMin),
    pct: s.p != null ? Math.round(Number(s.p) * 100) : null,
    delay: s.delayMin != null ? Number(s.delayMin) : null,
    state: s.state,
    alert: s.alert
  }));

  const rawScore = trip ? (trip.riskScore ?? trip.lastP) : null;
  const scorePct = rawScore != null ? Math.round(Number(rawScore) * 100) : null;
  const scoreRange = Array.isArray(trip?.riskScoreRange) && trip.riskScoreRange.length === 2
    ? `${Math.round(Number(trip.riskScoreRange[0]) * 100)}–${Math.round(Number(trip.riskScoreRange[1]) * 100)}%`
    : null;
  const tripState = String(trip?.state || "UNKNOWN");
  const stateMeta = STATE_META[tripState] || STATE_META.UNKNOWN;
  const cachedLabel = fmtCachedTime(data?.cachedAt);
  const simulated = isSimulatedTrip(trip);
  const visibleReasons = dedupeUncertaintyReasons(trip?.uncertaintyReasons);

  const selectedScenarioObj = scenarios.find((s) => s.name === form.scenario);

  return (
    <div>
      <a className="skip-link" href="#main-content">Skip to main content</a>
      <header className="topbar">
        <div className="brand">
          <CloudFog size={28} color="#FF9900" aria-hidden="true" />
          <div>
            <h1>Fog Mode</h1>
            <span>Railway Connection Protection · Advisory &amp; Uncertainty Dashboard</span>
          </div>
        </div>
        <div className="topbar-right">
          {apiOk === true && <span className="pill ok">API Connected</span>}
          {apiOk === false && <span className="pill offline">API Unreachable</span>}
          {offlineMode && (
            <span className="pill offline">
              <WifiOff size={13} aria-hidden="true" /> Cached Offline View{cachedLabel ? ` · saved ${cachedLabel}` : ""}
            </span>
          )}
          {trip && (
            <button type="button" className="btn btn-outline btn-sm" onClick={handleStopTrip}>
              <PlusCircle size={14} aria-hidden="true" /> New Journey
            </button>
          )}
        </div>
      </header>

      <main id="main-content" className="container">
        {error && (
          <div className="error-box" role="alert">
            <span>{error}</span>
            <button type="button" className="icon-btn" onClick={() => setError("")} aria-label="Dismiss error">
              <X size={15} aria-hidden="true" />
            </button>
          </div>
        )}
        {metaWarning && (
          <div className="demo-bar" role="status">
            <Info size={15} color="#92400e" aria-hidden="true" />
            <span style={{ flex: 1, fontSize: "0.84rem" }}>{metaWarning}</span>
            <button type="button" className="icon-btn" onClick={() => setMetaWarning("")} aria-label="Dismiss notice">
              <X size={14} aria-hidden="true" />
            </button>
          </div>
        )}

        {!trip ? (
          <div className="grid-2">
            <section className="card">
              <h2>
                <Train size={18} color="#0B57D0" aria-hidden="true" /> Plan Your Two-Train Journey
              </h2>
              <form onSubmit={handleCreate} noValidate>
                <div className="form-grid">
                  <label>
                    Leg 1 Train No.
                    <input
                      value={form.leg1Train}
                      onChange={(e) => {
                        setForm({ ...form, leg1Train: e.target.value });
                        if (fieldErrors.leg1Train) setFieldErrors({ ...fieldErrors, leg1Train: "" });
                      }}
                      aria-invalid={Boolean(fieldErrors.leg1Train)}
                      required
                    />
                    {fieldErrors.leg1Train && <span className="field-error">{fieldErrors.leg1Train}</span>}
                  </label>
                  <label>
                    Leg 1 Sched. Arrival
                    <input
                      type="time"
                      value={form.schedArr}
                      onChange={(e) => setForm({ ...form, schedArr: e.target.value })}
                      aria-invalid={Boolean(fieldErrors.schedArr)}
                      required
                    />
                    {fieldErrors.schedArr && <span className="field-error">{fieldErrors.schedArr}</span>}
                  </label>
                  <label>
                    Interchange Station
                    <select
                      value={form.transferStn}
                      onChange={(e) => setForm({ ...form, transferStn: e.target.value })}
                    >
                      {Object.keys(stations).length > 0 ? (
                        Object.entries(stations).map(([code, st]) => (
                          <option key={code} value={code}>
                            {code} — {st.name} (MCT {st.mctMin}m)
                          </option>
                        ))
                      ) : (
                        <option value="CNB">CNB — Kanpur Central</option>
                      )}
                    </select>
                  </label>
                  <label>
                    Leg 2 Train No.
                    <input
                      value={form.leg2Train}
                      onChange={(e) => {
                        setForm({ ...form, leg2Train: e.target.value });
                        if (fieldErrors.leg2Train) setFieldErrors({ ...fieldErrors, leg2Train: "" });
                      }}
                      aria-invalid={Boolean(fieldErrors.leg2Train)}
                      required
                    />
                    {fieldErrors.leg2Train && <span className="field-error">{fieldErrors.leg2Train}</span>}
                  </label>
                  <label>
                    Leg 2 Sched. Departure
                    <input
                      type="time"
                      value={form.schedDep}
                      onChange={(e) => setForm({ ...form, schedDep: e.target.value })}
                      aria-invalid={Boolean(fieldErrors.schedDep)}
                      required
                    />
                    {fieldErrors.schedDep && <span className="field-error">{fieldErrors.schedDep}</span>}
                  </label>
                  <label>
                    Destination Station
                    <select
                      value={form.destStn}
                      onChange={(e) => {
                        setForm({ ...form, destStn: e.target.value });
                        if (fieldErrors.destStn) setFieldErrors({ ...fieldErrors, destStn: "" });
                      }}
                      aria-invalid={Boolean(fieldErrors.destStn)}
                    >
                      {Object.keys(stations).length > 0 ? (
                        Object.entries(stations).map(([code, st]) => (
                          <option key={code} value={code}>
                            {code} — {st.name}
                          </option>
                        ))
                      ) : (
                        <option value="PRYJ">PRYJ — Prayagraj Junction</option>
                      )}
                    </select>
                    {fieldErrors.destStn && <span className="field-error">{fieldErrors.destStn}</span>}
                  </label>
                  <label>
                    Platform-Change Pace
                    <select
                      value={form.profile}
                      onChange={(e) => setForm({ ...form, profile: e.target.value })}
                    >
                      <option value="easy">Easy (0.75x — light bag)</option>
                      <option value="normal">Normal (1.0x — standard)</option>
                      <option value="slow">Slow (1.5x — luggage / elders / wheelchair)</option>
                    </select>
                  </label>
                  <label>
                    Fog Condition
                    <select value={form.fog} onChange={(e) => setForm({ ...form, fog: e.target.value })}>
                      <option value="clear">Clear (&gt;1000m)</option>
                      <option value="light">Light Fog (500–1000m)</option>
                      <option value="moderate">Moderate Fog (200–500m)</option>
                      <option value="dense">Dense Fog (&lt;200m)</option>
                    </select>
                  </label>
                  <label style={{ gridColumn: "1 / -1" }}>
                    Tracking Mode
                    <select
                      value={form.provider}
                      onChange={(e) => {
                        const nextProv = e.target.value;
                        setForm({
                          ...form,
                          provider: nextProv,
                          useLiveWeather: nextProv === "railradar"
                        });
                      }}
                    >
                      <option value="railradar">Live Real-Time Trains (RailRadar + Open-Meteo)</option>
                      <option value="sim">Simulated Demo Scenarios (Fast-Forward Replay)</option>
                    </select>
                  </label>
                  {form.provider === "railradar" && (
                    <div style={{ gridColumn: "1 / -1", display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                      <button
                        type="button"
                        className="btn btn-outline btn-sm"
                        onClick={handleFetchRealSchedules}
                        disabled={fetchingSched}
                      >
                        <RefreshCw size={13} aria-hidden="true" />{" "}
                        {fetchingSched ? "Fetching Live Schedule..." : `Auto-Fill Real Timings at ${form.transferStn}`}
                      </button>
                      {schedNote && <span className="muted">{schedNote}</span>}
                    </div>
                  )}
                  {form.provider === "sim" && (
                    <label>
                      Demo Scenario
                      <select
                        value={form.scenario}
                        onChange={(e) => setForm({ ...form, scenario: e.target.value })}
                      >
                        {scenarios.length > 0 ? (
                          scenarios.map((sc) => (
                            <option key={sc.name} value={sc.name}>
                              {sc.title}
                            </option>
                          ))
                        ) : (
                          <option value="fog_patch">Fog Patch (Silent Feed)</option>
                        )}
                      </select>
                    </label>
                  )}
                  <label style={{ gridColumn: "1 / -1" }}>
                    Alert Email (AWS SNS — optional)
                    <input
                      type="email"
                      placeholder="you@example.com (receives AT_RISK / CRITICAL alerts)"
                      value={form.email}
                      onChange={(e) => {
                        setForm({ ...form, email: e.target.value });
                        if (fieldErrors.email) setFieldErrors({ ...fieldErrors, email: "" });
                      }}
                      aria-invalid={Boolean(fieldErrors.email)}
                    />
                    {fieldErrors.email && <span className="field-error">{fieldErrors.email}</span>}
                  </label>
                </div>

                {formCheck.gap.valid && (
                  <div className="gap-preview">
                    <span>
                      Scheduled gap: <strong>{formCheck.gap.gapMin} min</strong>
                      {formCheck.gap.crossesMidnight ? " (next day)" : ""}
                    </span>
                    <span>
                      Est. platform change (MCT): <strong>{formCheck.gap.mctMin} min</strong>
                    </span>
                    <span>
                      Spare buffer:{" "}
                      <strong style={{ color: formCheck.gap.bufferMin < 0 ? "#991b1b" : "#1f8a5b" }}>
                        {formCheck.gap.bufferMin >= 0 ? "+" : ""}
                        {formCheck.gap.bufferMin} min
                      </strong>
                    </span>
                  </div>
                )}

                {formCheck.warnings.length > 0 && (
                  <div className="form-warnings" role="status">
                    {formCheck.warnings.map((w, i) => (
                      <div key={i}>
                        <AlertTriangle size={12} aria-hidden="true" /> {w}
                      </div>
                    ))}
                  </div>
                )}

                {selectedScenarioObj && (
                  <p className="muted" style={{ marginTop: 10 }}>
                    <strong>Demo Scenario:</strong> {selectedScenarioObj.description}
                  </p>
                )}

                <label className="checkbox-row">
                  <input
                    type="checkbox"
                    checked={form.useLiveWeather}
                    onChange={(e) => setForm({ ...form, useLiveWeather: e.target.checked })}
                  />
                  Use live Open-Meteo visibility forecast (falls back to selected preset if unavailable)
                </label>

                <label className="checkbox-row">
                  <input
                    type="checkbox"
                    checked={form.leg2OriginatesAtTransfer}
                    onChange={(e) => setForm({ ...form, leg2OriginatesAtTransfer: e.target.checked })}
                  />
                  Connecting train starts its journey at {form.transferStn} (uses station-level weather only)
                </label>

                <div style={{ marginTop: 14, display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center" }}>
                  <button type="submit" className="btn btn-primary" disabled={loading}>
                    <ShieldCheck size={17} aria-hidden="true" /> {loading ? "Starting Protection..." : "Start Watching Connection"}
                  </button>
                  <span className="muted" style={{ fontSize: "0.78rem" }}>
                    Runs with simulated train updates (no live railway tracking feed connected).
                  </span>
                </div>
              </form>
            </section>

            <section className="card">
              <h2>
                <CloudFog size={18} color="#FF9900" aria-hidden="true" /> Live Corridor Visibility Preview ({activeStn})
              </h2>
              {weather?.segments?.length ? (
                <>
                  <p className="muted" style={{ marginTop: 0 }}>
                    Live forecast from <strong>Open-Meteo</strong> ({weather.kind}) · Worst ahead:{" "}
                    <strong>{Math.round(weather.minVisibilityM)} m</strong> (
                    {weather.isPartial ? `${weather.fogCategory} — partial coverage` : weather.fogCategory})
                  </p>
                  {weather.isPartial && weather.coverageWarning && (
                    <div className="badge warn" style={{ marginBottom: 8 }}>
                      <AlertTriangle size={12} aria-hidden="true" /> {weather.coverageWarning}
                    </div>
                  )}
                  <div className="weather-grid">
                    {weather.segments.map((seg) => (
                      <div key={seg.station} className="weather-seg">
                        <div style={{ fontWeight: 700, color: "#0B1F3A" }}>
                          {seg.station} · {seg.name}
                          {seg.isPartial ? " (partial)" : ""}
                        </div>
                        <div className="muted">
                          Min vis: <strong>{Math.round(seg.minVisibilityM)} m</strong> ({seg.fogCategory})
                        </div>
                        <div className="muted">
                          {seg.tempC != null ? `${seg.tempC}°C` : "Temp N/A"} · Humidity{" "}
                          {seg.humidityPct != null ? `${seg.humidityPct}%` : "N/A"}
                        </div>
                      </div>
                    ))}
                  </div>
                </>
              ) : weather?.source === "manual-preset" ? (
                <div className="badge warn">
                  <AlertTriangle size={12} aria-hidden="true" />{" "}
                  {weather.coverageWarning || "Live weather forecast unavailable — using fallback preset."}
                </div>
              ) : weatherLoading ? (
                <p className="muted">Fetching live Open-Meteo corridor visibility...</p>
              ) : weatherError ? (
                <div>
                  <div className="badge warn" style={{ marginBottom: 8 }}>
                    <AlertTriangle size={12} aria-hidden="true" /> {weatherError}
                  </div>
                  <div>
                    <button type="button" className="btn btn-outline btn-sm" onClick={() => loadWeather(activeStn)}>
                      <RefreshCw size={13} aria-hidden="true" /> Retry weather
                    </button>
                  </div>
                </div>
              ) : (
                <p className="muted">No live weather preview loaded — do not assume clear conditions.</p>
              )}

              <div className="disclaimer">
                Fog Mode combines heuristic delay drift, staleness-growing uncertainty, independent leg-2
                monitoring, and AWS EventBridge + SNS proactive alerts. Risk scores are uncalibrated heuristics,
                not calibrated probabilities.
              </div>
            </section>
          </div>
        ) : (
          <>
            {subStatus === "pending_confirmation" && (
              <div className="demo-bar" role="status" style={{ background: "#eef5ff", borderColor: "#b6d2fa" }}>
                <Bell size={16} color="#0B57D0" aria-hidden="true" />
                <span>
                  <strong>Confirm your email:</strong> Check your inbox for the AWS SNS confirmation link so
                  alert emails can be delivered.
                </span>
              </div>
            )}

            {/* Risk Summary Banner */}
            <div className={`risk-banner risk-${tripState}`} role="status" aria-live="polite">
              <div className="risk-banner-main">
                <div className="risk-state">
                  Connection Status · {stateMeta.label}
                </div>
                <div className="risk-pct">
                  {tripState === "DISRUPTED" ? "DISRUPTED" : scorePct != null ? `${scorePct}%` : "N/A"}
                </div>
                <div style={{ fontSize: "0.9rem", opacity: 0.96 }}>
                  {tripState === "DISRUPTED"
                    ? formatDisruptionReason(trip.disruptionReason)
                    : scorePct != null
                      ? `Uncalibrated risk score (not a calibrated probability) · train ${trip.leg2?.train} at ${trip.transferStn}${scoreRange ? ` · range ${scoreRange}` : ""}`
                      : "Risk score unavailable — insufficient or unknown train status"}
                </div>
                <div className="risk-plain">
                  {stateMeta.summary} {stateMeta.action}
                </div>
                {trip.conditionalOnLeg2Schedule && tripState !== "DISRUPTED" && (
                  <div className="risk-plain" style={{ opacity: 0.92 }}>
                    Note: Connecting train status is unavailable — this estimate assumes scheduled departure.
                  </div>
                )}
              </div>
              <div className="risk-banner-meta">
                <div style={{ fontWeight: 700, fontSize: "1rem" }}>
                  Train {trip.leg1?.train} → {trip.transferStn} → Train {trip.leg2?.train}
                  {trip.destStn ? ` (${trip.destStn})` : ""}
                </div>
                <div style={{ fontSize: "0.85rem", opacity: 0.92 }}>
                  Clock: {fmtClock(trip.simNowMin)}
                  {trip.scenario ? ` · Scenario: ${trip.scenario}` : ""} · Status: {trip.status}
                  {trip.crossesMidnight ? " · Overnight" : ""}
                </div>
                <div className="risk-banner-badges">
                  {simulated ? (
                    <span className="badge warn">Simulated demo data — not live</span>
                  ) : (
                    <span className="badge">{trip.dataKind || "observed"} · {trip.dataSource || "feed"}</span>
                  )}
                  {trip.uncertaintyLevel && (
                    <span className="badge neutral">
                      Uncertainty: {String(trip.uncertaintyLevel).replace(/_/g, " ")}
                    </span>
                  )}
                  {trip.confidence && (
                    <span className="badge neutral">Confidence: {trip.confidence}</span>
                  )}
                  {trip.weatherIsPartial && (
                    <span className="badge warn">
                      <AlertTriangle size={12} aria-hidden="true" /> Incomplete weather coverage
                    </span>
                  )}
                  {trip.staleMin != null && Number(trip.staleMin) >= 45 && (
                    <span className="badge danger">
                      <AlertTriangle size={12} aria-hidden="true" /> Feed silent {Math.round(Number(trip.staleMin))}m
                    </span>
                  )}
                </div>
              </div>
            </div>

            {visibleReasons.length > 0 && (
              <section className="card reasons-card" aria-label="Why uncertainty or caution applies">
                <div className="reasons-title">
                  <AlertTriangle size={15} color="#92400e" aria-hidden="true" />
                  <span>What affects confidence right now</span>
                </div>
                <ul className="reasons-list">
                  {visibleReasons.map((code) => (
                    <li key={code}>{formatUncertaintyReason(code)}</li>
                  ))}
                </ul>
              </section>
            )}

            {/* Simulation / Trip Controls */}
            <div className="demo-bar">
              <strong style={{ fontSize: "0.82rem", color: "#0B1F3A" }}>
                {simulated ? "Simulation Controls (demo):" : "Trip Controls:"}
              </strong>
              <button
                type="button"
                className="btn btn-primary btn-sm"
                onClick={handleTick}
                disabled={ticking || trip.status === "ENDED"}
              >
                <FastForward size={14} aria-hidden="true" /> {ticking ? "Ticking..." : "Step +10 min"}
              </button>
              <button
                type="button"
                className={`btn btn-sm ${autoPlay ? "btn-danger" : "btn-orange"}`}
                onClick={() => setAutoPlay((v) => !v)}
                disabled={trip.status === "ENDED"}
              >
                {autoPlay ? <Pause size={14} aria-hidden="true" /> : <Play size={14} aria-hidden="true" />}{" "}
                {autoPlay ? "Pause Auto-Play" : "Auto-Play Scenario"}
              </button>
              <button
                type="button"
                className={`btn btn-sm ${trip.dropFeed ? "btn-danger" : "btn-outline"}`}
                onClick={() => handlePatch({ dropFeed: !trip.dropFeed })}
              >
                <Radio size={14} aria-hidden="true" /> {trip.dropFeed ? "Leg 1 Dropped (Restore)" : "Drop Leg 1 Feed"}
              </button>
              <button
                type="button"
                className={`btn btn-sm ${trip.dropFeedLeg2 ? "btn-danger" : "btn-outline"}`}
                onClick={() => handlePatch({ dropFeedLeg2: !trip.dropFeedLeg2 })}
              >
                <Radio size={14} aria-hidden="true" /> {trip.dropFeedLeg2 ? "Leg 2 Dropped (Restore)" : "Drop Leg 2 Feed"}
              </button>
              <button
                type="button"
                className={`btn btn-sm ${trip.useLiveWeather ? "btn-primary" : "btn-outline"}`}
                onClick={() => handlePatch({ useLiveWeather: !trip.useLiveWeather })}
              >
                <CloudFog size={14} aria-hidden="true" /> Live Weather: {trip.useLiveWeather ? "On" : "Off"}
              </button>
              <select
                aria-label={trip.useLiveWeather ? "Fallback fog preset" : "Manual fog preset"}
                value={trip.fog || "dense"}
                onChange={(e) => handlePatch({ fog: e.target.value })}
                style={{ padding: "5px 8px", fontSize: "0.8rem" }}
              >
                <option value="clear">{trip.useLiveWeather ? "Fallback: Clear" : "Preset: Clear"}</option>
                <option value="light">{trip.useLiveWeather ? "Fallback: Light" : "Preset: Light"}</option>
                <option value="moderate">{trip.useLiveWeather ? "Fallback: Moderate" : "Preset: Moderate"}</option>
                <option value="dense">{trip.useLiveWeather ? "Fallback: Dense" : "Preset: Dense"}</option>
              </select>
              <button type="button" className="btn btn-outline btn-sm" onClick={() => refreshTrip(tripId)}>
                <RefreshCw size={13} aria-hidden="true" /> Refresh
              </button>
            </div>

            {/* Key Metrics */}
            {(() => {
              const leg1Badge = formatTrainDataStatus(trip.leg1Status, trip.leg1DataStatus);
              const leg2Badge = formatTrainDataStatus(trip.leg2Status, trip.leg2DataStatus);
              const connDelay = formatConnectingDelay(trip);
              return (
                <div className="metrics-row">
                  <div className="metric">
                    <div className="k">Feeder Train ({trip.leg1?.train})</div>
                    <div className="v">
                      {trip.mu != null ? (
                        <>
                          {Number(trip.mu) >= 0 ? "+" : ""}
                          {Math.round(Number(trip.mu))}m{" "}
                          <span className="muted">
                            ({trip.sigma != null ? `±${Math.round(Number(trip.sigma))}m` : "±N/A"})
                          </span>
                        </>
                      ) : (
                        <span className="muted">Unavailable</span>
                      )}
                    </div>
                    <div className="metric-sub">
                      <span className={`badge ${leg1Badge.tone}`}>{leg1Badge.label}</span>
                    </div>
                  </div>
                  <div className="metric">
                    <div className="k">Connecting Train ({trip.leg2?.train})</div>
                    <div className="v">
                      {connDelay.muted ? (
                        <span className="muted" style={connDelay.tone === "danger" ? { color: "#991b1b" } : undefined}>
                          {connDelay.text}
                        </span>
                      ) : (
                        connDelay.text
                      )}
                    </div>
                    <div className="metric-sub">
                      <span className={`badge ${leg2Badge.tone}`}>{leg2Badge.label}</span>
                    </div>
                  </div>
                  <div className="metric">
                    <div className="k">Planned Buffer</div>
                    <div className="v">
                      {Math.round(Number(trip.gapMin || 0) - Number(trip.mctMin || 0))} min
                    </div>
                    <div className="metric-sub muted">
                      Gap {Math.round(Number(trip.gapMin || 0))}m − MCT {Math.round(Number(trip.mctMin || 0))}m
                      {trip.crossesMidnight ? " · next day" : ""}
                    </div>
                  </div>
                  <div className="metric">
                    <div className="k">Data Freshness</div>
                    <div
                      className="v"
                      style={{
                        color: trip.staleMin != null && Number(trip.staleMin) >= 45 ? "#991b1b" : "#0B1F3A"
                      }}
                    >
                      {trip.staleMin != null ? (
                        fmtMinutes(trip.staleMin, "min old")
                      ) : (
                        <span className="muted">Unavailable</span>
                      )}
                    </div>
                    {(trip.staleMinLeg1 != null || trip.staleMinLeg2 != null) && (
                      <div className="metric-sub muted">
                        L1: {trip.staleMinLeg1 != null ? `${Math.round(Number(trip.staleMinLeg1))}m` : "N/A"} · L2:{" "}
                        {trip.staleMinLeg2 != null ? `${Math.round(Number(trip.staleMinLeg2))}m` : "N/A"}
                      </div>
                    )}
                  </div>
                  <div className="metric">
                    <div className="k">Alerts Logged</div>
                    <div className="v">{alerts.length}</div>
                    <div className="metric-sub muted">
                      {trip.email ? "Email configured" : "No email set"}
                    </div>
                  </div>
                </div>
              );
            })()}

            <div className="grid-2">
              <div>
                {/* Risk Score Chart */}
                <section className="card">
                  <h2>Uncalibrated Connection-Risk Score Over Time</h2>
                  <div
                    style={{ width: "100%", height: 250 }}
                    role="img"
                    aria-label="Line chart of uncalibrated connection-risk score over time"
                  >
                    {chartData.length > 0 ? (
                      <ResponsiveContainer>
                        <AreaChart data={chartData} margin={{ top: 10, right: 16, left: -12, bottom: 0 }}>
                          <CartesianGrid strokeDasharray="3 3" stroke="#e2e9f4" />
                          <XAxis dataKey="time" fontSize={12} />
                          <YAxis domain={[0, 100]} unit="%" fontSize={12} />
                          <Tooltip
                            formatter={(v) => [v != null ? `${v}%` : "Unavailable", "Risk score (uncalibrated)"]}
                          />
                          <ReferenceLine y={20} stroke="#b4690e" strokeDasharray="4 4" />
                          <ReferenceLine y={50} stroke="#e05a1f" strokeDasharray="4 4" />
                          <ReferenceLine y={80} stroke="#c92a2a" strokeDasharray="4 4" />
                          <Area
                            type="monotone"
                            dataKey="pct"
                            connectNulls={false}
                            stroke="#0B57D0"
                            strokeWidth={2.5}
                            fill="#dbeafe"
                            fillOpacity={0.7}
                          />
                        </AreaChart>
                      </ResponsiveContainer>
                    ) : (
                      <div className="empty-chart muted">
                        No evaluation snapshots yet. Step forward or wait for the next update to plot the risk trend.
                      </div>
                    )}
                  </div>
                  <div className="disclaimer">
                    Dashed lines mark Watch (20%), At Risk (50%), and Critical (80%) alert thresholds (uncalibrated heuristic).
                  </div>
                  <details className="diag-details">
                    <summary>Technical estimate details (uncalibrated heuristic)</summary>
                    <dl className="diag-grid">
                      <dt>Score kind</dt>
                      <dd>{trip.riskScoreKind || "uncalibrated_heuristic_score"} (not calibrated)</dd>
                      <dt>Data source</dt>
                      <dd>{trip.dataSource || "simulator"} ({trip.dataKind || "simulated"})</dd>
                      <dt>Leg 1 weather model</dt>
                      <dd>{formatFogParamSource(trip.fogParamSource)}</dd>
                      <dt>Leg 2 weather model</dt>
                      <dd>{formatFogParamSource(trip.fogParamSourceConn)}</dd>
                      <dt>Delay correlation (ρ)</dt>
                      <dd>
                        {trip.rhoUsed != null ? Number(trip.rhoUsed).toFixed(2) : "0.00"} ·{" "}
                        {formatRhoSource(trip.rhoSource)}
                      </dd>
                      <dt>Trend points used</dt>
                      <dd>
                        L1: {trip.trendPointsUsed != null ? trip.trendPointsUsed : "N/A"} · L2:{" "}
                        {trip.trendPointsUsedConn != null ? trip.trendPointsUsedConn : "N/A"}
                      </dd>
                      <dt>Shortfall / base SD</dt>
                      <dd>
                        {trip.shortfallMin != null ? `${Number(trip.shortfallMin).toFixed(1)}m` : "N/A"} /{" "}
                        {trip.baseSd != null ? `${Number(trip.baseSd).toFixed(1)}m` : "N/A"}
                      </dd>
                      <dt>Range SD / conflict SD</dt>
                      <dd>
                        {trip.staleSd != null ? `${Number(trip.staleSd).toFixed(1)}m` : "N/A"} / L1{" "}
                        {trip.sigmaConflict != null ? `${Number(trip.sigmaConflict).toFixed(1)}m` : "0.0m"}, L2{" "}
                        {trip.sigmaConflictConn != null ? `${Number(trip.sigmaConflictConn).toFixed(1)}m` : "0.0m"}
                      </dd>
                    </dl>
                  </details>
                </section>

                {/* Grounded AI Explainer */}
                <section className="card">
                  <h2>
                    <MessageSquare size={18} color="#0B57D0" aria-hidden="true" /> Focused Journey Explainer
                  </h2>
                  <div className="chips">
                    {[
                      "Why is my connection risky?",
                      "How fresh is the data?",
                      "How much buffer time do I have?",
                      "What are my next trains?"
                    ].map((q) => (
                      <button type="button" key={q} className="chip" onClick={() => handleExplain(q)} disabled={explaining}>
                        {q}
                      </button>
                    ))}
                  </div>
                  <div className="ask-row">
                    <input
                      aria-label="Ask a question about your connection"
                      style={{ flex: 1, minWidth: 0 }}
                      placeholder="Ask about your connection risk, freshness, or options..."
                      value={question}
                      onChange={(e) => setQuestion(e.target.value)}
                      onKeyDown={(e) => e.key === "Enter" && handleExplain()}
                    />
                    <button type="button" className="btn btn-primary btn-sm" onClick={() => handleExplain()} disabled={explaining}>
                      {explaining ? "..." : "Ask"}
                    </button>
                  </div>
                  {explanation && (
                    <div className="explain-box">
                      <div style={{ fontWeight: 600, marginBottom: 6 }}>{explanation.answer}</div>
                      <ul style={{ margin: "4px 0 6px", paddingLeft: 18, fontSize: "0.82rem", color: "#42546e" }}>
                        {(explanation.facts || []).map((f, idx) => (
                          <li key={idx}>{f}</li>
                        ))}
                      </ul>
                      <div className="muted" style={{ fontSize: "0.74rem" }}>
                        Engine: {explanation.engine} · {explanation.disclaimer}
                      </div>
                    </div>
                  )}
                </section>
              </div>

              <div>
                {/* Next Candidate Connecting Services */}
                <section className="card">
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap", marginBottom: 10 }}>
                    <h2 style={{ margin: 0 }}>
                      <Train size={18} color="#0B57D0" aria-hidden="true" /> Backup Options from {trip.transferStn}
                      {trip.destStn ? ` → ${trip.destStn}` : ""}
                    </h2>
                    {recommendations?.coverageStatus && recommendations.coverageStatus !== "COMPLETE" && (
                      <span className={`badge ${recommendations.coverageStatus === "WITHHELD" ? "danger" : "warn"}`}>
                        Coverage: {String(recommendations.coverageStatus).replace(/_/g, " ")}
                      </span>
                    )}
                  </div>
                  {(tripState === "DISRUPTED" || tripState === "UNKNOWN" || rawScore == null || Number(rawScore) >= 0.5) && (
                    <div
                      className={`badge ${tripState === "DISRUPTED" || (rawScore != null && Number(rawScore) >= 0.5) ? "danger" : "warn"}`}
                      style={{ marginBottom: 10 }}
                    >
                      {tripState === "DISRUPTED"
                        ? "Journey disrupted — review backup options and verify official status"
                        : rawScore == null || tripState === "UNKNOWN"
                          ? "Risk score or train status is unavailable — check backup options and verify officially"
                          : `Original train ${trip.leg2?.train} has an elevated risk score — candidate options below`}
                    </div>
                  )}
                  {recommendations?.warnings?.length > 0 && (
                    <div className="muted" style={{ fontSize: "0.78rem", marginBottom: 8 }}>
                      {recommendations.warnings.map((w, i) => (
                        <div key={i}>• {w}</div>
                      ))}
                    </div>
                  )}
                  {options.length > 0 ? (
                    options.map((opt) => {
                      const ver = formatOptionVerification(opt);
                      const margin = formatMarginBadge(opt);
                      const matchType = String(opt.destinationMatch || "").toUpperCase();
                      return (
                        <div key={`${opt.train}-${opt.depMin}-${opt.dayOffset ?? 0}`} className="option-item">
                          <div style={{ flex: 1, minWidth: 200 }}>
                            <div style={{ fontWeight: 700, color: "#0B1F3A" }}>
                              {opt.depLabel} · {opt.train} {opt.name}
                              {opt.departureDate ? <span className="muted" style={{ fontWeight: 500 }}> ({opt.departureDate})</span> : null}
                            </div>
                            <div className="muted">
                              Towards {opt.destination}
                              {matchType === "INTERMEDIATE" ? " (intermediate stop)" : ""}
                              {opt.estimatedDepLabel && opt.estimatedDepLabel !== opt.depLabel
                                ? ` · est. dep ${opt.estimatedDepLabel}`
                                : ""}
                              {opt.estimatedDelayMin != null && opt.estimatedDelayMin > 0
                                ? ` (+${Math.round(opt.estimatedDelayMin)}m delay)`
                                : ""}
                            </div>
                            <div style={{ display: "flex", gap: 4, flexWrap: "wrap", marginTop: 5 }}>
                              {opt.isDemoData && (
                                <span className="badge warn">Demo timetable — not live</span>
                              )}
                              <span className={`badge ${ver.tone}`}>{ver.label}</span>
                              {margin && <span className={`badge ${margin.tone}`}>{margin.label}</span>}
                              {opt.dataConfidence && (
                                <span className="badge neutral">{opt.dataConfidence} confidence</span>
                              )}
                            </div>
                            {Array.isArray(opt.uncertaintyLabels) && opt.uncertaintyLabels.length > 0 && (
                              <div className="muted" style={{ fontSize: "0.75rem", marginTop: 4 }}>
                                {opt.uncertaintyLabels.map((l) => String(l).replace(/_/g, " ")).join(" · ")}
                              </div>
                            )}
                            {opt.advisory && (
                              <div className="muted" style={{ fontSize: "0.76rem", marginTop: 2 }}>
                                {opt.advisory}
                              </div>
                            )}
                          </div>
                          <div className="option-wait">
                            <span className="badge">Wait ~{opt.waitMin}m</span>
                            {opt.mctMin != null && opt.recommendedSafetyMarginMin != null && (
                              <span className="muted" style={{ fontSize: "0.72rem" }}>
                                MCT {Math.round(Number(opt.mctMin))}m + {Math.round(Number(opt.recommendedSafetyMarginMin))}m safety
                              </span>
                            )}
                          </div>
                        </div>
                      );
                    })
                  ) : (
                    <p className="muted">
                      {recommendations?.explanation || `No suitable later departures found from ${trip.transferStn} in the available timetable.`}
                    </p>
                  )}
                  <div className="disclaimer">
                    Ranked heuristically by destination match, transfer margin (MCT {trip.mctMin}m + safety margin), confidence,
                    and departure time. Demo timetable entries are not verified live services — confirm status and seats officially.
                  </div>
                </section>

                {/* Alert History */}
                <section className="card">
                  <h2>
                    <Bell size={18} color="#FF9900" aria-hidden="true" /> Proactive Alert History
                  </h2>
                  {alerts.length > 0 ? (
                    alerts.map((a, idx) => {
                      const st = String(a.state || "UNKNOWN");
                      const tone =
                        st === "CRITICAL" || st === "DISRUPTED"
                          ? "danger"
                          : st === "SAFE"
                            ? "safe"
                            : "warn";
                      return (
                        <div key={idx} className="alert-item">
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                            <strong>
                              {fmtClock(a.nowMin)} · {(STATE_META[st]?.label || st).toUpperCase()}
                            </strong>
                            <span className={`badge ${tone}`}>
                              {a.p != null ? `Uncalibrated score ${Math.round(Number(a.p) * 100)}%` : "Score N/A"}
                            </span>
                          </div>
                          <div className="muted" style={{ marginTop: 3 }}>
                            {a.why || "Status updated"} · Feed age:{" "}
                            {a.staleMin != null ? `${Math.round(Number(a.staleMin))}m` : "Unavailable"}
                          </div>
                        </div>
                      );
                    })
                  ) : (
                    <p className="muted">
                      No alerts fired yet. {simulated ? "Step forward or Auto-Play the scenario to test proactive alerts." : "Alerts appear here when connection status changes materially."}
                    </p>
                  )}
                </section>

                {/* Route-Specific Weather Card (Feeder & Connecting) */}
                {(() => {
                  const leg1Wx = trip.weather || null;
                  const leg2Wx = trip.weatherLeg2 || null;
                  const leg1Segs = (trip.useLiveWeather ? leg1Wx?.segments : null) || weather?.segments || [];
                  const leg1Fog = trip.effectiveFog || trip.fog || "dense";
                  const leg2Fog = trip.effectiveFogLeg2 || leg2Wx?.fogCategory || leg1Fog;
                  const leg1Vis = trip.visibilityMLeg1 ?? (leg1Wx?.source === "open-meteo" ? leg1Wx.minVisibilityM : null);
                  const leg2Vis = trip.visibilityMLeg2 ?? (leg2Wx?.source === "open-meteo" ? leg2Wx.minVisibilityM : null);
                  return (
                    <section className="card">
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap", marginBottom: 8 }}>
                        <h2 style={{ margin: 0 }}>
                          <CloudFog size={18} color="#FF9900" aria-hidden="true" /> Weather &amp; Visibility by Leg
                        </h2>
                        <span className={`badge ${trip.useLiveWeather ? "" : "neutral"}`}>
                          {trip.useLiveWeather ? "Live Open-Meteo" : `Manual preset (${leg1Fog})`}
                        </span>
                      </div>

                      {!trip.useLiveWeather && (
                        <p className="muted" style={{ marginTop: 0, marginBottom: 8 }}>
                          Risk calculation is using your manually selected <strong>{leg1Fog}</strong> preset.
                          {leg1Segs.length > 0 ? " Station readings below are a live preview only." : ""}
                        </p>
                      )}

                      <div className="leg-weather-grid">
                        <div className="weather-seg">
                          <div style={{ fontWeight: 700, color: "#0B1F3A" }}>
                            Feeder · Train {trip.leg1?.train} (into {trip.transferStn})
                          </div>
                          <div className="muted">
                            Fog: <strong>{leg1Fog}</strong>
                            {leg1Vis != null ? ` · Min vis ${Math.round(Number(leg1Vis))} m` : " · Visibility unavailable"}
                          </div>
                          {trip.useLiveWeather && leg1Wx?.routeBasis && (
                            <div className="muted" style={{ fontSize: "0.75rem" }}>
                              {formatRouteBasis(leg1Wx.routeBasis)}
                            </div>
                          )}
                          {trip.useLiveWeather && trip.weatherIsPartial && trip.weatherCoverageWarning && (
                            <div className="badge warn" style={{ marginTop: 5 }}>
                              <AlertTriangle size={12} aria-hidden="true" /> {trip.weatherCoverageWarning}
                            </div>
                          )}
                        </div>

                        <div className="weather-seg">
                          <div style={{ fontWeight: 700, color: "#0B1F3A" }}>
                            Connecting · Train {trip.leg2?.train} (from {trip.transferStn})
                          </div>
                          <div className="muted">
                            Fog: <strong>{leg2Fog}</strong>
                            {leg2Vis != null ? ` · Min vis ${Math.round(Number(leg2Vis))} m` : " · Visibility unavailable"}
                          </div>
                          {trip.useLiveWeather && leg2Wx?.routeBasis && (
                            <div className="muted" style={{ fontSize: "0.75rem" }}>
                              {formatRouteBasis(leg2Wx.routeBasis)}
                            </div>
                          )}
                          {trip.useLiveWeather && leg2Wx && (
                            <div style={{ marginTop: 4 }}>
                              <span className={`badge ${trip.weatherLeg2RouteSpecific ? "safe" : "warn"}`}>
                                {trip.weatherLeg2RouteSpecific ? "Route-specific" : "Not route-specific"}
                              </span>
                            </div>
                          )}
                          {trip.useLiveWeather && (trip.weatherLeg2CoverageWarning || leg2Wx?.coverageWarning) && (
                            <div className="muted" style={{ fontSize: "0.75rem", marginTop: 4 }}>
                              {trip.weatherLeg2CoverageWarning || leg2Wx?.coverageWarning}
                            </div>
                          )}
                        </div>
                      </div>

                      {leg1Segs.length > 0 ? (
                        <>
                          <div className="muted" style={{ fontSize: "0.76rem", margin: "10px 0 6px" }}>
                            Corridor stations ({trip.useLiveWeather ? "evaluated Open-Meteo" : "live preview"}):
                          </div>
                          <div className="weather-grid">
                            {leg1Segs.map((seg) => (
                              <div key={seg.station} className="weather-seg">
                                <div style={{ fontWeight: 700 }}>
                                  {seg.station}
                                  {seg.isPartial ? " (partial)" : ""}
                                </div>
                                <div className="muted">
                                  Vis: {seg.minVisibilityM != null ? `${Math.round(seg.minVisibilityM)} m` : "N/A"}
                                </div>
                                <div className="muted">
                                  {seg.tempC != null ? `${seg.tempC}°C` : "Temp N/A"} ·{" "}
                                  {seg.humidityPct != null ? `${seg.humidityPct}% RH` : "RH N/A"}
                                </div>
                              </div>
                            ))}
                          </div>
                        </>
                      ) : trip.useLiveWeather ? (
                        <p className="muted" style={{ marginTop: 8, marginBottom: 0 }}>
                          No live weather observations available — do not assume clear conditions.
                        </p>
                      ) : null}
                    </section>
                  );
                })()}
              </div>
            </div>
          </>
        )}
      </main>
    </div>
  );
}
