import React, { useEffect, useRef, useState } from "react";
import gsap from "gsap";
import { ScrollTrigger } from "gsap/ScrollTrigger";
import {
  AlertTriangle,
  ArrowRight,
  Bell,
  Clock,
  CloudFog,
  Compass,
  Eye,
  EyeOff,
  FastForward,
  History,
  Layers,
  LocateFixed,
  LogOut,
  MapPin,
  MessageSquare,
  Moon,
  Pause,
  Play,
  PlusCircle,
  Radio,
  RefreshCw,
  Search,
  ShieldCheck,
  Sun,
  Train,
  Trash2,
  User,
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
import { api, setAuthHandlers } from "./api";
import {
  clearSession,
  confirmSignUp,
  getValidAccessToken,
  isAuthConfigured,
  loadSession,
  signIn,
  signOut,
  signUp
} from "./auth";
import JourneyMap from "./JourneyMap";
import HeroViaduct from "./HeroViaduct";
import ThemeLoader from "./ThemeLoader";
import { MiniViaductBackdrop, RiskRingGauge } from "./RiskGaugeArt";
import { BackupPlatformArt, ConciergeArt, StationPromenadeArt } from "./DashboardArt";

if (typeof window !== "undefined" && typeof window.matchMedia === "function") {
  gsap.registerPlugin(ScrollTrigger);
}
import {
  classifyDataFreshness,
  computeJourneyGap,
  dedupeUncertaintyReasons,
  evaluateStayNeed,
  fmtCachedTime,
  fmtClock,
  fmtMinutes,
  formatConnectingDelay,
  formatDisruptionReason,
  formatMarginBadge,
  formatOptionVerification,
  formatPlatformChangeKind,
  formatTrainDataStatus,
  formatUncertaintyReason,
  getSafeHttpUrl,
  getSafeTelHref,
  getTransferPlatformChanges,
  isDemoOption,
  isSimulatedTrip,
  STATE_META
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
  // Authentication disabled — open direct access to Journey Planner
  const authConfigured = false;
  const [session, setSession] = useState(null);
  const [authView, setAuthView] = useState("signin"); // "signin" | "signup" | "confirm"
  const [authName, setAuthName] = useState("");
  const [authEmail, setAuthEmail] = useState("");
  const [authPassword, setAuthPassword] = useState("");
  const [authConfirmPassword, setAuthConfirmPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [showConfirmPassword, setShowConfirmPassword] = useState(false);
  const [authCode, setAuthCode] = useState("");
  const [authBusy, setAuthBusy] = useState(false);
  const [authNotice, setAuthNotice] = useState("");
  const [savedTrips, setSavedTrips] = useState([]);
  const [userProfile, setUserProfile] = useState(null);
  const [searchHistory, setSearchHistory] = useState([]);
  const [profileNameInput, setProfileNameInput] = useState("");
  const [profilePaceInput, setProfilePaceInput] = useState("normal");
  const [savingProfile, setSavingProfile] = useState(false);
  const [profileSavedMsg, setProfileSavedMsg] = useState("");
  const pendingDisplayNameRef = useRef("");
  const plannerSectionRef = useRef(null);
  const appRootRef = useRef(null);
  const isTestEnv = typeof import.meta !== "undefined" && import.meta.env?.MODE === "test";
  const [bootLoading, setBootLoading] = useState(!isTestEnv);
  // User-controlled Light / Dark theme (triggers sunset/sunrise animation in HeroViaduct)
  const [isDark, setIsDark] = useState(false);

  const toggleTheme = () => setIsDark((prev) => !prev);

  useEffect(() => {
    if (typeof document === "undefined") return;
    document.body.classList.toggle("dark-theme", isDark);
    document.documentElement.setAttribute("data-theme", isDark ? "dark" : "light");
    return () => {
      document.body.classList.remove("dark-theme");
      document.documentElement.removeAttribute("data-theme");
    };
  }, [isDark]);

  const [apiOk, setApiOk] = useState(null);
  const [mode, setMode] = useState("live"); // "live" | "demo"
  const [scenarios, setScenarios] = useState([]);
  const [stations, setStations] = useState({});

  // Live Passenger Guided Flow state
  const [journeyDate, setJourneyDate] = useState(() =>
    new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" })
  );
  const [train1No, setTrain1No] = useState("");
  const [train1Data, setTrain1Data] = useState(null);
  const [loadingT1, setLoadingT1] = useState(false);
  const [boardingStn, setBoardingStn] = useState("");
  const [interchangeStn, setInterchangeStn] = useState("");

  const [train2No, setTrain2No] = useState("");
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
  const [chatMessages, setChatMessages] = useState([]);
  const [explaining, setExplaining] = useState(false);
  const chatBodyRef = useRef(null);
  const [focusTarget, setFocusTarget] = useState("all");
  const [focusSeq, setFocusSeq] = useState(0);
  const [showRailOverlay, setShowRailOverlay] = useState(true);
  const [mapOutcome, setMapOutcome] = useState(null);
  const [selectedBackupIdx, setSelectedBackupIdx] = useState(0);
  const [selectedTransferIdx, setSelectedTransferIdx] = useState(0);
  const [hotelsData, setHotelsData] = useState(null);
  const [hotelsLoading, setHotelsLoading] = useState(false);
  const [hotelsError, setHotelsError] = useState("");
  const [extraLegs, setExtraLegs] = useState([]);

  const mapFrameRef = useRef(null);

  const focusMap = (target) => {
    setFocusTarget(target);
    setFocusSeq((n) => n + 1);
    if (mapFrameRef.current && typeof mapFrameRef.current.scrollIntoView === "function") {
      mapFrameRef.current.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  };

  const autoRef = useRef(null);

  // Register auth token provider & 401 handler BEFORE mount/polling effects fire requests
  useEffect(() => {
    setAuthHandlers({
      getToken: async () => (authConfigured ? getValidAccessToken() : null),
      onUnauthorized: () => {
        if (!authConfigured) return;
        clearSession();
        setSession(null);
        setAutoPlay(false);
        setTripId(null);
        setData(null);
        setSavedTrips([]);
    setUserProfile(null);
    setSearchHistory([]);
    setProfileNameInput("");
    setProfileSavedMsg("");
    setMode("live");
        setEmail("");
        setDemoForm((prev) => ({ ...prev, email: "" }));
        setTrain1Data(null);
        setTrain2Data(null);
        setBoardingStn("");
        setInterchangeStn("");
        setDestStn("");
        setExtraLegs([]);
        setExplanation(null);
        setSubStatus(null);
        setOfflineMode(false);
        setHotelsData(null);
        setHotelsError("");
        setSelectedTransferIdx(0);
        setAuthNotice("");
        localStorage.removeItem(CACHE_KEY);
        setError("Your session has expired or is unauthorized. Please sign in again.");
      }
    });
    return () => setAuthHandlers({});
  }, [authConfigured]);

  useEffect(() => {
    api.health().then(() => setApiOk(true)).catch(() => setApiOk(false));
    api
      .scenarios()
      .then((res) => {
        setScenarios(res.scenarios || []);
        setStations(res.stations || {});
      })
      .catch(() => {});

    if (!authConfigured || session) {
      try {
        const cached = JSON.parse(localStorage.getItem(CACHE_KEY) || "null");
        const ownerOk =
          !authConfigured ||
          !cached?.trip?.userId ||
          !session?.sub ||
          cached.trip.userId === session.sub;
        if (cached?.trip?.tripId && cached.trip.status === "ACTIVE" && ownerOk) {
          setTripId(cached.trip.tripId);
          setData(cached);
        } else if (cached && !ownerOk) {
          localStorage.removeItem(CACHE_KEY);
        }
      } catch {}
    }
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

  // Keep Step 2 Destination Station valid if Interchange Station changes after loading Train 2
  useEffect(() => {
    if (!train2Data) return;
    if (destChoices.length === 0) {
      if (destStn) setDestStn("");
      return;
    }
    if (!destChoices.some((h) => h.code === destStn)) {
      setDestStn(destChoices[destChoices.length - 1].code);
    }
  }, [interchangeStn, train2Data, destChoices, destStn]);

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
        const defaultInter = list[Math.min(list.length - 1, Math.max(1, Math.floor(list.length / 2)))].code;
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

  const loadTrain2 = async (tnoOverride, interchangeOverride) => {
    const tno = (tnoOverride ?? train2No).trim();
    const targetInter = interchangeOverride ?? interchangeStn;
    if (!tno) return;
    setLoadingT2(true);
    setError("");
    try {
      const res = await api.railradarTrain(tno, true);
      setTrain2Data(res);
      const list = res.halts || [];
      const idx = list.findIndex((h) => h.code === targetInter);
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

  const handleHeroQuickSearch = async (e) => {
    e.preventDefault();
    setError("");
    const t1 = train1No.trim();
    const t2 = train2No.trim();
    if (!t1) return;
    setLoadingT1(true);
    let chosenInter = interchangeStn;
    try {
      const res = await api.railradarTrain(t1, true);
      setTrain1Data(res);
      const list = res.halts || [];
      if (list.length >= 2) {
        const defaultBoard = list[0].code;
        const preferred = list.find((h, i) => i > 0 && (h.code === "PRYJ" || h.code === "CNB"));
        chosenInter = preferred
          ? preferred.code
          : list[Math.min(list.length - 1, Math.max(1, Math.floor(list.length / 2)))].code;
        setBoardingStn(defaultBoard);
        setInterchangeStn(chosenInter);
      }
    } catch (err) {
      setTrain1Data(null);
      setError(`Train ${t1}: ${err.message}`);
      setLoadingT1(false);
      return;
    } finally {
      setLoadingT1(false);
    }
    if (t2 && chosenInter) {
      await loadTrain2(t2, chosenInter);
    }
    if (plannerSectionRef.current && typeof plannerSectionRef.current.scrollIntoView === "function") {
      plannerSectionRef.current.scrollIntoView({ behavior: "smooth", block: "start" });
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
    if (!tripId || (authConfigured && !session)) return;
    refreshTrip(tripId);
    const h = setInterval(() => refreshTrip(tripId), 20000);
    return () => clearInterval(h);
  }, [tripId, authConfigured, session]);

  useEffect(() => {
    if (!autoPlay || !tripId || (authConfigured && !session)) {
      clearInterval(autoRef.current);
      return;
    }
    autoRef.current = setInterval(async () => {
      try {
        const res = await api.tickTrip(tripId);
        await refreshTrip(tripId);
        if (res.stopped || (res.nowMin && res.nowMin >= 340)) setAutoPlay(false);
      } catch {
        setAutoPlay(false);
      }
    }, 1400);
    return () => clearInterval(autoRef.current);
  }, [autoPlay, tripId, authConfigured, session]);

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
      const baseDate = journeyDate || new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
      const leg1Payload = {
        train: train1Data.number || train1No.trim(),
        boardingStn,
        date: baseDate,
        schedArr: liveSchedArr
      };
      const leg2Payload = {
        train: train2Data.number || train2No.trim(),
        schedDep: liveSchedDep,
        destStn
      };
      let payload = {
        email: email.trim(),
        leg1: leg1Payload,
        leg2: leg2Payload,
        transferStn: interchangeStn,
        destStn,
        profile: pace,
        fog: "light", // fallback only; live Open-Meteo auto-classifies fog along both routes
        provider: "railradar",
        useLiveWeather: true
      };
      if (extraLegs.length > 0) {
        const legs = [leg1Payload, leg2Payload];
        const transfers = [{ station: interchangeStn, destStn }];
        for (const ex of extraLegs) {
          const exTrain = String(ex.train || "").trim();
          const exStn = String(ex.transferStn || "").trim().toUpperCase();
          const exDest = String(ex.destStn || "").trim().toUpperCase();
          if (!exTrain || !exStn || !exDest || !ex.schedArr || !ex.schedDep) {
            setError("Please fill train number, transfer station, destination, arrival and departure for every extra leg.");
            setLoading(false);
            return;
          }
          legs[legs.length - 1] = { ...legs[legs.length - 1], destStn: exStn, schedArr: ex.schedArr };
          transfers[transfers.length - 1] = { ...transfers[transfers.length - 1], destStn: exStn };
          legs.push({ train: exTrain, schedDep: ex.schedDep, destStn: exDest });
          transfers.push({ station: exStn, destStn: exDest, schedArr: ex.schedArr, schedDep: ex.schedDep });
        }
        payload = { ...payload, legs, transfers };
      }
      const res = await api.createTrip(payload);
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
    setChatMessages([]);
    setQuestion("");
    setSubStatus(null);
    setOfflineMode(false);
    setHotelsData(null);
    setHotelsError("");
    setSelectedTransferIdx(0);
    setError("");
  };

  useEffect(() => {
    setChatMessages([]);
    setExplanation(null);
    setQuestion("");
  }, [tripId]);

  useEffect(() => {
    if (chatBodyRef.current) {
      chatBodyRef.current.scrollTop = chatBodyRef.current.scrollHeight;
    }
  }, [chatMessages, explaining]);

  const handleExplain = async (qText) => {
    if (!tripId || explaining) return;
    const raw = qText !== undefined ? String(qText) : question;
    const q = raw.trim();
    if (!q) return;

    const userMsg = {
      id: `u-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      role: "user",
      text: q,
      ts: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
    };
    const nextHistory = [...chatMessages, userMsg].slice(-6).map((m) => ({ role: m.role, text: m.text }));
    setChatMessages((prev) => [...prev, userMsg]);
    if (qText === undefined) setQuestion("");
    setExplaining(true);
    try {
      const res = await api.explainTrip(tripId, q, nextHistory);
      setExplanation(res);
      setChatMessages((prev) => [
        ...prev,
        {
          id: `a-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
          role: "assistant",
          text: res?.answer || "No live answer was returned.",
          facts: Array.isArray(res?.facts) ? res.facts : [],
          engine: res?.engine || "deterministic-grounded",
          ts: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
        }
      ]);
    } catch (err) {
      setError(err.message);
      setChatMessages((prev) => [
        ...prev,
        {
          id: `e-${Date.now()}`,
          role: "assistant",
          text: `Sorry, I couldn't reach the journey assistant right now (${err.message}). Please try again.`,
          isError: true,
          ts: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
        }
      ]);
    } finally {
      setExplaining(false);
    }
  };

  const getChatSuggestions = () => {
    const lastUser = [...chatMessages].reverse().find((m) => m.role === "user");
    const lastQ = (lastUser?.text || "").toLowerCase();
    const t1 = activeTrip?.leg1?.train || "Train 1";
    const t2 = activeTrip?.leg2?.train || "Train 2";
    const stn = activeTrip?.transferStn || "the interchange";
    if (!lastUser) {
      return [
        "Why this risk?",
        `Will I catch Train ${t2}?`,
        "How is the route fog?",
        `Where can I wait or eat at ${stn}?`
      ];
    }
    if (lastQ.includes("fog") || lastQ.includes("weather") || lastQ.includes("visibility")) {
      return [`Will I catch Train ${t2}?`, "Show backup trains", "Historical punctuality?", "How many alerts sent?"];
    }
    if (lastQ.includes("hotel") || lastQ.includes("eat") || lastQ.includes("wait") || lastQ.includes("food")) {
      return ["Show backup trains", `Check Train ${t1} status`, "Platform & walking buffer?", "Data freshness?"];
    }
    if (lastQ.includes("next") || lastQ.includes("backup") || lastQ.includes("alternative")) {
      return [`Where can I wait or eat at ${stn}?`, "How is the route fog?", `Check Train ${t2} status`, "How many alerts sent?"];
    }
    return ["Show backup trains", "How is the route fog?", `Where can I wait or eat at ${stn}?`, "Historical punctuality?"];
  };

  const refreshUserHistory = async () => {
    if (!authConfigured || !session) return;
    try {
      const me = await api.getProfile();
      if (me?.profile) {
        setUserProfile(me.profile);
        setProfileNameInput(me.profile.displayName || "");
        setProfilePaceInput(me.profile.defaultPace || "normal");
        if (me.profile.defaultPace) setPace(me.profile.defaultPace);
      }
      if (Array.isArray(me?.searchHistory)) setSearchHistory(me.searchHistory);
      if (Array.isArray(me?.trips)) setSavedTrips(me.trips);
    } catch {
      api
        .listTrips()
        .then((res) => setSavedTrips(res.trips || []))
        .catch(() => {});
    }
  };

  // Pre-fill alert email from authenticated account & sync DynamoDB user profile + history
  useEffect(() => {
    if (session?.email) {
      setEmail((prev) => prev || session.email);
      setDemoForm((prev) => (prev.email ? prev : { ...prev, email: session.email }));
    }
    if (authConfigured && session && !tripId) {
      if (pendingDisplayNameRef.current) {
        const nm = pendingDisplayNameRef.current;
        pendingDisplayNameRef.current = "";
        api
          .updateProfile({ displayName: nm })
          .catch(() => {})
          .finally(() => refreshUserHistory());
      } else {
        refreshUserHistory();
      }
    }
  }, [authConfigured, session, tripId]);

  const handleSaveProfile = async (e) => {
    e.preventDefault();
    setSavingProfile(true);
    setProfileSavedMsg("");
    setError("");
    try {
      const res = await api.updateProfile({
        displayName: profileNameInput.trim(),
        defaultPace: profilePaceInput
      });
      if (res?.profile) {
        setUserProfile(res.profile);
        setPace(res.profile.defaultPace || "normal");
      }
      setProfileSavedMsg("Profile saved to database.");
    } catch (err) {
      setError(err?.message || "Could not save profile.");
    } finally {
      setSavingProfile(false);
    }
  };

  const handleClearHistory = async () => {
    setError("");
    try {
      await api.clearSearchHistory();
      setSearchHistory([]);
    } catch (err) {
      setError(err?.message || "Could not clear search history.");
    }
  };

  const handleReplayHistoryItem = async (item) => {
    setError("");
    if (item.tripId) {
      const existing = savedTrips.find((t) => t.tripId === item.tripId);
      if (existing) {
        setTripId(item.tripId);
        return;
      }
    }
    if (item.mode === "sim") {
      setMode("demo");
      setDemoForm((prev) => ({
        ...prev,
        leg1Train: item.leg1Train || prev.leg1Train,
        leg2Train: item.leg2Train || prev.leg2Train,
        transferStn: item.transferStn || prev.transferStn,
        destStn: item.destStn || prev.destStn,
        scenario: item.scenario || prev.scenario
      }));
      return;
    }
    setMode("live");
    if (item.leg1Train) {
      setTrain1No(item.leg1Train);
      await loadTrain1(item.leg1Train);
    }
    if (item.leg2Train) {
      setTrain2No(item.leg2Train);
    }
  };

  const handleAuthSubmit = async (e) => {
    e.preventDefault();
    setError("");
    setAuthNotice("");
    setAuthBusy(true);
    try {
      if (authView === "signin") {
        const s = await signIn(authEmail, authPassword);
        localStorage.removeItem(CACHE_KEY);
        setSession(s);
        setAuthPassword("");
        setShowPassword(false);
      } else if (authView === "signup") {
        if (authPassword !== authConfirmPassword) {
          setError("Passwords do not match. Please re-enter the same password.");
          setAuthBusy(false);
          return;
        }
        await signUp(authEmail, authPassword);
        if (authName.trim()) {
          pendingDisplayNameRef.current = authName.trim();
        }
        setAuthPassword("");
        setAuthConfirmPassword("");
        setShowPassword(false);
        setShowConfirmPassword(false);
        setAuthView("confirm");
        setAuthNotice("Account created. Check your email for the verification code.");
      } else if (authView === "confirm") {
        await confirmSignUp(authEmail, authCode);
        setAuthCode("");
        setAuthView("signin");
        setAuthNotice("Email verified. You can now sign in.");
      }
    } catch (err) {
      setError(err?.message || "Authentication failed.");
    } finally {
      setAuthBusy(false);
    }
  };

  const handleSignOut = async () => {
    setAutoPlay(false);
    await signOut();
    setSession(null);
    setTripId(null);
    setData(null);
    setSavedTrips([]);
    setUserProfile(null);
    setSearchHistory([]);
    setProfileNameInput("");
    setProfileSavedMsg("");
    setMode("live");
    setEmail("");
    setDemoForm((prev) => ({ ...prev, email: "" }));
    setTrain1Data(null);
    setTrain2Data(null);
    setBoardingStn("");
    setInterchangeStn("");
    setDestStn("");
    setExtraLegs([]);
    setExplanation(null);
    setSubStatus(null);
    setOfflineMode(false);
    setHotelsData(null);
    setHotelsError("");
    setSelectedTransferIdx(0);
    setAuthNotice("");
    setError("");
    localStorage.removeItem(CACHE_KEY);
  };

  useEffect(() => {
    setHotelsData(null);
    setHotelsError("");
    if (typeof data?.selectedTransferIndex === "number") {
      setSelectedTransferIdx(data.selectedTransferIndex);
    } else {
      setSelectedTransferIdx(0);
    }
  }, [tripId]);

  const handleLoadHotels = async (stationCode) => {
    if (!stationCode || hotelsLoading) return;
    setHotelsLoading(true);
    setHotelsError("");
    try {
      const res = await api.hotels(stationCode, { tripId });
      setHotelsData(res);
    } catch (err) {
      setHotelsError(err?.message || "Could not load nearby hotel locations.");
    } finally {
      setHotelsLoading(false);
    }
  };

  const trip = data?.trip;
  const snapshots = data?.snapshots || [];
  const alerts = data?.alerts || [];
  const transfers = Array.isArray(trip?.transfers) ? trip.transfers : [];
  const isMultiLeg = transfers.length > 1 && Array.isArray(trip?.legs) && trip.legs.length >= transfers.length + 1;
  const safeTransferIdx = isMultiLeg ? Math.min(selectedTransferIdx, transfers.length - 1) : 0;
  const activeTransfer = isMultiLeg ? transfers[safeTransferIdx] : null;
  const activeTrip =
    trip && isMultiLeg && safeTransferIdx > 0 && activeTransfer
      ? {
          ...trip,
          leg1: trip.legs[safeTransferIdx],
          leg2: trip.legs[safeTransferIdx + 1],
          transferStn: activeTransfer.station || trip.transferStn,
          destStn: activeTransfer.destStn || trip.destStn,
          arrMinOfDay: activeTransfer.arrMinOfDay ?? trip.arrMinOfDay,
          depMinOfDay: activeTransfer.depMinOfDay ?? trip.depMinOfDay,
          gapMin: activeTransfer.gapMin ?? trip.gapMin,
          mctMin: activeTransfer.mctMin ?? trip.mctMin,
          state: activeTransfer.state || trip.state,
          riskScore: activeTransfer.riskScore,
          lastP: activeTransfer.riskScore,
          riskScoreRange: activeTransfer.riskScoreRange,
          mu: activeTransfer.mu,
          sigma: activeTransfer.sigma,
          muConn: activeTransfer.muConn,
          sigmaConn: activeTransfer.sigmaConn,
          disrupted: Boolean(activeTransfer.disrupted),
          disruptionReason: activeTransfer.disruptionReason,
          leg1Status: activeTransfer.leg1Status ?? trip.leg1Status,
          leg2Status: activeTransfer.leg2Status ?? trip.leg2Status,
          leg1DataStatus: activeTransfer.leg1DataStatus,
          leg2DataStatus: activeTransfer.leg2DataStatus,
          conditionalOnLeg2Schedule: activeTransfer.conditionalOnLeg2Schedule ?? trip.conditionalOnLeg2Schedule,
          staleMin: activeTransfer.staleMin ?? trip.staleMin,
          leg1LiveMeta: trip.legLiveMeta?.[`leg${safeTransferIdx + 1}`] || (safeTransferIdx === 1 ? trip.leg2LiveMeta : null),
          leg2LiveMeta: trip.legLiveMeta?.[`leg${safeTransferIdx + 2}`] || null
        }
      : trip;
  const activeRec =
    isMultiLeg && Array.isArray(data?.transferRecommendations) && data.transferRecommendations[safeTransferIdx]
      ? data.transferRecommendations[safeTransferIdx]
      : data?.recommendations;
  const options = activeRec?.options || data?.options || [];
  const isSim = trip ? isSimulatedTrip(trip) : false;
  const stateMeta = activeTrip ? STATE_META[activeTrip.state] || STATE_META.UNKNOWN : null;
  const platformChanges = Array.isArray(trip?.platformChanges) ? trip.platformChanges : [];
  const { arriving: pfChangeLeg1, departing: pfChangeLeg2 } = getTransferPlatformChanges(
    platformChanges,
    safeTransferIdx
  );
  const stayNeed = evaluateStayNeed(activeTrip);

  const chartData = snapshots.map((s, idx) => ({
    time: isSim ? fmtClock(s.nowMin) : `Check ${idx + 1}`,
    pct: s.p !== null && s.p !== undefined ? Math.round(Number(s.p) * 100) : null
  }));

  const mctBase = stations[interchangeStn]?.mctMin || 20;
  const paceMult = pace === "easy" ? 0.75 : pace === "slow" ? 1.5 : 1.0;
  const estMct = Math.round(mctBase * paceMult);

  useEffect(() => {
    if (!bootLoading) return;
    const t = setTimeout(() => setBootLoading(false), 680);
    return () => clearTimeout(t);
  }, [bootLoading]);

  // GSAP entrance & mode-switch choreography (respects reduced motion)
  useEffect(() => {
    if (!appRootRef.current) return;
    if (typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      return;
    }
    const ctx = gsap.context(() => {
      if (!trip) {
        gsap.fromTo(
          ".hero-title",
          { y: 24, opacity: 0 },
          { y: 0, opacity: 1, duration: 0.65, ease: "power3.out", overwrite: "auto", clearProps: "transform" }
        );
        gsap.fromTo(
          ".hero-subtitle",
          { y: 16, opacity: 0 },
          { y: 0, opacity: 1, duration: 0.55, delay: 0.1, ease: "power3.out", overwrite: "auto", clearProps: "transform" }
        );
        gsap.fromTo(
          ".hero-search-pill",
          { y: 18, opacity: 0, scale: 0.97 },
          { y: 0, opacity: 1, scale: 1, duration: 0.6, delay: 0.16, ease: "back.out(1.4)", overwrite: "auto", clearProps: "transform" }
        );
        gsap.fromTo(
          ".partner-logo",
          { y: 10, opacity: 0 },
          { y: 0, opacity: 1, duration: 0.45, stagger: 0.06, delay: 0.22, ease: "power2.out", overwrite: "auto", clearProps: "transform" }
        );
        gsap.fromTo(
          ".step-card, .card",
          { y: 20, opacity: 0 },
          { y: 0, opacity: 1, duration: 0.52, stagger: 0.08, delay: 0.18, ease: "power3.out", overwrite: "auto", clearProps: "transform" }
        );
      } else {
        gsap.fromTo(
          ".dash-risk-hero, .dash-map-dock",
          { y: 14, opacity: 0 },
          { y: 0, opacity: 1, duration: 0.5, stagger: 0.06, ease: "power3.out", overwrite: "auto", clearProps: "transform" }
        );
        gsap.fromTo(
          ".dash-map-frame",
          { y: 16, opacity: 0 },
          { y: 0, opacity: 1, duration: 0.55, delay: 0.08, ease: "power3.out", overwrite: "auto", clearProps: "transform" }
        );
        if (typeof window !== "undefined" && typeof window.matchMedia === "function" && !import.meta.env?.VITEST) {
          gsap.utils.toArray(".dash-story-chapter").forEach((chapterEl) => {
            gsap.fromTo(
              chapterEl,
              { y: 34, opacity: 0 },
              {
                y: 0,
                opacity: 1,
                duration: 0.68,
                ease: "power3.out",
                clearProps: "transform",
                scrollTrigger: {
                  trigger: chapterEl,
                  start: "top 86%",
                  once: true
                }
              }
            );
          });
        }
      }
    }, appRootRef);
    return () => ctx.revert();
  }, [mode, Boolean(trip)]);

  return (
    <div ref={appRootRef} data-theme={isDark ? "dark" : "light"}>
      <ThemeLoader
        visible={bootLoading || loading}
        label={
          loading
            ? mode === "demo"
              ? "Launching Fog Scenario..."
              : "Analyzing Live Trains & Route Fog..."
            : "Preparing Fog Mode..."
        }
        sublabel={
          loading
            ? "Calculating two-train connection probability & Open-Meteo visibility"
            : "Indian Railways connection protection · Winter fog intelligence"
        }
      />
      <header className="topbar">
        <div className="topbar-left">
          <div
            className="brand"
            onClick={() => {
              if (!trip) {
                setMode("live");
                setError("");
              }
            }}
          >
            <CloudFog size={24} color="#f22c66" aria-hidden="true" />
            <div>
              <h1>FogMode</h1>
            </div>
          </div>
          {!trip && (!authConfigured || Boolean(session)) && (
            <div className="mode-switch" role="tablist" aria-label="Tracking Mode">
              <button
                type="button"
                role="tab"
                aria-selected={mode === "live"}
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
                role="tab"
                aria-selected={mode === "demo"}
                className={`mode-btn ${mode === "demo" ? "active" : ""}`}
                onClick={() => {
                  setMode("demo");
                  setError("");
                }}
              >
                Demo Simulator
              </button>
              {authConfigured && session && (
                <button
                  type="button"
                  role="tab"
                  aria-selected={mode === "history"}
                  className={`mode-btn ${mode === "history" ? "active" : ""}`}
                  onClick={() => {
                    setMode("history");
                    setError("");
                    refreshUserHistory();
                  }}
                >
                  History ({savedTrips.length + searchHistory.length})
                </button>
              )}
            </div>
          )}
        </div>
        <div className="topbar-right">
          <button
            type="button"
            className="theme-toggle-btn"
            onClick={toggleTheme}
            title={isDark ? "Switch to Light Mode (Sunrise)" : "Switch to Dark Mode (Sunset)"}
            aria-label={isDark ? "Switch to Light theme" : "Switch to Dark theme"}
          >
            {isDark ? (
              <Moon size={13} color="#fde68a" aria-hidden="true" />
            ) : (
              <Sun size={13} color="#f22c66" aria-hidden="true" />
            )}
            <span>{isDark ? "Dark" : "Light"}</span>
          </button>
          {apiOk === true && <span className="pill ok">API Connected</span>}
          {apiOk === false && <span className="pill offline">Server Offline</span>}
          {offlineMode && (
            <span className="pill offline">
              <WifiOff size={13} aria-hidden="true" /> Cached {fmtCachedTime(data?.cachedAt)}
            </span>
          )}
          {!trip && (
            <button
              type="button"
              className="nav-pill-outline"
              onClick={() => {
                setMode(mode === "demo" ? "live" : "demo");
                setError("");
                if (plannerSectionRef.current && typeof plannerSectionRef.current.scrollIntoView === "function") {
                  plannerSectionRef.current.scrollIntoView({ behavior: "smooth", block: "start" });
                }
              }}
            >
              {mode === "demo" ? "Live Planner" : "Quick Demo"}
            </button>
          )}
          {session?.email && (
            <>
              <span className="pill">
                <User size={13} aria-hidden="true" /> {userProfile?.displayName || session.email}
              </span>
              {trip && (
                <button
                  type="button"
                  className="btn btn-outline btn-sm"
                  onClick={() => {
                    setAutoPlay(false);
                    setTripId(null);
                    setData(null);
                    setMode("history");
                    refreshUserHistory();
                  }}
                >
                  <History size={13} aria-hidden="true" /> History
                </button>
              )}
              <button type="button" className="btn btn-outline btn-sm" onClick={handleSignOut}>
                Sign Out
              </button>
            </>
          )}
          {trip && (
            <button type="button" className="end-journey-btn" onClick={handleStopTrip}>
              <LogOut size={14} aria-hidden="true" /> End Journey
            </button>
          )}
        </div>
      </header>

      {authConfigured && !session ? (
        <main className="container">
          {error && (
            <div className="error-box" role="alert">
              {error}
            </div>
          )}
          {authNotice && (
            <div className="demo-bar" role="status">
              <span style={{ fontSize: "0.86rem" }}>{authNotice}</span>
            </div>
          )}
          <section className="auth-card">
            <h2>
              <ShieldCheck size={20} color="#0B57D0" aria-hidden="true" />{" "}
              {authView === "signin"
                ? "Sign in to Fog Mode"
                : authView === "signup"
                  ? "Create a Fog Mode Account"
                  : "Verify Your Email"}
            </h2>
            <p className="muted" style={{ marginTop: 0 }}>
              {authView === "confirm"
                ? "Enter the confirmation code sent by Amazon Cognito."
                : "Sign in to track your personal two-train journeys and receive SNS delay alerts."}
            </p>
            <form onSubmit={handleAuthSubmit}>
              {authView === "signup" && (
                <label className="auth-field">
                  Full Name
                  <input
                    type="text"
                    autoComplete="name"
                    value={authName}
                    onChange={(e) => setAuthName(e.target.value)}
                    placeholder="e.g. Aditya Jakhar"
                  />
                </label>
              )}
              <label className="auth-field">
                Email
                <input
                  type="email"
                  required
                  autoComplete="email"
                  value={authEmail}
                  onChange={(e) => setAuthEmail(e.target.value)}
                  placeholder="you@example.com"
                />
              </label>
              {authView !== "confirm" && (
                <div className="auth-field auth-field-group">
                  <label htmlFor="auth-password">Password</label>
                  <div className="password-input-wrap">
                    <input
                      id="auth-password"
                      type={showPassword ? "text" : "password"}
                      required
                      minLength={8}
                      autoComplete={authView === "signin" ? "current-password" : "new-password"}
                      value={authPassword}
                      onChange={(e) => setAuthPassword(e.target.value)}
                      placeholder="At least 8 chars, upper, lower & number"
                    />
                    <button
                      type="button"
                      className="password-eye-btn"
                      aria-label={showPassword ? "Hide password" : "Show password"}
                      title={showPassword ? "Hide password" : "Show password"}
                      onClick={() => setShowPassword((v) => !v)}
                    >
                      {showPassword ? <EyeOff size={17} aria-hidden="true" /> : <Eye size={17} aria-hidden="true" />}
                    </button>
                  </div>
                </div>
              )}
              {authView === "signup" && (
                <div className="auth-field auth-field-group">
                  <label htmlFor="auth-confirm-password">Confirm Password</label>
                  <div className="password-input-wrap">
                    <input
                      id="auth-confirm-password"
                      type={showConfirmPassword ? "text" : "password"}
                      required
                      minLength={8}
                      autoComplete="new-password"
                      value={authConfirmPassword}
                      onChange={(e) => setAuthConfirmPassword(e.target.value)}
                      placeholder="Re-enter your password"
                    />
                    <button
                      type="button"
                      className="password-eye-btn"
                      aria-label={showConfirmPassword ? "Hide confirm password" : "Show confirm password"}
                      title={showConfirmPassword ? "Hide confirm password" : "Show confirm password"}
                      onClick={() => setShowConfirmPassword((v) => !v)}
                    >
                      {showConfirmPassword ? (
                        <EyeOff size={17} aria-hidden="true" />
                      ) : (
                        <Eye size={17} aria-hidden="true" />
                      )}
                    </button>
                  </div>
                  {authConfirmPassword && authPassword !== authConfirmPassword && (
                    <span className="field-error-hint">Passwords do not match</span>
                  )}
                  {authConfirmPassword && authPassword === authConfirmPassword && (
                    <span className="field-ok-hint">Passwords match</span>
                  )}
                </div>
              )}
              {authView === "confirm" && (
                <label className="auth-field">
                  Verification Code
                  <input
                    type="text"
                    required
                    inputMode="numeric"
                    value={authCode}
                    onChange={(e) => setAuthCode(e.target.value)}
                    placeholder="6-digit code"
                  />
                </label>
              )}
              <div style={{ marginTop: 14, display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                <button type="submit" className="btn btn-primary" disabled={authBusy}>
                  {authBusy
                    ? "Please wait..."
                    : authView === "signin"
                      ? "Sign In"
                      : authView === "signup"
                        ? "Create Account"
                        : "Confirm Email"}
                </button>
                {authView === "signin" && (
                  <button
                    type="button"
                    className="btn btn-outline btn-sm"
                    onClick={() => {
                      setAuthView("signup");
                      setAuthConfirmPassword("");
                      setShowPassword(false);
                      setShowConfirmPassword(false);
                      setError("");
                    }}
                  >
                    Need an account? Sign up
                  </button>
                )}
                {authView !== "signin" && (
                  <button
                    type="button"
                    className="btn btn-outline btn-sm"
                    onClick={() => {
                      setAuthView("signin");
                      setAuthConfirmPassword("");
                      setShowPassword(false);
                      setShowConfirmPassword(false);
                      setError("");
                    }}
                  >
                    Back to sign in
                  </button>
                )}
              </div>
            </form>
            <p className="muted" style={{ fontSize: "0.75rem", marginTop: 14, marginBottom: 0 }}>
              Session tokens are kept in browser session storage only and cleared when you sign out or close this tab.
            </p>
          </section>
        </main>
      ) : !trip ? (
        <>
          {/* EDITORIAL HERO SECTION (Trainy-inspired) */}
          <section className="hero-section">
            <div className="hero-inner">
              <h2 className="hero-title">
                {mode === "demo" ? "REPLAY WINTER FOG DISRUPTIONS" : "PROTECT YOUR NEXT TRAIN CONNECTION"}
              </h2>
              <p className="hero-subtitle">
                {mode === "demo"
                  ? "Simulate live winter fog delays, stale feeds, and proactive missed-connection alerts in 30 seconds."
                  : "Live Indian Railways delay tracking, winter fog intelligence, and proactive missed-connection alerts."}
              </p>

              {mode === "live" ? (
                <form className="hero-search-pill" onSubmit={handleHeroQuickSearch}>
                  <div className="hero-pill-field">
                    <span className="hero-pill-kicker">First Train</span>
                    <input
                      aria-label="Quick Train 1 number"
                      value={train1No}
                      onChange={(e) => setTrain1No(e.target.value)}
                      placeholder="e.g. 12424"
                    />
                  </div>
                  <span className="hero-pill-divider" aria-hidden="true" />
                  <div className="hero-pill-field">
                    <span className="hero-pill-kicker">Connecting Train</span>
                    <input
                      aria-label="Quick Train 2 number"
                      value={train2No}
                      onChange={(e) => setTrain2No(e.target.value)}
                      placeholder="e.g. 12310"
                    />
                  </div>
                  <button
                    type="submit"
                    className="hero-pill-submit"
                    aria-label="Search train routes"
                    disabled={loadingT1 || loadingT2}
                  >
                    {loadingT1 || loadingT2 ? (
                      <span className="fm-spinner fm-spinner-light" aria-hidden="true" />
                    ) : (
                      <Search size={18} aria-hidden="true" />
                    )}
                  </button>
                </form>
              ) : (
                <div className="hero-search-pill">
                  <div className="hero-pill-field">
                    <input
                      aria-label="Quick demo email"
                      type="email"
                      value={demoForm.email}
                      onChange={(e) => setDemoForm({ ...demoForm, email: e.target.value })}
                      placeholder="Alert Gmail (optional, e.g. you@gmail.com)"
                    />
                  </div>
                  <span className="hero-pill-divider" aria-hidden="true" />
                  <div className="hero-pill-field">
                    <input
                      readOnly
                      aria-label="Selected demo scenario"
                      value={scenarios.find((s) => s.name === demoForm.scenario)?.title || "Winter Fog Patch"}
                    />
                  </div>
                  <button
                    type="button"
                    className="hero-pill-submit"
                    onClick={() => {
                      if (plannerSectionRef.current && typeof plannerSectionRef.current.scrollIntoView === "function") {
                        plannerSectionRef.current.scrollIntoView({ behavior: "smooth", block: "start" });
                      }
                    }}
                  >
                    <FastForward size={17} aria-hidden="true" />
                  </button>
                </div>
              )}
              <div className="hero-quick-hint">
                Enter your two train numbers above or customize stations, pace &amp; alerts below
              </div>
            </div>

            <HeroViaduct isDark={isDark} />
          </section>

          {/* CAPABILITY / PARTNER STRIP */}
          <div className="partner-strip" aria-label="Powered by railway and cloud services">
            <div className="partner-strip-inner">
              <span className="partner-logo"><span className="partner-dot" /> RailRadar Live</span>
              <span className="partner-logo"><span className="partner-dot" /> Open-Meteo Fog</span>
              <span className="partner-logo"><span className="partner-dot" /> AWS EventBridge</span>
              <span className="partner-logo"><span className="partner-dot" /> Amazon SNS</span>
              <span className="partner-logo"><span className="partner-dot" /> IRCTC Retiring Rooms</span>
              <span className="partner-logo"><span className="partner-dot" /> OpenRailwayMap</span>
            </div>
          </div>

          <main className="container" ref={plannerSectionRef}>
          {error && (
            <div className="error-box" role="alert">
              {error}
            </div>
          )}
          {savedTrips.length > 0 && (
            <section className="step-card" style={{ marginBottom: 14 }}>
              {savedTrips.filter((st) => st.status === "ACTIVE").length > 0 && (
                <>
                  <h3 style={{ margin: "0 0 8px", fontSize: "0.95rem" }}>Your Active Journeys</h3>
                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                    {savedTrips
                      .filter((st) => st.status === "ACTIVE")
                      .map((st) => (
                        <button
                          type="button"
                          key={st.tripId}
                          className="btn btn-outline btn-sm"
                          onClick={() => setTripId(st.tripId)}
                        >
                          {st.leg1?.train} → {st.transferStn} → {st.leg2?.train} ({st.state || "UNKNOWN"})
                        </button>
                      ))}
                  </div>
                </>
              )}
              {savedTrips.filter((st) => st.status !== "ACTIVE").length > 0 && (
                <details style={{ marginTop: savedTrips.some((st) => st.status === "ACTIVE") ? 10 : 0 }}>
                  <summary className="muted" style={{ fontSize: "0.8rem", cursor: "pointer" }}>
                    Past / Ended Journeys ({savedTrips.filter((st) => st.status !== "ACTIVE").length})
                  </summary>
                  <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 6 }}>
                    {savedTrips
                      .filter((st) => st.status !== "ACTIVE")
                      .map((st) => (
                        <button
                          type="button"
                          key={st.tripId}
                          className="btn btn-outline btn-sm"
                          onClick={() => setTripId(st.tripId)}
                        >
                          {st.leg1?.train} → {st.transferStn} → {st.leg2?.train} ({st.status})
                        </button>
                      ))}
                  </div>
                </details>
              )}
            </section>
          )}
          {mode === "history" ? (
            <>
              {/* USER PROFILE & SESSION CARD (STORED IN DYNAMODB UsersTable) */}
              <section className="step-card">
                <div className="step-header">
                  <div className="step-title">
                    <User size={18} color="#0B57D0" aria-hidden="true" /> My Account & Session
                  </div>
                  <span className="badge live">Saved in AWS DynamoDB</span>
                </div>
                <form onSubmit={handleSaveProfile}>
                  <div className="form-grid" style={{ marginTop: 0 }}>
                    <label>
                      Full Name
                      <input
                        value={profileNameInput}
                        onChange={(e) => setProfileNameInput(e.target.value)}
                        placeholder="Your name"
                      />
                    </label>
                    <label>
                      Verified Email
                      <input value={userProfile?.email || session?.email || ""} disabled />
                    </label>
                    <label>
                      Default Platform-Change Pace
                      <select
                        value={profilePaceInput}
                        onChange={(e) => setProfilePaceInput(e.target.value)}
                      >
                        <option value="easy">Easy (0.75x)</option>
                        <option value="normal">Normal (1.0x)</option>
                        <option value="slow">Slow (1.5x — elders / wheelchair)</option>
                      </select>
                    </label>
                  </div>
                  <div style={{ marginTop: 12, display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                    <button type="submit" className="btn btn-primary btn-sm" disabled={savingProfile}>
                      {savingProfile ? "Saving..." : "Save Profile"}
                    </button>
                    {profileSavedMsg && <span className="badge live">{profileSavedMsg}</span>}
                    {userProfile?.lastLoginAt && (
                      <span className="muted" style={{ fontSize: "0.78rem" }}>
                        Last sign-in: {new Date(userProfile.lastLoginAt).toLocaleString()}
                      </span>
                    )}
                  </div>
                </form>
              </section>

              {/* PAST & ACTIVE JOURNEYS */}
              <section className="step-card">
                <div className="step-header">
                  <div className="step-title">
                    <History size={18} color="#0B57D0" aria-hidden="true" /> Past & Active Journeys ({savedTrips.length})
                  </div>
                  <button type="button" className="btn btn-outline btn-sm" onClick={refreshUserHistory}>
                    <RefreshCw size={13} aria-hidden="true" /> Refresh
                  </button>
                </div>
                {savedTrips.length === 0 ? (
                  <p className="muted" style={{ margin: 0 }}>
                    No journeys recorded yet. Start watching a live or demo journey and it will appear here.
                  </p>
                ) : (
                  savedTrips.map((st) => {
                    const isActive = st.status === "ACTIVE";
                    const pct = st.lastP != null ? `${Math.round(Number(st.lastP) * 100)}%` : "—";
                    const createdLabel = st.originEpoch
                      ? new Date(Number(st.originEpoch) * 1000).toLocaleString()
                      : "";
                    return (
                      <div key={st.tripId} className="option-item">
                        <div>
                          <div style={{ fontWeight: 700, color: "var(--text)", fontSize: "0.9rem" }}>
                            {st.leg1?.train} → {st.transferStn} → {st.leg2?.train} ({st.destStn})
                          </div>
                          <div className="muted" style={{ fontSize: "0.78rem" }}>
                            {st.provider === "sim" ? `Demo (${st.scenario})` : "Live RailRadar"} · Risk:{" "}
                            <strong>{st.state || "UNKNOWN"}</strong> ({pct})
                            {createdLabel ? ` · ${createdLabel}` : ""}
                          </div>
                        </div>
                        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                          <span className={`badge ${isActive ? "live" : ""}`}>
                            {isActive ? "ACTIVE" : "ENDED"}
                          </span>
                          <button
                            type="button"
                            className="btn btn-primary btn-sm"
                            onClick={() => setTripId(st.tripId)}
                          >
                            {isActive ? "Resume" : "View"}
                          </button>
                        </div>
                      </div>
                    );
                  })
                )}
              </section>

              {/* PAST SEARCHES */}
              <section className="step-card">
                <div className="step-header">
                  <div className="step-title">
                    <Clock size={18} color="#FF9900" aria-hidden="true" /> Recent Searches ({searchHistory.length})
                  </div>
                  {searchHistory.length > 0 && (
                    <button type="button" className="btn btn-danger btn-sm" onClick={handleClearHistory}>
                      <Trash2 size={13} aria-hidden="true" /> Clear History
                    </button>
                  )}
                </div>
                {searchHistory.length === 0 ? (
                  <p className="muted" style={{ margin: 0 }}>
                    Every train lookup and journey search you run while signed in is automatically saved here.
                  </p>
                ) : (
                  searchHistory.map((h) => (
                    <div key={h.id || `${h.searchedAt}-${h.leg1Train}`} className="option-item">
                      <div>
                        <div style={{ fontWeight: 700, color: "var(--text)", fontSize: "0.88rem" }}>
                          {h.kind === "train_lookup"
                            ? `Train ${h.leg1Train}${h.leg1Name ? ` · ${h.leg1Name}` : ""}`
                            : `${h.leg1Train} → ${h.transferStn} → ${h.leg2Train}${h.destStn ? ` (${h.destStn})` : ""}`}
                        </div>
                        <div className="muted" style={{ fontSize: "0.76rem" }}>
                          {h.kind === "train_lookup" ? "Route Lookup" : h.mode === "sim" ? `Demo (${h.scenario})` : "Live Journey"}
                          {h.searchedAt ? ` · ${new Date(h.searchedAt).toLocaleString()}` : ""}
                        </div>
                      </div>
                      <button
                        type="button"
                        className="btn btn-outline btn-sm"
                        onClick={() => handleReplayHistoryItem(h)}
                      >
                        Load Again
                      </button>
                    </div>
                  ))
                )}
              </section>
            </>
          ) : mode === "live" ? (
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
                  <label style={{ flex: "0 1 170px" }}>
                    Journey Date (IST)
                    <input
                      type="date"
                      value={journeyDate}
                      onChange={(e) => setJourneyDate(e.target.value)}
                      required
                    />
                  </label>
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
                      {loadingT1 ? (
                        <span className="fm-spinner fm-spinner-light" aria-hidden="true" />
                      ) : (
                        <Search size={15} />
                      )}{" "}
                      {loadingT1 ? "Loading Route..." : "Load Route"}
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
                    {loadingT2 ? (
                      <span className="fm-spinner fm-spinner-light" aria-hidden="true" />
                    ) : (
                      <Search size={15} />
                    )}{" "}
                    {loadingT2 ? "Loading Route..." : "Load Route"}
                  </button>
                </div>

                {!interchangeStn ? (
                  <p className="muted" style={{ marginTop: 8, marginBottom: 0 }}>
                    Load Train 1 first so we know your interchange station.
                  </p>
                ) : !train2Data ? (
                  <p className="muted" style={{ marginTop: 8, marginBottom: 0 }}>
                    Enter Train 2 and click <strong>Load Route</strong> — then choose your exact <strong>Destination Station</strong> so Fog Mode can suggest backup trains from <strong>{interchangeStn}</strong> if you miss Train 2.
                  </p>
                ) : null}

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
                            Boarding Train 2 At (Interchange)
                            <input
                              readOnly
                              value={`${interHalt2.code} — ${interHalt2.name} (Dep ${liveSchedDep}${interHalt2.platform ? ` · PF ${interHalt2.platform}` : ""})`}
                            />
                          </label>
                          <label className="dest-select-highlight">
                            Destination Station (Where you want to reach)
                            <select value={destStn} onChange={(e) => setDestStn(e.target.value)} required>
                              {destChoices.map((h) => (
                                <option key={h.code} value={h.code}>
                                  {h.code} — {h.name} (Arr {hhmm(h.arrival || h.departure)})
                                </option>
                              ))}
                            </select>
                            <span className="field-helper-note">
                              If you miss Train {train2Data.number}, Fog Mode suggests alternative trains from <strong>{interchangeStn} → {destStn || "your destination"}</strong>.
                            </span>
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
                {extraLegs.map((ex, idx) => (
                  <div key={idx} className="compact-card" style={{ marginTop: 10, background: "var(--strip-bg)" }}>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
                      <strong style={{ fontSize: "0.82rem" }}>Connecting Train {idx + 3}</strong>
                      <button
                        type="button"
                        className="btn btn-outline btn-sm"
                        onClick={() => setExtraLegs((prev) => prev.filter((_, i) => i !== idx))}
                      >
                        Remove
                      </button>
                    </div>
                    <div className="grid-2" style={{ gap: 8 }}>
                      <input
                        aria-label={`Connecting train ${idx + 3} number`}
                        placeholder="Train # (e.g. 12302)"
                        value={ex.train}
                        onChange={(e) =>
                          setExtraLegs((prev) => prev.map((r, i) => (i === idx ? { ...r, train: e.target.value } : r)))
                        }
                      />
                      <input
                        aria-label={`Transfer ${idx + 2} station`}
                        placeholder="Transfer stn (e.g. PRYJ)"
                        value={ex.transferStn}
                        onChange={(e) =>
                          setExtraLegs((prev) =>
                            prev.map((r, i) => (i === idx ? { ...r, transferStn: e.target.value.toUpperCase() } : r))
                          )
                        }
                      />
                      <input
                        aria-label={`Leg ${idx + 3} destination`}
                        placeholder="Destination (e.g. PNBE)"
                        value={ex.destStn}
                        onChange={(e) =>
                          setExtraLegs((prev) =>
                            prev.map((r, i) => (i === idx ? { ...r, destStn: e.target.value.toUpperCase() } : r))
                          )
                        }
                      />
                      <input
                        type="time"
                        aria-label={`Leg ${idx + 2} arrival`}
                        value={ex.schedArr}
                        onChange={(e) =>
                          setExtraLegs((prev) => prev.map((r, i) => (i === idx ? { ...r, schedArr: e.target.value } : r)))
                        }
                      />
                      <input
                        type="time"
                        aria-label={`Leg ${idx + 3} departure`}
                        value={ex.schedDep}
                        onChange={(e) =>
                          setExtraLegs((prev) => prev.map((r, i) => (i === idx ? { ...r, schedDep: e.target.value } : r)))
                        }
                      />
                    </div>
                  </div>
                ))}
                {extraLegs.length < 2 && (
                  <button
                    type="button"
                    className="btn btn-outline btn-sm"
                    style={{ marginTop: 10 }}
                    onClick={() =>
                      setExtraLegs((prev) => [
                        ...prev,
                        { train: "", transferStn: destStn || "", destStn: "", schedArr: "17:00", schedDep: "17:45" }
                      ])
                    }
                  >
                    <PlusCircle size={13} aria-hidden="true" /> Add another connecting train (up to 4 legs)
                  </button>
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
                      role="radio"
                      aria-checked={pace === opt.id}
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
                <FastForward size={18} color="#FF9900" /> Demo Simulator (Simulated Replay — Not Live)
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
          )}
        </main>
        </>
      ) : (
        /* ===== SPACIOUS FLOWING EDITORIAL DASHBOARD (Map scrolls smoothly upward!) ===== */
        <main className="dash-page">
          {/* TOP HERO STAGE: Risk Summary + Framed Interactive Railway Map */}
          <section className="dash-hero-stage">
            <div className="dash-hero-left">
              {error && (
                <div className="error-box" role="alert">
                  {error}
                </div>
              )}

              {subStatus === "pending_confirmation" && (
                <div className="demo-bar" style={{ background: "var(--info-bg)", borderColor: "var(--info-border)" }}>
                  <Bell size={15} color="#0B57D0" />
                  <span style={{ fontSize: "0.8rem" }}>
                    <strong>Confirm your email:</strong> Click the AWS SNS confirmation link in your inbox.
                  </span>
                </div>
              )}
              {(subStatus === "limit_reached" || subStatus === "error") && (
                <div className="error-box" role="alert" style={{ fontSize: "0.8rem", marginBottom: 10 }}>
                  {subStatus === "limit_reached"
                    ? "Email alert cap reached (5 active journeys). End an older active journey to receive Gmail alerts for this one."
                    : "Could not attach email alerts via AWS SNS right now. Risk updates will still appear live on this dashboard."}
                </div>
              )}

              {isMultiLeg && (
                <div className="compact-card" style={{ padding: "10px 12px" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6, flexWrap: "wrap", marginBottom: 6 }}>
                    <strong style={{ fontSize: "0.8rem", color: "var(--text)" }}>
                      Multi-Leg Journey ({trip.legs.length} legs · {transfers.length} transfers)
                    </strong>
                    <span className="badge">
                      Overall: {trip.overallState || activeTrip.state}
                      {trip.overallRiskScore != null ? ` (${Math.round(Number(trip.overallRiskScore) * 100)}%)` : ""}
                    </span>
                  </div>
                  <div className="muted" style={{ fontSize: "0.7rem", marginBottom: 6 }}>
                    Overall summary is a worst-transfer heuristic, not a joint probability.
                  </div>
                  <div className="transfer-tabs" role="tablist" aria-label="Journey Transfers">
                    {transfers.map((tr, idx) => (
                      <button
                        key={idx}
                        type="button"
                        role="tab"
                        aria-selected={safeTransferIdx === idx}
                        className={`transfer-tab ${safeTransferIdx === idx ? "active" : ""}`}
                        onClick={() => {
                          setSelectedTransferIdx(idx);
                          setHotelsData(null);
                          setHotelsError("");
                        }}
                      >
                        T{idx + 1}: {tr.station} ({tr.state || "UNKNOWN"})
                      </button>
                    ))}
                  </div>
                </div>
              )}

              {/* EDITORIAL HERO RISK CARD WITH GSAP RADIAL GAUGE & MINI VIADUCT ART */}
              {(() => {
                const rawScore = activeTrip.riskScore ?? activeTrip.lastP;
                const isDisrupted = activeTrip.state === "DISRUPTED";
                const freshness = classifyDataFreshness(trip, activeTrip);
                const scoreRange =
                  Array.isArray(activeTrip.riskScoreRange) && activeTrip.riskScoreRange.length === 2
                    ? `${Math.round(Number(activeTrip.riskScoreRange[0]) * 100)}–${Math.round(Number(activeTrip.riskScoreRange[1]) * 100)}%`
                    : null;
                const gapNum = Math.round(Number(activeTrip.gapMin || 0));
                const mctNum = Math.round(Number(activeTrip.mctMin || 0));
                const mu1Num = activeTrip.mu != null && Number.isFinite(Number(activeTrip.mu)) ? Math.round(Number(activeTrip.mu)) : null;
                const mu2Num = activeTrip.muConn != null && Number.isFinite(Number(activeTrip.muConn)) ? Math.round(Number(activeTrip.muConn)) : 0;
                const spareEst = mu1Num !== null ? gapNum + mu2Num - mu1Num - mctNum : gapNum - mctNum;
                const verdictText = isDisrupted
                  ? "Journey Disrupted — Check Alternatives"
                  : activeTrip.state === "CRITICAL" || spareEst < 0
                    ? `Likely to Miss (${spareEst < 0 ? `${Math.abs(spareEst)}m short` : "high risk"})`
                    : activeTrip.state === "AT_RISK"
                      ? `Connection at Risk (${spareEst >= 0 ? `~${spareEst}m margin` : `${Math.abs(spareEst)}m short`})`
                      : activeTrip.state === "WATCH"
                        ? `Catchable · Tight (~+${Math.max(0, spareEst)}m spare)`
                        : activeTrip.state === "SAFE"
                          ? `Connection Safe (~+${Math.max(0, spareEst)}m spare)`
                          : "Verifying Live Train Status";
                return (
                  <div
                    className={`risk-banner dash-risk-hero dash-risk-${activeTrip.state || "UNKNOWN"}`}
                    role="status"
                    aria-live="polite"
                  >
                    <MiniViaductBackdrop />
                    <div className="dash-risk-inner">
                      <div className="dash-risk-top">
                        <span className={`dash-state-pill dash-pill-${activeTrip.state || "UNKNOWN"}`}>
                          <span className="dash-state-dot" aria-hidden="true" />
                          <span className="risk-state">{stateMeta?.label || activeTrip.state}</span>
                        </span>
                        <span className={`badge ${freshness.tone}`} data-testid="data-freshness-badge">
                          {isSim ? "Demo — not live" : freshness.label}
                        </span>
                      </div>

                      <div className="dash-risk-main">
                        <RiskRingGauge
                          state={activeTrip.state || "UNKNOWN"}
                          score={rawScore}
                          isDisrupted={isDisrupted}
                        />
                        <div className="dash-risk-copy">
                          <div className="dash-verdict-line">{verdictText}</div>
                          <div className="dash-score-meta">
                            {isDisrupted
                              ? formatDisruptionReason(activeTrip.disruptionReason)
                              : rawScore !== null && rawScore !== undefined
                                ? `uncalibrated risk score (not a calibrated probability)${scoreRange ? ` · range ${scoreRange}` : ""}`
                                : "risk score unavailable"}
                          </div>
                          <div className="dash-summary-text">
                            {stateMeta?.summary || "Monitoring your connection automatically."}
                          </div>
                        </div>
                      </div>

                      {/* Visual Route Transfer Strip */}
                      <div className="dash-route-strip">
                        <div className="dash-route-node">
                          <span className="dash-node-code">{activeTrip.leg1?.boardingStn || activeTrip.leg1?.origin || "T1"}</span>
                          <span className="dash-node-sub">Train {activeTrip.leg1?.train}</span>
                        </div>
                        <div className="dash-route-rail rail-t1" aria-hidden="true">
                          <span className="dash-rail-dot" />
                        </div>
                        <div className="dash-route-node node-inter">
                          <span className="dash-node-code">{activeTrip.transferStn}</span>
                          <span className="dash-node-sub">Gap {gapNum}m · ~{mctNum}m walk</span>
                        </div>
                        <div className="dash-route-rail rail-t2" aria-hidden="true">
                          <span className="dash-rail-dot" />
                        </div>
                        <div className="dash-route-node">
                          <span className="dash-node-code">{activeTrip.destStn || "DEST"}</span>
                          <span className="dash-node-sub">Train {activeTrip.leg2?.train}</span>
                        </div>
                      </div>

                      {activeTrip.conditionalOnLeg2Schedule && !isDisrupted && (
                        <div className="dash-note-bar">
                          Note: Connecting train status is unavailable — assumes scheduled departure.
                        </div>
                      )}
                      {activeTransfer?.priorTransferAffected && activeTransfer?.priorTransferReason && (
                        <div className="platform-change-banner" style={{ marginTop: 6 }} role="note">
                          <AlertTriangle size={13} aria-hidden="true" />
                          <span>{activeTransfer.priorTransferReason}</span>
                        </div>
                      )}

                      <div className="dash-source-foot">
                        {freshness.providerLabel} ({freshness.code})
                        {freshness.lastUpdated ? ` · ${freshness.lastUpdated}` : ""}
                        {activeTrip.staleMin != null ? ` · ${fmtMinutes(activeTrip.staleMin, "min old")}` : ""}
                      </div>

                      <div className="dash-risk-actions">
                        {!isSim && (
                          <button
                            type="button"
                            className="btn btn-primary btn-sm"
                            onClick={handleTick}
                            disabled={ticking || trip.status === "ENDED"}
                          >
                            <RefreshCw size={13} aria-hidden="true" /> {ticking ? "Updating..." : "Refresh Live"}
                          </button>
                        )}
                        <button type="button" className="end-journey-btn" onClick={handleStopTrip}>
                          <LogOut size={13} aria-hidden="true" /> End Journey
                        </button>
                      </div>
                    </div>
                  </div>
                );
              })()}

              {/* DOCKED LIVE MAP STATUS, FOCUS & DEMO CONTROLS (Zero overlap on map!) */}
              <div className="dash-map-dock">
                {mapOutcome && (
                  <div className={`dash-dock-status dock-tone-${mapOutcome.tone}`}>
                    <div className="dash-dock-status-top">
                      <span className="dash-dock-badge">{mapOutcome.badge}</span>
                      {isSim && <span className="dash-dock-clock">Clock {fmtClock(trip.simNowMin)}</span>}
                    </div>
                    <div className="dash-dock-headline">{mapOutcome.headline}</div>
                    <div className="dash-dock-clocks">
                      <span>🚆 T1: <strong>{mapOutcome.t1Clock}</strong></span>
                      <span>🚆 T2: <strong>{mapOutcome.t2Clock}</strong></span>
                    </div>
                  </div>
                )}

                <div className="dash-dock-controls" role="group" aria-label="Map view controls">
                  <button
                    type="button"
                    className={`dock-btn ${focusTarget === "all" ? "active" : ""}`}
                    onClick={() => focusMap("all")}
                  >
                    <Compass size={13} aria-hidden="true" /> Whole Route
                  </button>
                  <button
                    type="button"
                    className={`dock-btn ${focusTarget === "t1" ? "active" : ""}`}
                    onClick={() => focusMap("t1")}
                  >
                    <Train size={13} aria-hidden="true" /> Train 1
                  </button>
                  <button
                    type="button"
                    className={`dock-btn ${focusTarget === "inter" ? "active" : ""}`}
                    onClick={() => focusMap("inter")}
                  >
                    <LocateFixed size={13} aria-hidden="true" /> {activeTrip.transferStn}
                  </button>
                  <button
                    type="button"
                    className={`dock-btn ${focusTarget === "t2" ? "active" : ""}`}
                    onClick={() => focusMap("t2")}
                  >
                    <Train size={13} aria-hidden="true" /> Train 2
                  </button>
                  <button
                    type="button"
                    className={`dock-btn ${showRailOverlay ? "rail-on" : ""}`}
                    onClick={() => setShowRailOverlay((v) => !v)}
                  >
                    <Layers size={13} aria-hidden="true" /> Rail {showRailOverlay ? "ON" : "OFF"}
                  </button>
                </div>

                {isSim && (
                  <div className="dash-dock-demo">
                    <span className="dash-dock-demo-clock">{fmtClock(trip.simNowMin)}</span>
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      onClick={handleTick}
                      disabled={ticking || trip.status === "ENDED"}
                    >
                      <FastForward size={13} aria-hidden="true" /> +10m
                    </button>
                    <button
                      type="button"
                      className={`btn btn-sm ${autoPlay ? "btn-danger" : "btn-orange"}`}
                      onClick={() => setAutoPlay((v) => !v)}
                      disabled={trip.status === "ENDED"}
                    >
                      {autoPlay ? <Pause size={13} aria-hidden="true" /> : <Play size={13} aria-hidden="true" />}{" "}
                      {autoPlay ? "Pause" : "Auto-Play"}
                    </button>
                    <button
                      type="button"
                      className={`btn btn-sm ${trip.dropFeed ? "btn-danger" : "btn-outline"}`}
                      onClick={() => handlePatch({ dropFeed: !trip.dropFeed })}
                    >
                      <Radio size={13} aria-hidden="true" /> {trip.dropFeed ? "Restore" : "Drop Feed"}
                    </button>
                  </div>
                )}
              </div>
            </div>

            {/* RIGHT COLUMN: BIG, FULL-HEIGHT 100% CLEAN INTERACTIVE RAILWAY MAP */}
            <section className="dash-map-frame dash-map-large" ref={mapFrameRef} aria-label="Live Railway Route Map">
              <JourneyMap
                trip={activeTrip}
                stations={stations}
                options={options}
                hotels={hotelsData?.hotels || []}
                isSim={isSim}
                focusTarget={focusTarget}
                focusSeq={focusSeq}
                showRailOverlay={showRailOverlay}
                onOutcomeChange={setMapOutcome}
              />
            </section>
          </section>

          {/* BALANCED BENTO ROW: BOTH TRAINS + ALERTS & RISK TIMELINE (ZERO EMPTY SPACE!) */}
          <section className="dash-flow-section">
            <div className="dash-grid-2" style={{ marginBottom: 18 }}>
              {/* TRAIN 1 CARD */}
              <div
                className="compact-card clickable-card dash-train-card dash-train-1"
                role="button"
                tabIndex={0}
                onClick={() => focusMap("t1")}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    focusMap("t1");
                  }
                }}
                title={`Click to locate Train ${safeTransferIdx + 1} on map`}
              >
                <h3>
                  <span>
                    <Train size={16} color="#3b82f6" style={{ verticalAlign: "-2px", marginRight: 6 }} />
                    Train {safeTransferIdx + 1} · {activeTrip.leg1?.train}
                  </span>
                  <span className="badge">{trip.effectiveFog || trip.fog} fog</span>
                </h3>
                <div className="muted" style={{ fontSize: "0.8rem" }}>
                  {activeTrip.leg1?.trainName || activeTrip.leg1LiveMeta?.train_name || "Feeder Train"} ·{" "}
                  {activeTrip.leg1?.boardingStn ? `${activeTrip.leg1.boardingStn} → ` : ""}
                  {activeTrip.transferStn}
                </div>
                {pfChangeLeg1 && (
                  <div className="platform-change-banner" role="status" aria-live="polite">
                    <AlertTriangle size={13} aria-hidden="true" />
                    <span>
                      <strong>Platform changed:</strong> PF {pfChangeLeg1.from} → PF {pfChangeLeg1.to} ({formatPlatformChangeKind(pfChangeLeg1.kind)})
                    </span>
                  </div>
                )}
                {activeTrip.leg1LiveMeta?.current_station_name && (
                  <div className="muted" style={{ marginTop: 6, color: "var(--link)", fontWeight: 600, fontSize: "0.8rem" }}>
                    <MapPin size={12} style={{ verticalAlign: "-2px" }} /> Near {activeTrip.leg1LiveMeta.current_station_name}
                    {activeTrip.leg1LiveMeta.platform ? ` · PF ${activeTrip.leg1LiveMeta.platform}` : ""}
                  </div>
                )}
                <div className="kv-list kv-list-4" style={{ marginTop: 10 }}>
                  <div className="kv">
                    <div className="k">Arr {activeTrip.transferStn}</div>
                    <div className="v">{hhmm(activeTrip.leg1?.schedArr)}</div>
                  </div>
                  <div className="kv">
                    <div className="k">Pred. Delay</div>
                    <div className="v">
                      {activeTrip.mu != null
                        ? `${Number(activeTrip.mu) >= 0 ? "+" : ""}${Math.round(Number(activeTrip.mu))}m (${activeTrip.sigma != null ? `±${Math.round(Number(activeTrip.sigma))}m` : "±N/A"})`
                        : "Unavailable"}
                    </div>
                  </div>
                  <div className="kv">
                    <div className="k">Route Fog</div>
                    <div className="v">
                      {trip.weather?.minVisibilityM != null ? `${Math.round(Number(trip.weather.minVisibilityM))}m` : "Preset"}
                    </div>
                  </div>
                  <div className="kv">
                    <div className="k">Freshness</div>
                    <div className="v">{activeTrip.staleMin != null ? fmtMinutes(activeTrip.staleMin, "min old") : "Unavailable"}</div>
                  </div>
                </div>
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 10 }}>
                  {(() => {
                    const st1 = formatTrainDataStatus(activeTrip.leg1Status, activeTrip.leg1DataStatus);
                    return <span className={`badge ${st1.tone}`}>{st1.label}</span>;
                  })()}
                  {trip.useLiveWeather && trip.weatherIsPartial && trip.weatherCoverageWarning && (
                    <span className="badge warn">
                      <AlertTriangle size={11} aria-hidden="true" /> {trip.weatherCoverageWarning}
                    </span>
                  )}
                </div>
                {(() => {
                  const hl =
                    isMultiLeg && trip.historicalContext?.perTransfer?.[safeTransferIdx]?.arriving
                      ? trip.historicalContext.perTransfer[safeTransferIdx].arriving
                      : trip.historicalContext?.leg1;
                  const blend = (isMultiLeg && activeTransfer?.priorBlend) || (!isMultiLeg ? trip.priorBlend : null);
                  const w1 = Number(blend?.leg1Weight || 0);
                  if (!hl?.available) return null;
                  return (
                    <div className="dash-hist-pill" data-testid="hist-leg1">
                      <strong>HISTORICAL prior</strong> ({hl.matchLevel}, n={hl.count}, {hl.confidence}): median{" "}
                      {hl.medianMin != null ? `+${Math.round(Number(hl.medianMin))}m` : "N/A"} · p90{" "}
                      {hl.p90Min != null ? `+${Math.round(Number(hl.p90Min))}m` : "N/A"}
                      {hl.onTimeRate != null ? ` · ${Math.round(Number(hl.onTimeRate) * 100)}% on-time` : ""} (not live)
                      {w1 > 0 && (
                        <span style={{ marginLeft: 8 }} data-testid="blend-leg1">
                          · Blended: {Math.round((1 - w1) * 100)}% live / {Math.round(w1 * 100)}% historical prior
                        </span>
                      )}
                    </div>
                  );
                })()}
              </div>

              {/* TRAIN 2 CARD */}
              <div
                className="compact-card clickable-card dash-train-card dash-train-2"
                role="button"
                tabIndex={0}
                onClick={() => focusMap("t2")}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    focusMap("t2");
                  }
                }}
                title={`Click to locate Train ${safeTransferIdx + 2} on map`}
              >
                <h3>
                  <span>
                    <Train size={16} color="#f22c66" style={{ verticalAlign: "-2px", marginRight: 6 }} />
                    Train {safeTransferIdx + 2} · {activeTrip.leg2?.train}
                  </span>
                  <span className="badge">{trip.effectiveFogLeg2 || trip.effectiveFog || trip.fog} fog</span>
                </h3>
                <div className="muted" style={{ fontSize: "0.8rem" }}>
                  {activeTrip.leg2?.trainName || activeTrip.leg2LiveMeta?.train_name || "Connecting Train"} · {activeTrip.transferStn} →{" "}
                  {activeTrip.destStn}
                </div>
                {pfChangeLeg2 && (
                  <div className="platform-change-banner" role="status" aria-live="polite">
                    <AlertTriangle size={13} aria-hidden="true" />
                    <span>
                      <strong>Platform changed:</strong> PF {pfChangeLeg2.from} → PF {pfChangeLeg2.to} ({formatPlatformChangeKind(pfChangeLeg2.kind)})
                    </span>
                  </div>
                )}
                {activeTrip.leg2LiveMeta?.current_station_name && (
                  <div className="muted" style={{ marginTop: 6, color: "var(--watch)", fontWeight: 600, fontSize: "0.8rem" }}>
                    <MapPin size={12} style={{ verticalAlign: "-2px" }} /> Near {activeTrip.leg2LiveMeta.current_station_name}
                    {activeTrip.leg2LiveMeta.platform ? ` · PF ${activeTrip.leg2LiveMeta.platform}` : ""}
                  </div>
                )}
                <div className="kv-list kv-list-4" style={{ marginTop: 10 }}>
                  <div className="kv">
                    <div className="k">Dep {activeTrip.transferStn}</div>
                    <div className="v">{hhmm(activeTrip.leg2?.schedDep)}</div>
                  </div>
                  <div className="kv">
                    <div className="k">Train {safeTransferIdx + 2} Delay</div>
                    <div className="v" style={{ fontSize: "0.8rem" }}>
                      {formatConnectingDelay(activeTrip).text}
                    </div>
                  </div>
                  <div className="kv">
                    <div className="k">Route Fog</div>
                    <div className="v">
                      {trip.weatherLeg2?.minVisibilityM != null ? `${Math.round(Number(trip.weatherLeg2.minVisibilityM))}m` : "Preset"}
                    </div>
                  </div>
                  <div className="kv">
                    <div className="k">Dest Arrival</div>
                    <div className="v">{activeTrip.leg2?.destArr || "See schedule"}</div>
                  </div>
                </div>
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 10 }}>
                  {(() => {
                    const st2 = formatTrainDataStatus(activeTrip.leg2Status, activeTrip.leg2DataStatus);
                    return <span className={`badge ${st2.tone}`}>{st2.label}</span>;
                  })()}
                  {trip.useLiveWeather && trip.weatherLeg2CoverageWarning && (
                    <span className="badge warn">
                      <AlertTriangle size={11} aria-hidden="true" /> {trip.weatherLeg2CoverageWarning}
                    </span>
                  )}
                </div>
                {(() => {
                  const hl2 =
                    isMultiLeg && trip.historicalContext?.perTransfer?.[safeTransferIdx]?.departing
                      ? trip.historicalContext.perTransfer[safeTransferIdx].departing
                      : trip.historicalContext?.leg2;
                  const blend2 = (isMultiLeg && activeTransfer?.priorBlend) || (!isMultiLeg ? trip.priorBlend : null);
                  const w2 = Number(blend2?.leg2Weight || 0);
                  if (!hl2?.available) return null;
                  return (
                    <div className="dash-hist-pill" data-testid="hist-leg2">
                      <strong>HISTORICAL prior</strong> ({hl2.matchLevel}, n={hl2.count}, {hl2.confidence}): median{" "}
                      {hl2.medianMin != null ? `+${Math.round(Number(hl2.medianMin))}m` : "N/A"} · p90{" "}
                      {hl2.p90Min != null ? `+${Math.round(Number(hl2.p90Min))}m` : "N/A"}
                      {hl2.onTimeRate != null ? ` · ${Math.round(Number(hl2.onTimeRate) * 100)}% on-time` : ""} (not live)
                      {w2 > 0 && (
                        <span style={{ marginLeft: 8 }} data-testid="blend-leg2">
                          · Blended: {Math.round((1 - w2) * 100)}% live / {Math.round(w2 * 100)}% historical prior
                        </span>
                      )}
                    </div>
                  );
                })()}
              </div>
            </div>

            <div className="dash-grid-2">
              <div className="compact-card">
                <h3>
                  <span>
                    <Bell size={15} color="#f22c66" aria-hidden="true" style={{ verticalAlign: "-2px", marginRight: 6 }} />
                    SNS Alerts Sent ({alerts.length})
                  </span>
                  <span className="badge">
                    Budget: {trip.alertCount ?? alerts.length} / {trip.maxAlertsPerTrip || 6}
                  </span>
                </h3>
                <div className="alert-budget-track" aria-hidden="true">
                  <div
                    className="alert-budget-fill"
                    style={{
                      width: `${Math.min(
                        100,
                        Math.round(((trip.alertCount ?? alerts.length) / (trip.maxAlertsPerTrip || 6)) * 100)
                      )}%`
                    }}
                  />
                </div>
                {alerts.length > 0 ? (
                  <div className="dash-alert-scroll">
                    {alerts.map((a, idx) => (
                      <div key={idx} className="alert-item" style={{ padding: "8px 11px" }}>
                        <strong style={{ fontSize: "0.82rem" }}>
                          {String(a.state).replace("_", " ")} (
                          {a.p != null ? `uncalibrated ${Math.round(Number(a.p) * 100)}%` : "score N/A"})
                        </strong>
                        <div className="muted" style={{ fontSize: "0.75rem" }}>
                          {a.why}
                        </div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="muted" style={{ margin: 0, fontSize: "0.8rem" }}>
                    AWS EventBridge monitors automatically every 5 minutes and sends a formal Gmail advisory if risk escalates.
                  </p>
                )}
              </div>

              <div className="compact-card">
                <h3>
                  <span>Risk Progression Timeline</span>
                  <span className="badge">Confidence: {trip.confidence || "—"}</span>
                </h3>
                <div style={{ width: "100%", height: 170 }} role="img" aria-label="Line chart of uncalibrated connection-risk score over time">
                  <ResponsiveContainer>
                    <AreaChart data={chartData} margin={{ top: 8, right: 10, left: -16, bottom: 0 }}>
                      <CartesianGrid strokeDasharray="3 3" stroke="var(--line)" />
                      <XAxis dataKey="time" fontSize={10} stroke="var(--muted)" />
                      <YAxis domain={[0, 100]} unit="%" fontSize={10} stroke="var(--muted)" />
                      <Tooltip formatter={(v) => [v != null ? `${v}%` : "Unavailable", "Risk score (uncalibrated)"]} />
                      <ReferenceLine y={50} stroke="#f59e0b" strokeDasharray="4 4" />
                      <ReferenceLine y={80} stroke="#f22c66" strokeDasharray="4 4" />
                      <Area
                        type="monotone"
                        dataKey="pct"
                        connectNulls={false}
                        stroke="#f22c66"
                        strokeWidth={2.4}
                        fill="#f22c66"
                        fillOpacity={0.14}
                      />
                    </AreaChart>
                  </ResponsiveContainer>
                </div>
                {dedupeUncertaintyReasons(trip.uncertaintyReasons).length > 0 && (
                  <details style={{ marginTop: 8 }}>
                    <summary className="muted" style={{ cursor: "pointer", fontSize: "0.75rem", fontWeight: 600 }}>
                      Diagnostics &amp; uncertainty notes ({dedupeUncertaintyReasons(trip.uncertaintyReasons).length})
                    </summary>
                    <ul className="muted" style={{ fontSize: "0.73rem", paddingLeft: 16, marginBottom: 0 }}>
                      {dedupeUncertaintyReasons(trip.uncertaintyReasons).map((r, i) => (
                        <li key={i}>{formatUncertaintyReason(r)}</li>
                      ))}
                    </ul>
                  </details>
                )}
              </div>
            </div>
          </section>

          {/* CHAPTER 2: ARTISTIC BACKUP TRAINS WAITING ON PLATFORMS */}
          {(() => {
            const safeBackupIdx = options.length > 0 ? Math.min(selectedBackupIdx, options.length - 1) : 0;
            return (
              <section className="dash-flow-section dash-story-chapter dash-chapter-card">
                <div className="dash-section-head">
                  <div>
                    <span className="dash-section-kicker">CHAPTER 02 · ONWARD DEPARTURE PLATFORMS</span>
                    <h2>Backup Trains Waiting at {activeTrip.transferStn} → {activeTrip.destStn}</h2>
                  </div>
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    {activeRec?.coverageStatus === "UNAVAILABLE" && (
                      <span className="badge neutral">UNAVAILABLE</span>
                    )}
                    {options.length > 0 && (
                      <span className="badge live">{options.length} options for {activeTrip.transferStn} → {activeTrip.destStn}</span>
                    )}
                    <span className="muted" style={{ fontSize: "0.76rem" }}>
                      Click any train on the platform or card below to select · Check live seat availability &amp; fares on IRCTC
                    </span>
                  </div>
                </div>

                <BackupPlatformArt
                  stationCode={activeTrip.transferStn}
                  options={options}
                  selectedIdx={safeBackupIdx}
                  onSelect={setSelectedBackupIdx}
                />

                {options.length > 0 ? (
                  <div className="dash-backup-grid" style={{ marginTop: 18 }}>
                    {options.map((opt, idx) => {
                      const demo = isDemoOption(opt);
                      const ver = formatOptionVerification(opt);
                      const margin = formatMarginBadge(opt);
                      const isSel = idx === safeBackupIdx;
                      return (
                        <div
                          key={`${opt.train}-${opt.depMin ?? 0}-${opt.dayOffset ?? 0}`}
                          className={`dash-backup-card ${isSel ? "is-selected" : ""}`}
                          role="button"
                          tabIndex={0}
                          onClick={() => setSelectedBackupIdx(idx)}
                          onKeyDown={(e) => {
                            if (e.key === "Enter" || e.key === " ") {
                              e.preventDefault();
                              setSelectedBackupIdx(idx);
                            }
                          }}
                        >
                          <div className="dash-backup-top">
                            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                              <span className={`dash-pf-chip ${isSel ? "active" : ""}`}>
                                {idx < 3 ? `PF ${idx + 1}` : `#${idx + 1}`}
                              </span>
                              <span className="dash-backup-time">{opt.depLabel}</span>
                            </div>
                            <span className="badge">
                              Wait ~{opt.waitMin}m
                              {opt.marginOverMctMin != null ? ` (+${Math.round(Number(opt.marginOverMctMin))}m margin)` : ""}
                            </span>
                          </div>
                          <div className="dash-backup-name">
                            {opt.train} · {opt.name}
                          </div>
                          <div className="muted" style={{ fontSize: "0.76rem", marginTop: 3 }}>
                            From {opt.station || activeTrip.transferStn}
                            {opt.estimatedDepartureDate || opt.departureDate
                              ? ` on ${opt.estimatedDepartureDate || opt.departureDate}`
                              : ""}
                            {opt.estimatedArrLabel || opt.arrLabel
                              ? ` · Arr ${opt.estimatedArrLabel || opt.arrLabel}`
                              : ""}
                          </div>
                          <div style={{ display: "flex", gap: 5, flexWrap: "wrap", marginTop: 10 }}>
                            {isSel && <span className="badge live">Selected on Platform</span>}
                            {demo && <span className="badge warn">Demo</span>}
                            <span className={`badge ${ver.tone}`}>{ver.label}</span>
                            {margin && <span className={`badge ${margin.tone}`}>{margin.label}</span>}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                ) : (
                  <div className="compact-card" style={{ marginTop: 14, marginBottom: 0 }}>
                    <p className="muted" style={{ margin: 0, fontSize: "0.84rem" }}>
                      {activeRec?.explanation || "No backup trains found."}
                    </p>
                  </div>
                )}
              </section>
            );
          })()}

          {/* CHAPTER 3: ARTISTIC STATION-TO-LOUNGE PROMENADE (PEOPLE WALKING TO HOTEL & CAFÉ) */}
          <section className={`dash-flow-section dash-story-chapter dash-chapter-card ${stayNeed.recommended ? `stay-card-${stayNeed.tone}` : ""}`}>
            <div className="dash-panel-header" style={{ marginBottom: 14 }}>
              <div>
                <span className="dash-section-kicker">CHAPTER 03 · PLATFORM TO RESTING AREA PROMENADE</span>
                <h2 style={{ margin: "2px 0 0", fontSize: "1.24rem", color: "var(--navy)" }}>
                  Waiting Rooms, Nearby Hotels &amp; Station Dining at {activeTrip.transferStn}
                </h2>
              </div>
              <button
                type="button"
                className="btn btn-outline btn-sm dash-nowrap-btn"
                disabled={hotelsLoading}
                onClick={() => handleLoadHotels(activeTrip.transferStn)}
              >
                <MapPin size={13} aria-hidden="true" /> {hotelsLoading ? "Searching..." : "Find Nearby Hotels"}
              </button>
            </div>

            <StationPromenadeArt stationCode={activeTrip.transferStn} />

            <div className="dash-lounge-body">
              <div className={`dash-wait-callout callout-${stayNeed.tone}`}>
                <strong>
                  {stayNeed.reason === "MISSED_OR_AT_RISK"
                    ? `Missed / High-Risk Connection at ${activeTrip.transferStn}`
                    : stayNeed.reason === "LONG_WAIT"
                      ? `Long Wait (~${Math.floor((stayNeed.waitMin || 90) / 60)}h ${(stayNeed.waitMin || 90) % 60}m) at ${activeTrip.transferStn}`
                      : `Station Waiting Lounge & Dining · ${activeTrip.transferStn}`}
                </strong>
                <span>{stayNeed.message}</span>
              </div>

              {/* Quick 1-click Stay & Dining Pills */}
              <div className="stay-quick-links" style={{ marginTop: 12, marginBottom: 14 }}>
                <a
                  href="https://www.rr.irctc.co.in/home"
                  target="_blank"
                  rel="noopener noreferrer"
                  className="stay-book-pill primary"
                >
                  Book IRCTC Retiring Room
                </a>
                <a
                  href={`https://www.google.com/travel/hotels?q=${encodeURIComponent(
                    `hotels near ${activeTrip.transferStn} railway station`
                  )}`}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="stay-book-pill"
                >
                  Nearby Hotels
                </a>
                <a
                  href={`https://www.google.com/search?q=${encodeURIComponent(
                    `hourly rooms near ${activeTrip.transferStn} railway station`
                  )}`}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="stay-book-pill"
                >
                  Hourly Rooms
                </a>
                <a
                  href={`https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(
                    `restaurants and cafes near ${activeTrip.transferStn} railway station`
                  )}`}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="stay-book-pill dining"
                >
                  Restaurants &amp; Cafes near {activeTrip.transferStn}
                </a>
                <a
                  href="https://www.ecatering.irctc.co.in/"
                  target="_blank"
                  rel="noopener noreferrer"
                  className="stay-book-pill dining"
                >
                  IRCTC eCatering (Order Food)
                </a>
              </div>

              {/* Station Dining & Waiting Highlights */}
              <div className="dash-dining-grid">
                <div className="dash-mini-spot">
                  <div className="dash-spot-tag">DINING · STATION</div>
                  <strong>Food Plaza &amp; Hot Meals at {activeTrip.transferStn}</strong>
                  <span className="muted">24×7 railway food plaza, hot tea/coffee &amp; meals while waiting for your train.</span>
                  <a
                    href={`https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(
                      `best restaurants near ${activeTrip.transferStn} junction`
                    )}`}
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    Explore nearby dining →
                  </a>
                </div>
                <div className="dash-mini-spot">
                  <div className="dash-spot-tag tag-stay">STAY · HOURLY</div>
                  <strong>IRCTC Retiring Rooms &amp; AC Waiting Hall</strong>
                  <span className="muted">Book 3h / 6h / 12h resting rooms right inside {activeTrip.transferStn} using your PNR.</span>
                  <a href="https://www.rr.irctc.co.in/home" target="_blank" rel="noopener noreferrer">
                    Check IRCTC rooms →
                  </a>
                </div>
              </div>

              {hotelsError && (
                <p className="muted" role="alert" style={{ margin: "10px 0 0", fontSize: "0.8rem", color: "var(--critical)" }}>
                  {hotelsError}
                </p>
              )}

              {hotelsData && (
                <div style={{ marginTop: 12 }}>
                  <div className="hotel-disclaimer" role="note">
                    {hotelsData.disclaimer || "Locations only. Live room availability, prices and booking status are not verified."}
                  </div>
                  {hotelsData.status === "OK" && hotelsData.hotels?.length > 0 ? (
                    <div className="dash-hotels-grid">
                      {hotelsData.hotels.map((h) => {
                        const safeUrl = getSafeHttpUrl(h.website);
                        const safeTel = getSafeTelHref(h.phone);
                        const safeBookUrl = getSafeHttpUrl(h.bookingUrl);
                        return (
                          <div key={h.id} className="hotel-item">
                            <div style={{ flex: 1, minWidth: 0 }}>
                              <div style={{ fontWeight: 700, fontSize: "0.82rem", color: "var(--text)" }}>{h.name}</div>
                              <div className="muted" style={{ fontSize: "0.73rem" }}>
                                {String(h.category || "lodging").replace("_", " ")}
                                {h.address ? ` · ${h.address}` : ""}
                                {h.lat != null && h.lon != null
                                  ? ` · ${Number(h.lat).toFixed(4)}, ${Number(h.lon).toFixed(4)}`
                                  : ""}
                              </div>
                              <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center", marginTop: 4 }}>
                                {safeUrl && (
                                  <a href={safeUrl} target="_blank" rel="noopener noreferrer" style={{ fontSize: "0.73rem", color: "var(--link)" }}>
                                    Website
                                  </a>
                                )}
                                {safeTel && (
                                  <a href={safeTel} style={{ fontSize: "0.73rem", color: "var(--link)" }}>
                                    {h.phone}
                                  </a>
                                )}
                                {safeBookUrl && (
                                  <a href={safeBookUrl} target="_blank" rel="noopener noreferrer" style={{ fontSize: "0.73rem", fontWeight: 700, color: "var(--safe)" }}>
                                    Book Room →
                                  </a>
                                )}
                              </div>
                            </div>
                            <span className="badge">{h.distanceM} m</span>
                          </div>
                        );
                      })}
                    </div>
                  ) : Array.isArray(hotelsData.waitingRooms) && hotelsData.waitingRooms.length > 0 ? (
                    <div className="dash-hotels-grid">
                      {hotelsData.waitingRooms.map((w) => {
                        const safeBookUrl = getSafeHttpUrl(w.bookingUrl);
                        return (
                          <div key={w.id} className="hotel-item">
                            <div style={{ flex: 1, minWidth: 0 }}>
                              <div style={{ fontWeight: 700, fontSize: "0.82rem", color: "var(--text)" }}>
                                {w.name}
                                {w.hourly && <span className="hourly-tag">Hourly</span>}
                              </div>
                              <div className="muted" style={{ fontSize: "0.73rem" }}>
                                {String(w.category || "waiting_room").replace("_", " ")}
                                {w.address ? ` · ${w.address}` : ""}
                              </div>
                              {safeBookUrl && (
                                <a href={safeBookUrl} target="_blank" rel="noopener noreferrer" style={{ fontSize: "0.73rem", fontWeight: 700, color: "var(--safe)" }}>
                                  Book Room →
                                </a>
                              )}
                            </div>
                            <span className="badge">{w.distanceM} m</span>
                          </div>
                        );
                      })}
                    </div>
                  ) : (
                    <p className="muted" style={{ margin: "6px 0 0", fontSize: "0.8rem" }}>
                      {hotelsData.status === "COORDINATES_UNAVAILABLE"
                        ? "Station coordinates are unavailable for this station."
                        : hotelsData.status === "UNAVAILABLE"
                          ? "OpenStreetMap Overpass lookup is temporarily unavailable."
                          : "No nearby lodging locations were found within the search radius."}
                    </p>
                  )}
                  <div className="muted" style={{ fontSize: "0.68rem", marginTop: 6 }}>
                    {hotelsData.attribution || "© OpenStreetMap contributors"}
                  </div>
                </div>
              )}
            </div>
          </section>

          {/* CHAPTER 4: DYNAMIC CONVERSATIONAL "ASK FOG MODE" CHATBOT WITH ART */}
          <section className="dash-flow-section dash-story-chapter">
            <div className="dash-art-panel dash-qa-panel">
              <div className="dash-art-visual">
                <ConciergeArt />
                <div className="dash-chat-status-card">
                  <div className="dash-chat-online">
                    <span className="dash-chat-dot" aria-hidden="true" />
                    <strong>Live Journey Assistant</strong>
                  </div>
                  <span className="muted" style={{ fontSize: "0.75rem", lineHeight: 1.4 }}>
                    Connected to live delays for Train {activeTrip.leg1?.train} &amp; {activeTrip.leg2?.train}, Open-Meteo corridor fog, 555k historical priors, and {options.length} backup train{options.length === 1 ? "" : "s"}.
                  </span>
                </div>
              </div>

              <div className="dash-art-content">
                <div className="dash-panel-header" style={{ marginBottom: 8 }}>
                  <div>
                    <span className="dash-section-kicker">CHAPTER 04 · INTERACTIVE JOURNEY CHATBOT</span>
                    <h2 style={{ margin: "2px 0 0", fontSize: "1.26rem", color: "var(--navy)" }}>
                      <MessageSquare size={18} color="#f22c66" style={{ verticalAlign: "-3px", marginRight: 7 }} />
                      Ask Fog Mode
                    </h2>
                  </div>
                  {chatMessages.length > 0 && (
                    <button
                      type="button"
                      className="btn btn-outline btn-sm dash-nowrap-btn"
                      onClick={() => {
                        setChatMessages([]);
                        setExplanation(null);
                      }}
                    >
                      New Chat
                    </button>
                  )}
                </div>

                {/* Live Scrollable Chat Transcript */}
                <div className="dash-chat-window" ref={chatBodyRef} role="log" aria-live="polite" aria-label="Fog Mode conversation">
                  {/* Dynamic Journey Greeting Bubble */}
                  <div className="chat-msg chat-msg-bot">
                    <div className="chat-avatar" aria-hidden="true">FM</div>
                    <div className="chat-bubble chat-bubble-bot">
                      <div className="chat-bubble-meta">
                        <strong>Fog Mode Concierge</strong>
                        <span>Live · {activeTrip.transferStn}</span>
                      </div>
                      <p style={{ margin: 0 }}>
                        Hi! I&apos;m watching <strong>Train {activeTrip.leg1?.train} → {activeTrip.transferStn} → Train {activeTrip.leg2?.train}</strong>{" "}
                        (current status: <strong>{String(activeTrip.state || "MONITORING").replace("_", " ")}</strong>). Ask me anything in your own words — about catching Train 2, corridor fog, platform changes, backup trains, hotels, food, or Gmail alerts!
                      </p>
                    </div>
                  </div>

                  {chatMessages.map((msg) => (
                    <div
                      key={msg.id}
                      className={`chat-msg ${msg.role === "user" ? "chat-msg-user" : "chat-msg-bot"}`}
                    >
                      {msg.role === "assistant" && (
                        <div className="chat-avatar" aria-hidden="true">FM</div>
                      )}
                      <div
                        className={`chat-bubble ${
                          msg.role === "user"
                            ? "chat-bubble-user"
                            : msg.isError
                              ? "chat-bubble-bot chat-bubble-error"
                              : "chat-bubble-bot"
                        }`}
                      >
                        <div className="chat-bubble-meta">
                          <strong>{msg.role === "user" ? "You" : "Fog Mode"}</strong>
                          <span>{msg.ts}</span>
                        </div>
                        <div style={{ lineHeight: 1.5 }}>{msg.text}</div>
                        {msg.role === "assistant" && Array.isArray(msg.facts) && msg.facts.length > 0 && (
                          <details className="chat-facts-box">
                            <summary>Grounded live telemetry ({msg.facts.length} facts)</summary>
                            <ul>
                              {msg.facts.map((f, fi) => (
                                <li key={fi}>{f}</li>
                              ))}
                            </ul>
                          </details>
                        )}
                      </div>
                    </div>
                  ))}

                  {explaining && (
                    <div className="chat-msg chat-msg-bot">
                      <div className="chat-avatar" aria-hidden="true">FM</div>
                      <div className="chat-bubble chat-bubble-bot chat-typing">
                        <span className="typing-dot" />
                        <span className="typing-dot" />
                        <span className="typing-dot" />
                        <span className="muted" style={{ fontSize: "0.74rem", marginLeft: 4 }}>
                          Checking live trains &amp; corridor fog...
                        </span>
                      </div>
                    </div>
                  )}
                </div>

                {/* Dynamic Context-Aware Suggestion Chips */}
                <div className="chips" style={{ marginTop: 12, marginBottom: 10 }}>
                  {getChatSuggestions().map((q) => (
                    <button key={q} type="button" className="chip" onClick={() => handleExplain(q)} disabled={explaining}>
                      {q}
                    </button>
                  ))}
                </div>

                {/* Floating Chat Input Bar */}
                <form
                  className="dash-qa-pill"
                  onSubmit={(e) => {
                    e.preventDefault();
                    handleExplain();
                  }}
                >
                  <input
                    aria-label="Ask Fog Mode a question"
                    placeholder="Type any question — e.g. Will I catch my train? How is fog? Where to eat?"
                    value={question}
                    onChange={(e) => setQuestion(e.target.value)}
                  />
                  <button
                    type="submit"
                    className="btn btn-primary btn-sm"
                    disabled={explaining || !question.trim()}
                  >
                    {explaining ? "Thinking..." : "Send"}
                  </button>
                </form>
              </div>
            </div>
          </section>
        </main>
      )}
    </div>
  );
}
