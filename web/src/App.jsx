import React, { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  Bell,
  CloudFog,
  FastForward,
  MapPin,
  MessageSquare,
  Pause,
  Play,
  PlusCircle,
  Radio,
  RefreshCw,
  Search,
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
import {
  computeJourneyGap,
  dedupeUncertaintyReasons,
  fmtCachedTime,
  fmtClock,
  fmtMinutes,
  formatUncertaintyReason,
  STATE_META,
  formatConnectingDelay,
  isSimulatedTrip
} from "./helpers";

const CACHE_KEY = "fogmode_last_trip_v2";

function hhmm(val) {
  return val ? String(val).slice(0, 5) : "--:--";
}

function fmtLiveDelay(d) {
  if (d === null || d === undefined || Number.isNaN(Number(d))) return "Live status unavailable";
  const n = Math.round(Number(d));
  if (n <= 0) return "On time";
  return `+${n} min late`;
}

export default function App() {
  const [apiOk, setApiOk] = useState(null);
  const [mode, setMode] = useState("live"); // "live" | "demo"
  const [scenarios, setScenarios] = useState([]);
  const [stations, setStations] = useState({});

  // Live Passenger Guided Flow state
  const [train1No, setTrain1No] = useState("12424");
  const [train1Data, setTrain1Data] = useState(null);
  const [loadingT1, setLoadingT1] = useState(false);
  const [boardingStn, setBoardingStn] = useState("");
  const [interchangeStn, setInterchangeStn] = useState("");

  const [train2No, setTrain2No] = useState("12310");
  const [train2Data, setTrain2Data] = useState(null);
  const [loadingT2, setLoadingT2] = useState(false);
  const [destStn, setDestStn] = useState("");

  const [pace, setPace] = useState("normal");
  const [email, setEmail] = useState("");

  // Demo Simulator Flow state (kept clean & separate)
  const [demoForm, setDemoForm] = useState({
    leg1Train: "12424",
    schedArr: "14:00",
    transferStn: "CNB",
    leg2Train: "12418",
    schedDep: "14:45",
    destStn: "PRYJ",
    profile: "normal",
    fog: "dense",
    scenario: "fog_patch",
    email: ""
  });

  // Active Trip Dashboard state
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

  useEffect(() => {
    api.health().then(() => setApiOk(true)).catch(() => setApiOk(false));
    api
      .scenarios()
      .then((res) => {
        setScenarios(res.scenarios || []);
        setStations(res.stations || {});
      })
      .catch(() => {});

    try {
      const cached = JSON.parse(localStorage.getItem(CACHE_KEY) || "null");
      if (cached?.trip?.tripId && cached.trip.status === "ACTIVE") {
        setTripId(cached.trip.tripId);
        setData(cached);
      }
    } catch {}
  }, []);

  // Derived halts for Step 1 & Step 2
  const halts1 = train1Data?.halts || [];
  const idxBoard = halts1.findIndex((h) => h.code === boardingStn);
  const interchangeChoices = idxBoard >= 0 ? halts1.slice(idxBoard + 1) : halts1.slice(1);
  const boardHalt = halts1.find((h) => h.code === boardingStn);
  const interHalt1 = halts1.find((h) => h.code === interchangeStn);

  const halts2 = train2Data?.halts || [];
  const idxInter2 = halts2.findIndex((h) => h.code === interchangeStn);
  const destChoices = idxInter2 >= 0 ? halts2.slice(idxInter2 + 1) : [];
  const interHalt2 = idxInter2 >= 0 ? halts2[idxInter2] : null;
  const destHalt2 = halts2.find((h) => h.code === destStn);

  const liveSchedArr = hhmm(interHalt1?.arrival || interHalt1?.departure);
  const liveSchedDep = hhmm(interHalt2?.departure || interHalt2?.arrival);
  const liveGap =
    interHalt1 && interHalt2 ? computeJourneyGap(liveSchedArr, liveSchedDep) : null;

  const loadTrain1 = async (tnoOverride) => {
    const tno = (tnoOverride ?? train1No).trim();
    if (!tno) return;
    setLoadingT1(true);
    setError("");
    try {
      const res = await api.railradarTrain(tno, true);
      setTrain1Data(res);
      const list = res.halts || [];
      if (list.length >= 2) {
        const defaultBoard = list[0].code;
        // Prefer PRYJ or CNB if present on the route, otherwise middle halt
        const preferred = list.find((h, i) => i > 0 && (h.code === "PRYJ" || h.code === "CNB"));
        const defaultInter = preferred ? preferred.code : list[Math.min(list.length - 1, Math.max(1, Math.floor(list.length / 2)))].code;
        setBoardingStn(defaultBoard);
        setInterchangeStn(defaultInter);
      }
    } catch (err) {
      setTrain1Data(null);
      setError(`Train ${tno}: ${err.message}`);
    } finally {
      setLoadingT1(false);
    }
  };

  const loadTrain2 = async (tnoOverride) => {
    const tno = (tnoOverride ?? train2No).trim();
    if (!tno) return;
    setLoadingT2(true);
    setError("");
    try {
      const res = await api.railradarTrain(tno, true);
      setTrain2Data(res);
      const list = res.halts || [];
      const idx = list.findIndex((h) => h.code === interchangeStn);
      if (idx >= 0 && idx < list.length - 1) {
        setDestStn(list[list.length - 1].code);
      } else {
        setDestStn("");
      }
    } catch (err) {
      setTrain2Data(null);
      setError(`Train ${tno}: ${err.message}`);
    } finally {
      setLoadingT2(false);
    }
  };

  // Re-sync Train 2 destination if user changes interchange station after loading Train 2
  useEffect(() => {
    if (!train2Data || !interchangeStn) return;
    const list = train2Data.halts || [];
    const idx = list.findIndex((h) => h.code === interchangeStn);
    if (idx >= 0 && idx < list.length - 1) {
      const stillValid = list.slice(idx + 1).some((h) => h.code === destStn);
      if (!stillValid) setDestStn(list[list.length - 1].code);
    } else {
      setDestStn("");
    }
  }, [interchangeStn, train2Data]);

  // Poll active trip
  const refreshTrip = async (id = tripId) => {
    if (!id) return;
    try {
      const res = await api.getTrip(id);
      setData(res);
      setOfflineMode(false);
      localStorage.setItem(CACHE_KEY, JSON.stringify({ ...res, cachedAt: new Date().toISOString() }));
      if (res.trip?.status === "ENDED") setAutoPlay(false);
    } catch {
      setOfflineMode(true);
    }
  };

  useEffect(() => {
    if (!tripId) return;
    refreshTrip(tripId);
    const h = setInterval(() => refreshTrip(tripId), 20000);
    return () => clearInterval(h);
  }, [tripId]);

  useEffect(() => {
    if (!autoPlay || !tripId) {
      clearInterval(autoRef.current);
      return;
    }
    autoRef.current = setInterval(async () => {
      try {
        const res = await api.tickTrip(tripId);
        await refreshTrip(tripId);
        if (res.stopped || (res.nowMin && res.nowMin >= 240)) setAutoPlay(false);
      } catch {
        setAutoPlay(false);
      }
    }, 1400);
    return () => clearInterval(autoRef.current);
  }, [autoPlay, tripId]);

  const handleStartLiveTrip = async (e) => {
    e.preventDefault();
    setError("");
    if (!train1Data || !boardingStn || !interchangeStn) {
      setError("Load Train 1 and pick your boarding and interchange stations first.");
      return;
    }
    if (!train2Data || !interHalt2 || !destStn) {
      setError(`Load Train 2 and make sure it stops at ${interchangeStn} before ${destStn || "your destination"}.`);
      return;
    }
    if (!liveGap?.valid) {
      setError(liveGap?.error || "Train 2 must depart within 12 hours after Train 1 arrives at the interchange.");
      return;
    }

    setLoading(true);
    setExplanation(null);
    setAutoPlay(false);
    try {
      const res = await api.createTrip({
        email: email.trim(),
        leg1: {
          train: train1Data.number || train1No.trim(),
          boardingStn,
          date: new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" }),
          schedArr: liveSchedArr
        },
        leg2: {
          train: train2Data.number || train2No.trim(),
          schedDep: liveSchedDep
        },
        transferStn: interchangeStn,
        destStn,
        profile: pace,
        fog: "light", // fallback only; live Open-Meteo auto-classifies fog along both routes
        provider: "railradar",
        useLiveWeather: true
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

  const handleStartDemoTrip = async (e) => {
    e.preventDefault();
    setError("");
    setLoading(true);
    setExplanation(null);
    setAutoPlay(false);
    try {
      const res = await api.createTrip({
        email: demoForm.email.trim(),
        leg1: {
          train: demoForm.leg1Train.trim(),
          date: new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" }),
          schedArr: demoForm.schedArr
        },
        leg2: {
          train: demoForm.leg2Train.trim(),
          schedDep: demoForm.schedDep
        },
        transferStn: demoForm.transferStn,
        destStn: demoForm.destStn,
        profile: demoForm.profile,
        fog: demoForm.fog,
        provider: "sim",
        scenario: demoForm.scenario,
        useLiveWeather: false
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
  const options = data?.recommendations?.options || data?.options || [];
  const isSim = trip ? isSimulatedTrip(trip) : false;
  const stateMeta = trip ? STATE_META[trip.state] || STATE_META.UNKNOWN : null;

  const chartData = snapshots.map((s, idx) => ({
    time: isSim ? fmtClock(s.nowMin) : `Check ${idx + 1}`,
    pct: s.p !== null && s.p !== undefined ? Math.round(Number(s.p) * 100) : null
  }));

  const mctBase = stations[interchangeStn]?.mctMin || 20;
  const paceMult = pace === "easy" ? 0.75 : pace === "slow" ? 1.5 : 1.0;
  const estMct = Math.round(mctBase * paceMult);

  return (
    <div>
      <header className="topbar">
        <div className="brand">
          <CloudFog size={28} color="#FF9900" aria-hidden="true" />
          <div>
            <h1>Fog Mode</h1>
            <span>Automatic Two-Train Connection Protection</span>
          </div>
        </div>
        <div className="topbar-right">
          {!trip && (
            <div className="mode-switch" role="tablist" aria-label="Tracking Mode">
              <button
                type="button"
                className={`mode-btn ${mode === "live" ? "active" : ""}`}
                onClick={() => {
                  setMode("live");
                  setError("");
                }}
              >
                Live Trains
              </button>
              <button
                type="button"
                className={`mode-btn ${mode === "demo" ? "active" : ""}`}
                onClick={() => {
                  setMode("demo");
                  setError("");
                }}
              >
                Demo Simulator
              </button>
            </div>
          )}
          {apiOk === true && <span className="pill ok">Live Connected</span>}
          {apiOk === false && <span className="pill offline">Server Offline</span>}
          {offlineMode && (
            <span className="pill offline">
              <WifiOff size={13} /> Cached {fmtCachedTime(data?.cachedAt)}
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
        {error && (
          <div className="error-box" role="alert">
            {error}
          </div>
        )}

        {!trip ? (
          mode === "live" ? (
            <form onSubmit={handleStartLiveTrip}>
              {/* STEP 1: TRAIN 1 */}
              <section className="step-card">
                <div className="step-header">
                  <div className="step-title">
                    <span className="step-num">1</span> Your First Train
                  </div>
                  <span className="badge live">Auto-Fetches Live Delay & Route Fog</span>
                </div>

                <div className="inline-input">
                  <label style={{ flex: "1 1 200px" }}>
                    Train 1 Number
                    <input
                      value={train1No}
                      onChange={(e) => setTrain1No(e.target.value)}
                      placeholder="e.g. 12424"
                      required
                    />
                  </label>
                  <button
                    type="button"
                    className="btn btn-primary"
                    onClick={() => loadTrain1()}
                    disabled={loadingT1}
                  >
                    <Search size={15} /> {loadingT1 ? "Loading Route..." : "Load Route"}
                  </button>
                </div>

                {train1Data && (
                  <>
                    <div className="train-pill-bar">
                      <div>
                        <strong>
                          {train1Data.number} · {train1Data.name}
                        </strong>{" "}
                        <span className="muted">
                          ({train1Data.source} → {train1Data.destination})
                        </span>
                      </div>
                      {train1Data.liveSummary ? (
                        <span
                          className={`badge ${
                            (train1Data.liveSummary.delayMin || 0) > 15 ? "warn" : "live"
                          }`}
                        >
                          {fmtLiveDelay(train1Data.liveSummary.delayMin)}
                          {train1Data.liveSummary.currentStationName
                            ? ` · Near ${train1Data.liveSummary.currentStationName}`
                            : ""}
                        </span>
                      ) : (
                        <span className="badge">Schedule Loaded</span>
                      )}
                    </div>

                    <div className="form-grid">
                      <label>
                        Boarding Station (Where you get on)
                        <select
                          value={boardingStn}
                          onChange={(e) => {
                            const nextB = e.target.value;
                            setBoardingStn(nextB);
                            const bi = halts1.findIndex((h) => h.code === nextB);
                            const ii = halts1.findIndex((h) => h.code === interchangeStn);
                            if (bi >= ii && bi < halts1.length - 1) {
                              setInterchangeStn(halts1[bi + 1].code);
                            }
                          }}
                        >
                          {halts1.slice(0, -1).map((h) => (
                            <option key={h.code} value={h.code}>
                              {h.code} — {h.name} (Dep {hhmm(h.departure || h.arrival)})
                            </option>
                          ))}
                        </select>
                      </label>

                      <label>
                        Interchange Station (Where you change trains)
                        <select
                          value={interchangeStn}
                          onChange={(e) => setInterchangeStn(e.target.value)}
                        >
                          {interchangeChoices.map((h) => (
                            <option key={h.code} value={h.code}>
                              {h.code} — {h.name} (Arr {hhmm(h.arrival || h.departure)})
                            </option>
                          ))}
                        </select>
                      </label>
                    </div>

                    {boardHalt && interHalt1 && (
                      <div className="auto-info-strip">
                        <span>
                          Board <strong>{boardHalt.code}</strong> at{" "}
                          <strong>{hhmm(boardHalt.departure || boardHalt.arrival)}</strong>
                          {boardHalt.platform ? ` (PF ${boardHalt.platform})` : ""}
                        </span>
                        <ArrowRight size={14} />
                        <span>
                          Reach <strong>{interHalt1.code}</strong> at{" "}
                          <strong>{liveSchedArr}</strong>
                          {interHalt1.platform ? ` (PF ${interHalt1.platform})` : ""}
                        </span>
                      </div>
                    )}
                  </>
                )}
              </section>

              {/* STEP 2: TRAIN 2 */}
              <section className="step-card">
                <div className="step-header">
                  <div className="step-title">
                    <span className="step-num">2</span> Your Connecting Train
                  </div>
                  {interchangeStn && <span className="badge">Changing at {interchangeStn}</span>}
                </div>

                <div className="inline-input">
                  <label style={{ flex: "1 1 200px" }}>
                    Train 2 Number
                    <input
                      value={train2No}
                      onChange={(e) => setTrain2No(e.target.value)}
                      placeholder="e.g. 12394"
                      required
                    />
                  </label>
                  <button
                    type="button"
                    className="btn btn-primary"
                    onClick={() => loadTrain2()}
                    disabled={loadingT2 || !interchangeStn}
                  >
                    <Search size={15} /> {loadingT2 ? "Loading Route..." : "Load Route"}
                  </button>
                </div>

                {!interchangeStn && (
                  <p className="muted" style={{ marginTop: 8, marginBottom: 0 }}>
                    Load Train 1 first so we know your interchange station.
                  </p>
                )}

                {train2Data && (
                  <>
                    <div className="train-pill-bar">
                      <div>
                        <strong>
                          {train2Data.number} · {train2Data.name}
                        </strong>{" "}
                        <span className="muted">
                          ({train2Data.source} → {train2Data.destination})
                        </span>
                      </div>
                      {train2Data.liveSummary ? (
                        <span
                          className={`badge ${
                            (train2Data.liveSummary.delayMin || 0) > 15 ? "warn" : "live"
                          }`}
                        >
                          {fmtLiveDelay(train2Data.liveSummary.delayMin)}
                        </span>
                      ) : (
                        <span className="badge">Schedule Loaded</span>
                      )}
                    </div>

                    {!interHalt2 ? (
                      <div className="error-box" style={{ marginTop: 10, marginBottom: 0 }}>
                        Train {train2Data.number} does not stop at <strong>{interchangeStn}</strong>. Enter a
                        connecting train that departs from {interchangeStn}.
                      </div>
                    ) : (
                      <>
                        <div className="form-grid">
                          <label>
                            Final Destination Station
                            <select value={destStn} onChange={(e) => setDestStn(e.target.value)}>
                              {destChoices.map((h) => (
                                <option key={h.code} value={h.code}>
                                  {h.code} — {h.name} (Arr {hhmm(h.arrival || h.departure)})
                                </option>
                              ))}
                            </select>
                          </label>
                        </div>

                        <div className="auto-info-strip">
                          <span>
                            Departs <strong>{interchangeStn}</strong> at <strong>{liveSchedDep}</strong>
                            {interHalt2.platform ? ` (PF ${interHalt2.platform})` : ""}
                          </span>
                          {destHalt2 && (
                            <>
                              <ArrowRight size={14} />
                              <span>
                                Reaches <strong>{destHalt2.code}</strong> at{" "}
                                <strong>{hhmm(destHalt2.arrival || destHalt2.departure)}</strong>
                              </span>
                            </>
                          )}
                          {liveGap?.valid && (
                            <span>
                              · Transfer gap: <strong>{liveGap.gapMin} min</strong>
                              {liveGap.crossesMidnight ? " (next day)" : ""}
                            </span>
                          )}
                        </div>
                      </>
                    )}
                  </>
                )}
              </section>

              {/* STEP 3: PACE & EMAIL */}
              <section className="step-card">
                <div className="step-header">
                  <div className="step-title">
                    <span className="step-num">3</span> Platform Pace & Alerts
                  </div>
                  <span className="badge">Live Open-Meteo Fog: Auto</span>
                </div>

                <label>Platform-Change Pace</label>
                <div className="pace-group" role="radiogroup" aria-label="Platform-Change Pace">
                  {[
                    { id: "easy", title: "Easy", desc: "Light bag · quick walk" },
                    { id: "normal", title: "Normal", desc: "Standard luggage" },
                    { id: "slow", title: "Slow", desc: "Elders / wheelchair / heavy bags" }
                  ].map((opt) => (
                    <button
                      key={opt.id}
                      type="button"
                      className={`pace-btn ${pace === opt.id ? "selected" : ""}`}
                      onClick={() => setPace(opt.id)}
                    >
                      <strong>{opt.title}</strong>
                      <span>{opt.desc}</span>
                    </button>
                  ))}
                </div>

                <div style={{ marginTop: 14 }}>
                  <label>
                    Alert Email (AWS SNS — sends proactive alerts if connection becomes risky)
                    <input
                      type="email"
                      value={email}
                      onChange={(e) => setEmail(e.target.value)}
                      placeholder="you@example.com"
                    />
                  </label>
                </div>

                {liveGap?.valid && (
                  <p className="muted" style={{ marginTop: 10 }}>
                    Auto-calculated buffer: <strong>{liveGap.gapMin}m gap</strong> −{" "}
                    <strong>~{estMct}m platform change</strong> ={" "}
                    <strong>{liveGap.gapMin - estMct}m spare buffer</strong>. Live fog along both train routes
                    will be fetched automatically from Open-Meteo.
                  </p>
                )}

                <div style={{ marginTop: 14 }}>
                  <button
                    type="submit"
                    className="btn btn-primary btn-lg"
                    disabled={loading || !train1Data || !train2Data || !interHalt2 || !destStn}
                  >
                    <ShieldCheck size={19} />{" "}
                    {loading ? "Analyzing Live Trains & Route Fog..." : "Analyze & Protect My Connection"}
                  </button>
                </div>
              </section>
            </form>
          ) : (
            /* CLEAN DEMO SIMULATOR MODE (for 3-min hackathon video) */
            <section className="card">
              <h2>
                <FastForward size={18} color="#FF9900" /> Hackathon Demo Simulator (Fast-Forward Replay)
              </h2>
              <p className="muted" style={{ marginTop: 0 }}>
                Replay a 3.5-hour winter fog disruption in 30 seconds without waiting for real trains.
              </p>
              <form onSubmit={handleStartDemoTrip}>
                <div className="form-grid">
                  <label>
                    Demo Scenario
                    <select
                      value={demoForm.scenario}
                      onChange={(e) => setDemoForm({ ...demoForm, scenario: e.target.value })}
                    >
                      {scenarios.map((sc) => (
                        <option key={sc.name} value={sc.name}>
                          {sc.title}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    Simulated Fog Level
                    <select
                      value={demoForm.fog}
                      onChange={(e) => setDemoForm({ ...demoForm, fog: e.target.value })}
                    >
                      <option value="clear">Clear</option>
                      <option value="light">Light Fog</option>
                      <option value="moderate">Moderate Fog</option>
                      <option value="dense">Dense Fog</option>
                    </select>
                  </label>
                  <label>
                    Platform Pace
                    <select
                      value={demoForm.profile}
                      onChange={(e) => setDemoForm({ ...demoForm, profile: e.target.value })}
                    >
                      <option value="easy">Easy (0.75x)</option>
                      <option value="normal">Normal (1.0x)</option>
                      <option value="slow">Slow (1.5x)</option>
                    </select>
                  </label>
                  <label>
                    Alert Email (AWS SNS)
                    <input
                      type="email"
                      placeholder="you@example.com"
                      value={demoForm.email}
                      onChange={(e) => setDemoForm({ ...demoForm, email: e.target.value })}
                    />
                  </label>
                </div>
                <div style={{ marginTop: 16 }}>
                  <button type="submit" className="btn btn-orange btn-lg" disabled={loading}>
                    <Play size={17} /> {loading ? "Starting Simulator..." : "Launch Demo Scenario"}
                  </button>
                </div>
              </form>
            </section>
          )
        ) : (
          /* CLEAN ACTIVE PROTECTION DASHBOARD */
          <>
            {subStatus === "pending_confirmation" && (
              <div className="demo-bar" style={{ background: "#eef5ff", borderColor: "#b6d2fa" }}>
                <Bell size={16} color="#0B57D0" />
                <span>
                  <strong>Confirm your email:</strong> Click the AWS SNS confirmation link in your inbox so
                  alert emails can be delivered.
                </span>
              </div>
            )}

            {/* HERO RISK BANNER */}
            <div className={`risk-banner risk-${trip.state || "UNKNOWN"}`}>
              <div>
                <div className="risk-state">
                  {stateMeta?.label || trip.state} · {isSim ? "Demo Simulation" : "Live Real-Time Protection"}
                </div>
                <div className="risk-pct">
                  {trip.lastP !== null && trip.lastP !== undefined
                    ? `${Math.round(Number(trip.lastP) * 100)}%`
                    : "—"}
                </div>
                <div style={{ fontSize: "0.94rem", opacity: 0.96 }}>
                  {stateMeta?.summary || "Monitoring your connection automatically."}
                </div>
              </div>
              <div style={{ textAlign: "right" }}>
                <div style={{ fontWeight: 700, fontSize: "1.02rem" }}>
                  {trip.leg1?.boardingStn ? `${trip.leg1.boardingStn} → ` : ""}
                  {trip.transferStn} → {trip.destStn}
                </div>
                <div style={{ fontSize: "0.84rem", opacity: 0.92, marginTop: 2 }}>
                  Gap {Math.round(Number(trip.gapMin || 0))}m · Transfer ~{Math.round(Number(trip.mctMin || 0))}m ·
                  Buffer {Math.round(Number(trip.gapMin || 0) - Number(trip.mctMin || 0))}m
                </div>
                <div style={{ marginTop: 8, display: "flex", gap: 6, justifyContent: "flex-end", flexWrap: "wrap" }}>
                  <span className={`badge ${isSim ? "warn" : "live"}`}>
                    {isSim ? `Simulated (${trip.scenario})` : "Live · RailRadar + Open-Meteo"}
                  </span>
                  <button
                    className="btn btn-outline btn-sm"
                    onClick={isSim ? handleTick : () => handleTick()}
                    disabled={ticking || trip.status === "ENDED"}
                  >
                    <RefreshCw size={13} /> {ticking ? "Checking..." : isSim ? "Step +10m" : "Check Live Now"}
                  </button>
                </div>
              </div>
            </div>

            {/* DEMO PLAYBACK BAR (ONLY SHOWN IN SIMULATOR MODE) */}
            {isSim && (
              <div className="demo-bar">
                <strong style={{ fontSize: "0.82rem" }}>Demo Controls ({fmtClock(trip.simNowMin)}):</strong>
                <button
                  className="btn btn-primary btn-sm"
                  onClick={handleTick}
                  disabled={ticking || trip.status === "ENDED"}
                >
                  <FastForward size={14} /> Step +10m
                </button>
                <button
                  className={`btn btn-sm ${autoPlay ? "btn-danger" : "btn-orange"}`}
                  onClick={() => setAutoPlay((v) => !v)}
                  disabled={trip.status === "ENDED"}
                >
                  {autoPlay ? <Pause size={14} /> : <Play size={14} />} {autoPlay ? "Pause" : "Auto-Play"}
                </button>
                <button
                  className={`btn btn-sm ${trip.dropFeed ? "btn-danger" : "btn-outline"}`}
                  onClick={() => handlePatch({ dropFeed: !trip.dropFeed })}
                >
                  <Radio size={14} /> {trip.dropFeed ? "Restore Feed" : "Drop Feed"}
                </button>
              </div>
            )}

            {/* SIDE-BY-SIDE TRAIN 1 & TRAIN 2 LIVE CARDS */}
            <div className="grid-2" style={{ marginBottom: 16 }}>
              <div className="train-summary-card">
                <h3>
                  <span>
                    <Train size={16} color="#0B57D0" style={{ verticalAlign: "-2px", marginRight: 6 }} />
                    Train 1 · {trip.leg1?.train}
                  </span>
                  <span className="badge">{trip.effectiveFog || trip.fog} fog</span>
                </h3>
                <div className="muted">
                  {trip.leg1?.trainName || trip.leg1LiveMeta?.train_name || "Feeder Train"} ·{" "}
                  {trip.leg1?.boardingStn ? `${trip.leg1.boardingStn} → ` : ""}
                  {trip.transferStn}
                </div>
                {trip.leg1LiveMeta?.current_station_name && (
                  <div className="muted" style={{ marginTop: 4, color: "#0B57D0", fontWeight: 600 }}>
                    <MapPin size={13} style={{ verticalAlign: "-2px" }} /> Currently near{" "}
                    {trip.leg1LiveMeta.current_station_name}
                    {trip.leg1LiveMeta.platform ? ` · Expected PF ${trip.leg1LiveMeta.platform}` : ""}
                  </div>
                )}

                <div className="kv-list">
                  <div className="kv">
                    <div className="k">Sched. Arrival ({trip.transferStn})</div>
                    <div className="v">{hhmm(trip.leg1?.schedArr)}</div>
                  </div>
                  <div className="kv">
                    <div className="k">Predicted Arrival Delay</div>
                    <div className="v">
                      {trip.mu !== null && trip.mu !== undefined
                        ? `+${Math.round(Number(trip.mu))}m (±${Math.round(Number(trip.sigma || 0))}m)`
                        : "Unavailable"}
                    </div>
                  </div>
                  <div className="kv">
                    <div className="k">Route Min Visibility</div>
                    <div className="v">
                      {trip.weather?.minVisibilityM != null
                        ? `${Math.round(Number(trip.weather.minVisibilityM))} m`
                        : "Preset"}
                    </div>
                  </div>
                  <div className="kv">
                    <div className="k">Update Freshness</div>
                    <div className="v">{fmtMinutes(trip.staleMin)} ago</div>
                  </div>
                </div>

                {trip.weather?.segments?.length > 0 && (
                  <div className="weather-chip-row">
                    {trip.weather.segments.map((seg) => (
                      <span key={seg.station} className="weather-chip">
                        <strong>{seg.station}</strong> {Math.round(seg.minVisibilityM)}m · {seg.tempC}°C
                      </span>
                    ))}
                  </div>
                )}
              </div>

              <div className="train-summary-card">
                <h3>
                  <span>
                    <Train size={16} color="#FF9900" style={{ verticalAlign: "-2px", marginRight: 6 }} />
                    Train 2 · {trip.leg2?.train}
                  </span>
                  <span className="badge">{trip.effectiveFogLeg2 || trip.effectiveFog || trip.fog} fog</span>
                </h3>
                <div className="muted">
                  {trip.leg2?.trainName || trip.leg2LiveMeta?.train_name || "Connecting Train"} ·{" "}
                  {trip.transferStn} → {trip.destStn}
                </div>
                {trip.leg2LiveMeta?.current_station_name && (
                  <div className="muted" style={{ marginTop: 4, color: "#0B57D0", fontWeight: 600 }}>
                    <MapPin size={13} style={{ verticalAlign: "-2px" }} /> Currently near{" "}
                    {trip.leg2LiveMeta.current_station_name}
                    {trip.leg2LiveMeta.platform ? ` · PF ${trip.leg2LiveMeta.platform}` : ""}
                  </div>
                )}

                <div className="kv-list">
                  <div className="kv">
                    <div className="k">Sched. Departure ({trip.transferStn})</div>
                    <div className="v">{hhmm(trip.leg2?.schedDep)}</div>
                  </div>
                  <div className="kv">
                    <div className="k">Connecting Train Delay</div>
                    <div className="v" style={{ fontSize: "0.86rem" }}>
                      {formatConnectingDelay(trip).text}
                    </div>
                  </div>
                  <div className="kv">
                    <div className="k">Route Min Visibility</div>
                    <div className="v">
                      {trip.weatherLeg2?.minVisibilityM != null
                        ? `${Math.round(Number(trip.weatherLeg2.minVisibilityM))} m`
                        : "Preset"}
                    </div>
                  </div>
                  <div className="kv">
                    <div className="k">Destination Arrival</div>
                    <div className="v">{trip.leg2?.destArr || "See schedule"}</div>
                  </div>
                </div>

                {trip.weatherLeg2?.segments?.length > 0 && (
                  <div className="weather-chip-row">
                    {trip.weatherLeg2.segments.map((seg) => (
                      <span key={seg.station} className="weather-chip">
                        <strong>{seg.station}</strong> {Math.round(seg.minVisibilityM)}m · {seg.tempC}°C
                      </span>
                    ))}
                  </div>
                )}
              </div>
            </div>

            {/* NEXT 3 BACKUP TRAINS & ALERTS */}
            <div className="grid-2">
              <section className="card">
                <h2>
                  <Train size={18} color="#0B57D0" /> Backup Connecting Trains ({trip.transferStn} → {trip.destStn})
                </h2>
                {options.length > 0 ? (
                  options.map((opt) => (
                    <div key={opt.train} className="option-item">
                      <div>
                        <div style={{ fontWeight: 700, color: "#0B1F3A" }}>
                          {opt.depLabel} · {opt.train} {opt.name}
                        </div>
                        <div className="muted">
                          {opt.arrLabel ? `Arrives ${trip.destStn} ${opt.arrLabel} · ` : ""}
                          {opt.isDemo ? "Illustrative demo schedule" : "Live RailRadar schedule"}
                        </div>
                      </div>
                      <span className="badge">Wait ~{opt.waitMin}m</span>
                    </div>
                  ))
                ) : (
                  <p className="muted">
                    {data?.recommendations?.explanation || "No backup trains found for this route."}
                  </p>
                )}
                <p className="muted" style={{ fontSize: "0.76rem", marginBottom: 0 }}>
                  Advisory only — confirm live seat availability & platforms on IRCTC/NTES.
                </p>
              </section>

              <section className="card">
                <h2>
                  <Bell size={18} color="#FF9900" /> Automatic Alerts Sent ({alerts.length})
                </h2>
                {alerts.length > 0 ? (
                  alerts.map((a, idx) => (
                    <div key={idx} className="alert-item">
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                        <strong>
                          {String(a.state).replace("_", " ")} (
                          {a.p != null ? `${Math.round(a.p * 100)}%` : "—"})
                        </strong>
                        <span className="badge live">AWS SNS Sent</span>
                      </div>
                      <div className="muted" style={{ marginTop: 2 }}>
                        Reason: {a.why}
                      </div>
                    </div>
                  ))
                ) : (
                  <p className="muted">
                    No alerts triggered yet. AWS EventBridge automatically checks your journey in the background
                    and emails you only when action is needed.
                  </p>
                )}
              </section>
            </div>

            {/* FOCUSED EXPLAINER */}
            <section className="card">
              <h2>
                <MessageSquare size={18} color="#0B57D0" /> Ask Fog Mode
              </h2>
              <div className="chips">
                {[
                  "Why is my connection at this risk level?",
                  "How fresh is the train data?",
                  "What are my next backup trains?"
                ].map((q) => (
                  <button key={q} className="chip" onClick={() => handleExplain(q)} disabled={explaining}>
                    {q}
                  </button>
                ))}
              </div>
              <div style={{ display: "flex", gap: 8 }}>
                <input
                  style={{ flex: 1 }}
                  placeholder="Ask about your connection, fog visibility, or backup trains..."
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
                  <div className="muted" style={{ fontSize: "0.78rem" }}>
                    {explanation.disclaimer}
                  </div>
                </div>
              )}
            </section>

            {/* COLLAPSIBLE TECHNICAL DIAGNOSTICS & CHART (Keeps main screen clean!) */}
            <details className="diag-box">
              <summary>Technical Diagnostics & Missed-Connection Trend Chart</summary>
              <div style={{ marginTop: 14 }}>
                <div style={{ width: "100%", height: 220 }}>
                  <ResponsiveContainer>
                    <AreaChart data={chartData} margin={{ top: 10, right: 16, left: -12, bottom: 0 }}>
                      <CartesianGrid strokeDasharray="3 3" stroke="#e2e9f4" />
                      <XAxis dataKey="time" fontSize={12} />
                      <YAxis domain={[0, 100]} unit="%" fontSize={12} />
                      <Tooltip formatter={(v) => [`${v}%`, "Risk Score"]} />
                      <ReferenceLine y={20} stroke="#b45309" strokeDasharray="4 4" />
                      <ReferenceLine y={50} stroke="#c2410c" strokeDasharray="4 4" />
                      <ReferenceLine y={80} stroke="#b91c1c" strokeDasharray="4 4" />
                      <Area
                        type="monotone"
                        dataKey="pct"
                        stroke="#0B57D0"
                        strokeWidth={2.5}
                        fill="#dbeafe"
                        fillOpacity={0.7}
                      />
                    </AreaChart>
                  </ResponsiveContainer>
                </div>
                <p className="muted" style={{ marginTop: 10, fontSize: "0.8rem" }}>
                  <strong>Confidence:</strong> {trip.confidence || "—"} ·{" "}
                  <strong>Uncertainty:</strong> {trip.uncertaintyLevel || "—"} ·{" "}
                  <strong>Source:</strong> {trip.dataSource || "—"} ({trip.dataKind || "—"})
                </p>
                {dedupeUncertaintyReasons(trip.uncertaintyReasons).length > 0 && (
                  <ul className="muted" style={{ fontSize: "0.8rem", marginTop: 4 }}>
                    {dedupeUncertaintyReasons(trip.uncertaintyReasons).map((r, i) => (
                      <li key={i}>{formatUncertaintyReason(r)}</li>
                    ))}
                  </ul>
                )}
              </div>
            </details>
          </>
        )}
      </main>
    </div>
  );
}
