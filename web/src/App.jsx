import React, { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  Bell,
  CloudFog,
  FastForward,
  MessageSquare,
  Pause,
  Play,
  PlusCircle,
  Radio,
  RefreshCw,
  ShieldCheck,
  Train,
  WifiOff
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

const CACHE_KEY = "fogmode_last_trip_v1";

function fmtClock(simMin) {
  const m = Number(simMin || 0);
  const total = 10 * 60 + m; // demo origin 10:00
  const hh = Math.floor(total / 60) % 24;
  const mm = Math.round(total % 60);
  return `${String(hh).padStart(2, "0")}:${String(mm).padStart(2, "0")}`;
}

export default function App() {
  const [apiOk, setApiOk] = useState(null);
  const [scenarios, setScenarios] = useState([]);
  const [stations, setStations] = useState({});
  const [weather, setWeather] = useState(null);

  const [form, setForm] = useState({
    leg1Train: "12424",
    schedArr: "14:00",
    transferStn: "CNB",
    leg2Train: "12418",
    schedDep: "14:45",
    destStn: "PRYJ",
    profile: "normal",
    fog: "dense",
    scenario: "fog_patch",
    email: "",
    useLiveWeather: false
  });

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
      .catch(() => {});

    // Restore cached trip if available
    try {
      const cached = JSON.parse(localStorage.getItem(CACHE_KEY) || "null");
      if (cached?.trip?.tripId && cached.trip.status === "ACTIVE") {
        setTripId(cached.trip.tripId);
        setData(cached);
      }
    } catch {}
  }, []);

  // Fetch live Open-Meteo corridor weather for selected interchange
  const activeStn = data?.trip?.transferStn || form.transferStn;
  useEffect(() => {
    if (!activeStn) return;
    api
      .weather(activeStn)
      .then(setWeather)
      .catch(() => setWeather(null));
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
    refreshTrip(tripId);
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
      } catch {
        setAutoPlay(false);
      }
    }, 1400);
    return () => clearInterval(autoRef.current);
  }, [autoPlay, tripId]);

  const handleCreate = async (e) => {
    e.preventDefault();
    setError("");
    setLoading(true);
    setExplanation(null);
    setAutoPlay(false);
    try {
      const res = await api.createTrip({
        email: form.email.trim(),
        leg1: {
          train: form.leg1Train,
          date: new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" }),
          schedArr: form.schedArr
        },
        leg2: {
          train: form.leg2Train,
          schedDep: form.schedDep
        },
        transferStn: form.transferStn,
        destStn: form.destStn,
        profile: form.profile,
        fog: form.fog,
        provider: "sim",
        scenario: form.scenario,
        useLiveWeather: form.useLiveWeather
      });
      setTripId(res.tripId);
      setSubStatus(res.subscriptionStatus);
      await refreshTrip(res.tripId);
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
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
      } catch {}
    }
    localStorage.removeItem(CACHE_KEY);
    setTripId(null);
    setData(null);
    setExplanation(null);
    setSubStatus(null);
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

  const selectedScenarioObj = scenarios.find((s) => s.name === form.scenario);

  return (
    <div>
      <header className="topbar">
        <div className="brand">
          <CloudFog size={28} color="#FF9900" />
          <div>
            <h1>Fog Mode</h1>
            <span>Intelligent Railway Connection Protection · AWS Serverless</span>
          </div>
        </div>
        <div className="topbar-right">
          {apiOk === true && <span className="pill ok">AWS ap-south-1 Live</span>}
          {apiOk === false && <span className="pill offline">API Unreachable</span>}
          {offlineMode && (
            <span className="pill offline">
              <WifiOff size={13} /> Cached Offline View
            </span>
          )}
          {trip && (
            <button className="btn btn-outline btn-sm" onClick={handleStopTrip}>
              <PlusCircle size={14} /> New Journey
            </button>
          )}
        </div>
      </header>

      <main className="container">
        {error && <div className="error-box">{error}</div>}

        {!trip ? (
          <div className="grid-2">
            <section className="card">
              <h2>
                <Train size={18} color="#0B57D0" /> Plan Your Two-Train Journey
              </h2>
              <form onSubmit={handleCreate}>
                <div className="form-grid">
                  <label>
                    Leg 1 Train No.
                    <input
                      value={form.leg1Train}
                      onChange={(e) => setForm({ ...form, leg1Train: e.target.value })}
                      required
                    />
                  </label>
                  <label>
                    Leg 1 Sched. Arrival
                    <input
                      type="time"
                      value={form.schedArr}
                      onChange={(e) => setForm({ ...form, schedArr: e.target.value })}
                      required
                    />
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
                      onChange={(e) => setForm({ ...form, leg2Train: e.target.value })}
                      required
                    />
                  </label>
                  <label>
                    Leg 2 Sched. Departure
                    <input
                      type="time"
                      value={form.schedDep}
                      onChange={(e) => setForm({ ...form, schedDep: e.target.value })}
                      required
                    />
                  </label>
                  <label>
                    Destination Station
                    <select
                      value={form.destStn}
                      onChange={(e) => setForm({ ...form, destStn: e.target.value })}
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
                  <label style={{ gridColumn: "1 / -1" }}>
                    Alert Email (AWS SNS — optional)
                    <input
                      type="email"
                      placeholder="you@example.com (receives live AT_RISK / CRITICAL alerts)"
                      value={form.email}
                      onChange={(e) => setForm({ ...form, email: e.target.value })}
                    />
                  </label>
                </div>

                {selectedScenarioObj && (
                  <p className="muted" style={{ marginTop: 10 }}>
                    <strong>Scenario:</strong> {selectedScenarioObj.description}
                  </p>
                )}

                <label
                  style={{
                    flexDirection: "row",
                    alignItems: "center",
                    gap: 8,
                    marginTop: 10,
                    cursor: "pointer"
                  }}
                >
                  <input
                    type="checkbox"
                    checked={form.useLiveWeather}
                    onChange={(e) => setForm({ ...form, useLiveWeather: e.target.checked })}
                  />
                  Use live Open-Meteo corridor visibility to auto-classify fog
                </label>

                <div style={{ marginTop: 14, display: "flex", gap: 10, flexWrap: "wrap" }}>
                  <button type="submit" className="btn btn-primary" disabled={loading}>
                    <ShieldCheck size={17} /> {loading ? "Starting Protection..." : "Start Watching Connection"}
                  </button>
                </div>
              </form>
            </section>

            <section className="card">
              <h2>
                <CloudFog size={18} color="#FF9900" /> Live Corridor Visibility ({activeStn})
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
                      <AlertTriangle size={12} /> {weather.coverageWarning}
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
                  <AlertTriangle size={12} />{" "}
                  {weather.coverageWarning || "Live weather forecast unavailable — using fallback preset."}
                </div>
              ) : (
                <p className="muted">Fetching live Open-Meteo corridor visibility...</p>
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
              <div className="demo-bar" style={{ background: "#eef5ff", borderColor: "#b6d2fa" }}>
                <Bell size={16} color="#0B57D0" />
                <span>
                  <strong>Confirm your email:</strong> Check your inbox for the AWS SNS confirmation link so
                  alert emails can be delivered.
                </span>
              </div>
            )}

            {/* Live Risk Banner */}
            <div className={`risk-banner risk-${tripState}`}>
              <div>
                <div className="risk-state">
                  Connection Status · {tripState.replace("_", " ")}
                </div>
                <div className="risk-pct">
                  {tripState === "DISRUPTED" ? "DISRUPTED" : scorePct != null ? `${scorePct}%` : "N/A"}
                </div>
                <div style={{ fontSize: "0.9rem", opacity: 0.95 }}>
                  {tripState === "DISRUPTED"
                    ? `Operational disruption (${String(trip.disruptionReason || "check live status").replace(/_/g, " ")})`
                    : scorePct != null
                      ? `uncalibrated risk score (not a calibrated probability) · train ${trip.leg2?.train} at ${trip.transferStn}${scoreRange ? ` · band ${scoreRange}` : ""}`
                      : "Risk score unavailable — insufficient or unknown live status"}
                </div>
              </div>
              <div style={{ textAlign: "right" }}>
                <div style={{ fontWeight: 700, fontSize: "1rem" }}>
                  Train {trip.leg1?.train} → {trip.transferStn} → Train {trip.leg2?.train}{trip.destStn ? ` (${trip.destStn})` : ""}
                </div>
                <div style={{ fontSize: "0.85rem", opacity: 0.92 }}>
                  Clock: {fmtClock(trip.simNowMin)} · Scenario: {trip.scenario} · Status: {trip.status}
                </div>
                <div style={{ marginTop: 6, display: "flex", gap: 6, justifyContent: "flex-end", flexWrap: "wrap" }}>
                  <span className="badge">{trip.dataKind || "simulated"}</span>
                  <span className="badge">{trip.dataSource || "simulator"}</span>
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
                      <AlertTriangle size={12} /> Incomplete weather coverage
                    </span>
                  )}
                  {trip.staleMin != null && Number(trip.staleMin) >= 45 && (
                    <span className="badge danger">
                      <AlertTriangle size={12} /> Feed silent {Math.round(Number(trip.staleMin))}m
                    </span>
                  )}
                </div>
              </div>
            </div>

            {/* Interactive Demo Controls */}
            <div className="demo-bar">
              <strong style={{ fontSize: "0.82rem", color: "#0B1F3A" }}>Demo Controls:</strong>
              <button
                className="btn btn-primary btn-sm"
                onClick={handleTick}
                disabled={ticking || trip.status === "ENDED"}
              >
                <FastForward size={14} /> {ticking ? "Ticking..." : "Step +10 min"}
              </button>
              <button
                className={`btn btn-sm ${autoPlay ? "btn-danger" : "btn-orange"}`}
                onClick={() => setAutoPlay((v) => !v)}
                disabled={trip.status === "ENDED"}
              >
                {autoPlay ? <Pause size={14} /> : <Play size={14} />}{" "}
                {autoPlay ? "Pause Auto-Play" : "Auto-Play Scenario"}
              </button>
              <button
                className={`btn btn-sm ${trip.dropFeed ? "btn-danger" : "btn-outline"}`}
                onClick={() => handlePatch({ dropFeed: !trip.dropFeed })}
              >
                <Radio size={14} /> {trip.dropFeed ? "Feed Dropped (Click to Restore)" : "Simulate Feed Silence"}
              </button>
              <select
                value={trip.fog || "dense"}
                onChange={(e) => handlePatch({ fog: e.target.value })}
                style={{ padding: "5px 8px", fontSize: "0.8rem" }}
              >
                <option value="clear">Fog: Clear</option>
                <option value="light">Fog: Light</option>
                <option value="moderate">Fog: Moderate</option>
                <option value="dense">Fog: Dense</option>
              </select>
              <button className="btn btn-outline btn-sm" onClick={() => refreshTrip(tripId)}>
                <RefreshCw size={13} /> Refresh
              </button>
            </div>

            {/* Key Metrics */}
            <div className="metrics-row">
              <div className="metric">
                <div className="k">Feeder Expected Delay</div>
                <div className="v">
                  {trip.mu != null ? (
                    <>
                      {Number(trip.mu) >= 0 ? "+" : ""}{Math.round(Number(trip.mu))}m{" "}
                      <span className="muted">
                        ({trip.sigma != null ? `±${Math.round(Number(trip.sigma))}m` : "±N/A"})
                      </span>
                    </>
                  ) : (
                    <span className="muted">Unavailable</span>
                  )}
                </div>
              </div>
              <div className="metric">
                <div className="k">Planned Buffer</div>
                <div className="v">
                  {Math.round(Number(trip.gapMin || 0) - Number(trip.mctMin || 0))} min
                </div>
              </div>
              <div className="metric">
                <div className="k">Connecting Train Delay</div>
                <div className="v">
                  {trip.muConn == null ? (
                    <span className="muted">
                      {trip.leg2DataStatus === "UNKNOWN_STATUS" ? "Status unknown" : "Unavailable"}
                    </span>
                  ) : trip.leg2DataStatus === "STALE" ? (
                    <span className="muted">
                      Stale ({Math.round(Number(trip.muConn)) >= 0 ? "+" : ""}
                      {Math.round(Number(trip.muConn))}m last report)
                    </span>
                  ) : trip.leg2DataStatus === "CONFIRMED_ON_TIME" && Math.round(Number(trip.muConn)) === 0 ? (
                    "Confirmed on schedule (0m)"
                  ) : Number(trip.muConn) < 0 ? (
                    `Early (${Math.round(Number(trip.muConn))}m)`
                  ) : Number(trip.muConn) > 0 ? (
                    `+${Math.round(Number(trip.muConn))} min`
                  ) : (
                    <span className="muted">On schedule (unverified)</span>
                  )}
                </div>
              </div>
              <div className="metric">
                <div className="k">Data Freshness</div>
                <div
                  className="v"
                  style={{
                    color: trip.staleMin != null && Number(trip.staleMin) >= 45 ? "#c92a2a" : "#0B1F3A"
                  }}
                >
                  {trip.staleMin != null ? `${Math.round(Number(trip.staleMin))} min old` : (
                    <span className="muted">Unavailable</span>
                  )}
                </div>
              </div>
              <div className="metric">
                <div className="k">Alerts Sent (SNS)</div>
                <div className="v">{alerts.length}</div>
              </div>
            </div>

            <div className="grid-2">
              <div>
                {/* Risk Score Chart */}
                <section className="card">
                  <h2>Uncalibrated Connection-Risk Score Over Time</h2>
                  <div style={{ width: "100%", height: 250 }}>
                    <ResponsiveContainer>
                      <AreaChart data={chartData} margin={{ top: 10, right: 16, left: -12, bottom: 0 }}>
                        <CartesianGrid strokeDasharray="3 3" stroke="#e2e9f4" />
                        <XAxis dataKey="time" fontSize={12} />
                        <YAxis domain={[0, 100]} unit="%" fontSize={12} />
                        <Tooltip
                          formatter={(v) => [v != null ? `${v}%` : "Unavailable", "Risk score (uncalibrated)"]}
                        />
                        <ReferenceLine y={20} stroke="#d9820b" strokeDasharray="4 4" />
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
                  </div>
                  <div className="disclaimer">
                    Dashed lines mark WATCH (20%), AT RISK (50%), and CRITICAL (80%) hysteresis thresholds.
                  </div>
                </section>

                {/* Grounded AI Explainer */}
                <section className="card">
                  <h2>
                    <MessageSquare size={18} color="#0B57D0" /> Focused Journey Explainer
                  </h2>
                  <div className="chips">
                    {[
                      "Why is my connection risky?",
                      "How fresh is the data?",
                      "How much buffer time do I have?",
                      "What are my next trains?"
                    ].map((q) => (
                      <button key={q} className="chip" onClick={() => handleExplain(q)} disabled={explaining}>
                        {q}
                      </button>
                    ))}
                  </div>
                  <div style={{ display: "flex", gap: 8 }}>
                    <input
                      style={{ flex: 1 }}
                      placeholder="Ask about your connection risk, freshness, or options..."
                      value={question}
                      onChange={(e) => setQuestion(e.target.value)}
                      onKeyDown={(e) => e.key === "Enter" && handleExplain()}
                    />
                    <button className="btn btn-primary btn-sm" onClick={() => handleExplain()} disabled={explaining}>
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
                {/* Next 3 Connecting Services */}
                <section className="card">
                  <h2>
                    <Train size={18} color="#0B57D0" /> Next Candidate Services from {trip.transferStn}
                    {trip.destStn ? ` → ${trip.destStn}` : ""}
                  </h2>
                  {(tripState === "DISRUPTED" || tripState === "UNKNOWN" || rawScore == null || Number(rawScore) >= 0.5) && (
                    <div
                      className={`badge ${tripState === "DISRUPTED" || (rawScore != null && Number(rawScore) >= 0.5) ? "danger" : "warn"}`}
                      style={{ marginBottom: 10 }}
                    >
                      {tripState === "DISRUPTED"
                        ? "Journey disrupted — review backup options and verify live status"
                        : rawScore == null || tripState === "UNKNOWN"
                          ? "Risk score or train status is unavailable — check backup options and verify officially"
                          : `Original train ${trip.leg2?.train} has elevated risk score — backup options below`}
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
                    options.map((opt) => (
                      <div key={`${opt.train}-${opt.depMin}-${opt.dayOffset ?? 0}`} className="option-item">
                        <div>
                          <div style={{ fontWeight: 700, color: "#0B1F3A" }}>
                            {opt.depLabel} · {opt.train} {opt.name}
                          </div>
                          <div className="muted">
                            Towards {opt.destination} · {opt.isDemoData ? "demo timetable" : opt.kind}
                            {opt.estimatedDelayMin != null && opt.estimatedDelayMin > 0
                              ? ` · est. +${Math.round(opt.estimatedDelayMin)}m delay`
                              : ""}
                          </div>
                          <div style={{ display: "flex", gap: 4, flexWrap: "wrap", marginTop: 4 }}>
                            <span className={`badge ${opt.statusVerified ? "" : "warn"}`}>
                              {opt.statusVerified ? "Status verified" : opt.statusStale ? "Status stale" : "Unverified status"}
                            </span>
                            {opt.marginStatus && (
                              <span className={`badge ${opt.marginStatus === "TIGHT" ? "warn" : "neutral"}`}>
                                {opt.marginStatus === "TIGHT" ? "Tight margin" : "Comfortable margin"}
                              </span>
                            )}
                            {opt.dataConfidence && (
                              <span className="badge neutral">{opt.dataConfidence} confidence</span>
                            )}
                          </div>
                        </div>
                        <span className="badge">Wait ~{opt.waitMin}m</span>
                      </div>
                    ))
                  ) : (
                    <p className="muted">
                      {recommendations?.explanation || `No curated later departures found for ${trip.transferStn}.`}
                    </p>
                  )}
                  <div className="disclaimer">
                    Ranked by destination match, transfer margin (MCT {trip.mctMin}m + safety margin), confidence,
                    and departure time. Demo timetable coverage is partial — confirm live status and seats officially.
                  </div>
                </section>

                {/* Alert History */}
                <section className="card">
                  <h2>
                    <Bell size={18} color="#FF9900" /> Proactive Alert History
                  </h2>
                  {alerts.length > 0 ? (
                    alerts.map((a, idx) => (
                      <div key={idx} className="alert-item">
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                          <strong>
                            {fmtClock(a.nowMin)} · {String(a.state).replace("_", " ")} (
                            {a.p != null ? `${Math.round(Number(a.p) * 100)}%` : "N/A"})
                          </strong>
                          <span className="badge warn">Alert Logged</span>
                        </div>
                        <div className="muted" style={{ marginTop: 2 }}>
                          Reason: {a.why} · Feed age: {a.staleMin != null ? `${Math.round(Number(a.staleMin))}m` : "N/A"}
                        </div>
                      </div>
                    ))
                  ) : (
                    <p className="muted">
                      No alerts fired yet. Step forward or Auto-Play the scenario to trigger proactive SNS alerts.
                    </p>
                  )}
                </section>

                {/* Live Weather Strip */}
                {(weather?.segments?.length > 0 || (trip.useLiveWeather && trip.weatherIsPartial)) && (
                  <section className="card">
                    <h2>
                      <CloudFog size={18} color="#FF9900" /> Live Corridor Weather (Open-Meteo)
                    </h2>
                    {((weather?.isPartial && weather?.coverageWarning) || (trip.useLiveWeather && trip.weatherCoverageWarning)) && (
                      <div className="badge warn" style={{ marginBottom: 8 }}>
                        <AlertTriangle size={12} />{" "}
                        {(trip.useLiveWeather && trip.weatherCoverageWarning) || weather?.coverageWarning}
                      </div>
                    )}
                    {weather?.segments?.length > 0 ? (
                      <div className="weather-grid">
                        {weather.segments.map((seg) => (
                          <div key={seg.station} className="weather-seg">
                            <div style={{ fontWeight: 700 }}>
                              {seg.station}
                              {seg.isPartial ? " (partial)" : ""}
                            </div>
                            <div className="muted">Vis: {Math.round(seg.minVisibilityM)} m</div>
                            <div className="muted">
                              {seg.tempC != null ? `${seg.tempC}°C` : "Temp N/A"} ·{" "}
                              {seg.humidityPct != null ? `${seg.humidityPct}% RH` : "RH N/A"}
                            </div>
                          </div>
                        ))}
                      </div>
                    ) : (
                      <p className="muted">No live weather observations available — do not assume clear conditions.</p>
                    )}
                  </section>
                )}
              </div>
            </div>
          </>
        )}
      </main>
    </div>
  );
}
