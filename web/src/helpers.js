/**
 * Pure passenger-facing formatting, validation, and explanation helpers.
 * Zero DOM/React dependencies so this module can be unit-tested directly with `node --test`.
 */

const HTML_ESCAPE_MAP = {
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;"
};

export function escapeHtml(value) {
  if (value === null || value === undefined) return "";
  return String(value).replace(/[&<>"']/g, (ch) => HTML_ESCAPE_MAP[ch]);
}

export function formatPlatformChangeKind(kind) {
  const k = String(kind || "").toLowerCase();
  if (k === "observed") return "Live observation";
  if (k === "estimated") return "Estimated — verify on station board";
  if (k === "simulated") return "Simulated";
  return "Unverified";
}

export function getTransferPlatformChanges(platformChanges, transferIndex = 0) {
  const list = Array.isArray(platformChanges) ? platformChanges : [];
  const idx = Number.isInteger(transferIndex) && transferIndex > 0 ? transferIndex : 0;
  const arrKey = idx === 0 ? "leg1" : `leg${idx + 1}_arr_t${idx}`;
  const depKey = `leg${idx + 2}`;
  const latestFor = (key) => {
    for (let i = list.length - 1; i >= 0; i -= 1) {
      if (list[i]?.leg === key) return list[i];
    }
    return null;
  };
  return { arriving: latestFor(arrKey), departing: latestFor(depKey) };
}

export function getSafeHttpUrl(raw) {
  if (!raw || typeof raw !== "string") return null;
  const s = raw.trim();
  try {
    const u = new URL(s);
    if (u.protocol === "http:" || u.protocol === "https:") return u.href;
    return null;
  } catch {
    return null;
  }
}

export function getSafeTelHref(raw) {
  if (!raw || typeof raw !== "string") return null;
  const cleaned = raw.replace(/[^0-9+]/g, "");
  return cleaned.length >= 6 ? `tel:${cleaned}` : null;
}

/**
 * Classify overall data provenance/freshness into LIVE, STALE, SIMULATED, or UNAVAILABLE.
 */
export function classifyDataFreshness(trip, activeTrip = null) {
  const t = trip || {};
  const at = activeTrip || t;
  const prov = String(t.provider || "sim").trim().toLowerCase();
  const providerLabel = prov === "railradar" ? "RailRadar" : prov === "http" ? "HTTP Feed" : "Demo Simulator";
  const lastUpdatedRaw =
    at?.leg1LiveMeta?.last_updated_at ||
    at?.leg2LiveMeta?.last_updated_at ||
    t?.leg1LiveMeta?.last_updated_at ||
    t?.evaluatedAt ||
    t?.updatedAt ||
    null;
  const lastUpdated = fmtCachedTime(lastUpdatedRaw);

  if (prov === "sim" || t.dataSource === "simulated") {
    return { code: "SIMULATED", label: "SIMULATED — not live", tone: "warn", providerLabel, lastUpdated };
  }
  const d1 = String(at?.leg1DataStatus || t?.leg1DataStatus || "").toUpperCase();
  const d2 = String(at?.leg2DataStatus || t?.leg2DataStatus || "").toUpperCase();
  const stale = at?.staleMin != null ? Number(at.staleMin) : t?.staleMin != null ? Number(t.staleMin) : null;
  const state = String(at?.state || t?.state || "").toUpperCase();

  if (state === "UNKNOWN" && (at?.mu == null || d1 === "MISSING" || d1 === "UNAVAILABLE")) {
    return { code: "UNAVAILABLE", label: "UNAVAILABLE", tone: "neutral", providerLabel, lastUpdated };
  }
  if (d1 === "STALE" || d2 === "STALE" || (stale !== null && Number.isFinite(stale) && stale >= 45)) {
    return { code: "STALE", label: "STALE", tone: "warn", providerLabel, lastUpdated };
  }
  if (at?.mu == null && state !== "DISRUPTED") {
    return { code: "UNAVAILABLE", label: "UNAVAILABLE", tone: "neutral", providerLabel, lastUpdated };
  }
  return { code: "LIVE", label: `LIVE · ${providerLabel}`, tone: "live", providerLabel, lastUpdated };
}

export const PROFILE_MULTIPLIERS = {
  easy: 0.75,
  normal: 1.0,
  slow: 1.5
};

export const STATE_META = {
  SAFE: {
    label: "Safe",
    summary: "Both trains have fresh, confirmed status and your planned buffer looks comfortable.",
    action: "No action needed right now. Continue checking updates closer to arrival.",
    tone: "safe"
  },
  WATCH: {
    label: "Watch",
    summary: "Your connection is still reachable, but developing delay or fog reduces your spare time.",
    action: "Keep an eye on updates and glance at backup departures below just in case.",
    tone: "watch"
  },
  AT_RISK: {
    label: "At Risk",
    summary: "Estimated delay is eroding your planned transfer buffer.",
    action: "Review candidate backup trains below and confirm live status officially before deciding.",
    tone: "warn"
  },
  CRITICAL: {
    label: "Critical",
    summary: "Estimated delay exceeds or nearly exceeds your planned transfer buffer.",
    action: "Prepare to rebook onto an alternate service and verify live status on official railway channels.",
    tone: "danger"
  },
  DISRUPTED: {
    label: "Disrupted",
    summary: "A cancellation or short-termination affects this journey.",
    action: "This is an operational disruption rather than an ordinary delay. Verify rebooking officially.",
    tone: "danger"
  },
  UNKNOWN: {
    label: "Unknown",
    summary: "Required train status or delay information is missing, unknown, or inconsistent.",
    action: "Do not assume this connection is safe. Verify live running status on official railway channels.",
    tone: "neutral"
  }
};

export function fmtClock(simMin) {
  if (simMin == null || simMin === "") return "N/A";
  const m = Number(simMin);
  if (!Number.isFinite(m)) return "N/A";
  // Round total minutes first so values like 179.9 format as 13:00 instead of 12:60.
  const total = Math.round(10 * 60 + m);
  const wrapped = ((total % 1440) + 1440) % 1440;
  const hh = Math.floor(wrapped / 60);
  const mm = wrapped % 60;
  return `${String(hh).padStart(2, "0")}:${String(mm).padStart(2, "0")}`;
}

export function fmtCachedTime(iso) {
  if (!iso) return null;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return null;
  try {
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  } catch {
    return d.toISOString().slice(11, 16);
  }
}

export function fmtMinutes(val, suffix = "min") {
  if (val == null || val === "") return "Unavailable";
  const n = Number(val);
  if (!Number.isFinite(n)) return "Unavailable";
  return `${Math.round(n)} ${suffix}`;
}

export function parseHhmm(val) {
  if (typeof val !== "string") return null;
  const match = /^(\d{1,2}):(\d{2})$/.exec(val.trim());
  if (!match) return null;
  const hh = Number(match[1]);
  const mm = Number(match[2]);
  if (hh < 0 || hh > 23 || mm < 0 || mm > 59) return null;
  return hh * 60 + mm;
}

export function computeJourneyGap(schedArr, schedDep, baseMctMin = 20, profile = "normal") {
  const arr = parseHhmm(schedArr);
  const dep = parseHhmm(schedDep);
  if (arr == null || dep == null) {
    return { valid: false, gapMin: null, mctMin: null, bufferMin: null, crossesMidnight: false };
  }
  const rawGap = dep - arr;
  const crossesMidnight = rawGap <= 0;
  const gapMin = crossesMidnight ? rawGap + 1440 : rawGap;
  const mult = PROFILE_MULTIPLIERS[String(profile || "normal").toLowerCase()] ?? 1.0;
  const base = Number.isFinite(Number(baseMctMin)) && Number(baseMctMin) >= 0 ? Number(baseMctMin) : 20;
  const mctMin = Math.round(base * mult * 10) / 10;
  const bufferMin = Math.round((gapMin - mctMin) * 10) / 10;
  return {
    valid: gapMin > 0 && gapMin <= 720,
    gapMin,
    mctMin,
    bufferMin,
    crossesMidnight
  };
}

export function validateJourneyForm(form, stations = {}) {
  const errors = {};
  const warnings = [];
  const f = form || {};
  const leg1 = String(f.leg1Train || "").trim();
  const leg2 = String(f.leg2Train || "").trim();
  const transferStn = String(f.transferStn || "").trim().toUpperCase();
  const destStn = String(f.destStn || "").trim().toUpperCase();
  const email = String(f.email || "").trim();

  if (!leg1) errors.leg1Train = "Enter your first (feeder) train number.";
  if (!leg2) errors.leg2Train = "Enter your second (connecting) train number.";
  if (transferStn && destStn && transferStn === destStn) {
    errors.destStn = "Destination station must be different from the interchange station.";
  }
  if (email && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
    errors.email = "Enter a valid email address or leave this blank.";
  }

  const baseMct = stations?.[transferStn]?.mctMin ?? 20;
  const gap = computeJourneyGap(f.schedArr, f.schedDep, baseMct, f.profile);
  if (parseHhmm(f.schedArr) == null) errors.schedArr = "Enter a valid arrival time.";
  if (parseHhmm(f.schedDep) == null) errors.schedDep = "Enter a valid departure time.";
  if (gap.gapMin != null && !gap.valid) {
    errors.schedDep = "Leg 2 departure must be within 12 hours after Leg 1 arrival (including overnight).";
  }

  if (leg1 && leg2 && leg1.toUpperCase() === leg2.toUpperCase()) {
    warnings.push("Both legs have the same train number — confirm this is a two-train transfer.");
  }
  if (gap.valid && gap.crossesMidnight) {
    warnings.push("Overnight transfer: Leg 2 is scheduled for the next calendar day.");
  }
  if (gap.valid && gap.bufferMin != null && gap.bufferMin < 0) {
    warnings.push(
      `Scheduled gap (${gap.gapMin} min) is shorter than the estimated platform-change time (${gap.mctMin} min).`
    );
  }

  return { errors, warnings, gap };
}

const UNCERTAINTY_LABELS = {
  leg1_data_missing: "First train delay data is currently missing.",
  leg2_data_missing: "Connecting train delay data is missing; risk is evaluated assuming scheduled departure.",
  leg1_status_unknown: "First train operational status is unknown — verify live status officially.",
  leg2_status_unknown: "Connecting train operational status is unknown — verify live status officially.",
  leg1_stale: "First train updates are stale (45+ min old).",
  leg2_stale: "Connecting train updates are stale (45+ min old).",
  leg1_stale_past_scheduled_arrival: "First train feed has been silent past its scheduled arrival time.",
  leg2_stale_past_scheduled_departure: "Connecting train feed has been silent past its scheduled departure time.",
  leg1_run_left_missing: "First train remaining running time is unavailable.",
  leg2_run_left_missing: "Connecting train remaining running time is unavailable.",
  leg1_stale_uncertainty_capped: "First train staleness uncertainty is capped at 6 hours.",
  leg2_stale_uncertainty_capped: "Connecting train staleness uncertainty is capped at 6 hours.",
  leg1_clock_skew: "First train report timestamp is ahead of the evaluation clock (clock skew).",
  leg2_clock_skew: "Connecting train report timestamp is ahead of the evaluation clock (clock skew).",
  leg1_out_of_order_reports: "An older first-train report arrived late; optimistic recovery is suppressed.",
  leg2_out_of_order_reports: "An older connecting-train report arrived late; optimistic recovery is suppressed.",
  leg1_contradictory_duplicate_reports: "Conflicting first-train reports arrived for the same timestamp; conservative delay used.",
  leg2_contradictory_duplicate_reports: "Conflicting connecting-train reports arrived for the same timestamp; conservative delay used.",
  leg1_status_conflict_reports: "First train had conflicting operational statuses at the same timestamp.",
  leg2_status_conflict_reports: "Connecting train had conflicting operational statuses at the same timestamp.",
  leg1_implausible_delay_jump: "First train showed an unusually sharp delay jump; trend estimate is suppressed.",
  leg2_implausible_delay_jump: "Connecting train showed an unusually sharp delay jump; trend estimate is suppressed.",
  leg1_contradictory_reports: "First train reports are inconsistent; recovery to SAFE is temporarily blocked.",
  leg2_contradictory_reports: "Connecting train reports are inconsistent; recovery to SAFE is temporarily blocked.",
  leg1_oscillating_reports: "First train delay is swinging up and down; trend estimate is suppressed until consistent.",
  leg2_oscillating_reports: "Connecting train delay is swinging up and down; trend estimate is suppressed until consistent.",
  leg1_recovery_decayed_by_staleness: "First train recovery credit was reduced because updates are aging.",
  leg2_recovery_decayed_by_staleness: "Connecting train recovery credit was reduced because updates are aging.",
  leg1_disruption_report_stale: "First train disruption report is stale; confirm current status officially.",
  leg2_disruption_report_stale: "Connecting train disruption report is stale; confirm current status officially.",
  weather_coverage_partial: "Live corridor weather coverage is incomplete for the first train.",
  weather_forecast_unavailable: "Live weather forecast is unavailable; using configured fallback preset.",
  leg2_weather_coverage_partial: "Live route weather coverage is incomplete for the connecting train.",
  leg2_weather_forecast_unavailable: "Live weather forecast is unavailable for the connecting train; using fallback preset.",
  invalid_correlation_fallback: "Stored delay correlation was invalid; defaulted to unverified independence (0).",
  invalid_clock_time: "Evaluation clock was invalid; score withheld conservatively."
};

export function formatUncertaintyReason(code) {
  if (!code) return "";
  return UNCERTAINTY_LABELS[code] || String(code).replace(/_/g, " ");
}

export function dedupeUncertaintyReasons(reasons) {
  const list = Array.from(new Set((reasons || []).filter(Boolean)));
  const set = new Set(list);
  return list.filter((code) => {
    for (const prefix of ["leg1", "leg2"]) {
      if (
        code === `${prefix}_contradictory_reports` &&
        (set.has(`${prefix}_contradictory_duplicate_reports`) ||
          set.has(`${prefix}_implausible_delay_jump`) ||
          set.has(`${prefix}_status_conflict_reports`))
      ) {
        return false;
      }
    }
    return true;
  });
}

export function formatDisruptionReason(reason) {
  const map = {
    leg1_cancelled: "First train cancelled",
    leg2_cancelled: "Connecting train cancelled",
    both_trains_cancelled: "Both trains cancelled",
    leg1_short_terminated: "First train short-terminated before transfer station",
    leg2_short_terminated: "Connecting train short-terminated",
    both_trains_short_terminated: "Both trains short-terminated",
    leg1_cancelled_and_leg2_short_terminated: "First train cancelled and connecting train short-terminated",
    leg1_short_terminated_and_leg2_cancelled: "First train short-terminated and connecting train cancelled"
  };
  if (!reason) return "Check official live status";
  return map[reason] || String(reason).replace(/_/g, " ");
}

export function formatTrainDataStatus(opStatus, dataStatus) {
  const op = String(opStatus || "").toUpperCase();
  const ds = String(dataStatus || "").toUpperCase();
  if (op === "CANCELLED") return { label: "Cancelled", tone: "danger" };
  if (op === "SHORT_TERMINATED" || ds === "DISRUPTED") return { label: "Short-terminated / Disrupted", tone: "danger" };
  if (ds === "UNKNOWN_STATUS" || op === "UNKNOWN") return { label: "Status unknown", tone: "warn" };
  if (ds === "MISSING") return { label: "Data missing", tone: "warn" };
  if (ds === "STALE") return { label: "Stale update", tone: "warn" };
  if (ds === "CONFIRMED_ON_TIME") return { label: "Confirmed on time", tone: "safe" };
  if (ds === "CONFIRMED_DELAYED") return { label: "Confirmed delayed", tone: "neutral" };
  return { label: "Unverified", tone: "neutral" };
}

export function formatConnectingDelay(trip) {
  const t = trip || {};
  if (t.leg2DataStatus === "DISRUPTED" || t.leg2Status === "CANCELLED") {
    return { text: "Disrupted", muted: true, tone: "danger" };
  }
  if (t.muConn == null || !Number.isFinite(Number(t.muConn))) {
    return {
      text: t.leg2DataStatus === "UNKNOWN_STATUS" ? "Status unknown" : "Unavailable",
      muted: true
    };
  }
  const rounded = Math.round(Number(t.muConn));
  if (t.leg2DataStatus === "STALE") {
    return { text: `Stale (${rounded >= 0 ? "+" : ""}${rounded}m last report)`, muted: true };
  }
  // Strictly gate "Confirmed on schedule (0m)" on CONFIRMED_ON_TIME (Milestone 2.1 invariant).
  if (t.leg2DataStatus === "CONFIRMED_ON_TIME" && rounded === 0) {
    return { text: "Confirmed on schedule (0m)", muted: false };
  }
  if (rounded < 0) return { text: `Early (${rounded}m)`, muted: false };
  if (rounded > 0) return { text: `+${rounded} min`, muted: false };
  return { text: "On schedule (unverified)", muted: true };
}

export function formatMarginBadge(opt) {
  const status = String(opt?.marginStatus || "").toUpperCase();
  if (!status) return null;
  if (status === "INSUFFICIENT") return { label: "Insufficient margin", tone: "danger" };
  if (status === "TIGHT") return { label: "Tight margin", tone: "warn" };
  if (status === "COMFORTABLE") return { label: "Comfortable margin", tone: "neutral" };
  return { label: status.toLowerCase(), tone: "neutral" };
}

export function formatOptionVerification(opt) {
  if (!opt) return { label: "Unverified status", tone: "warn" };
  if (opt.statusClockSkew) return { label: "Clock-skewed / unverified", tone: "warn" };
  if (opt.statusVerified) return { label: "Status verified", tone: "safe" };
  if (opt.statusStale) return { label: "Status stale", tone: "warn" };
  return { label: "Unverified status", tone: "warn" };
}

export function formatRouteBasis(basis) {
  const map = {
    origin_at_transfer: "Originates at transfer station (station-level forecast)",
    explicit_route: "Evaluated along supplied train route",
    explicit_route_missing_transfer: "Supplied route did not include transfer station",
    demo_corridor_approximation: "Demo corridor approximation (not verified train route)",
    demo_corridor_inbound: "Demo inbound corridor (up to 3 stations)",
    transfer_station_only: "Transfer station only",
    transfer_station_only_unknown_origin: "Inbound route unavailable — transfer station only",
    transfer_station_only_unmapped_origin: "Origin outside mapped stations — transfer station only"
  };
  return map[basis] || "Route coverage unspecified";
}

export function formatRhoSource(source) {
  const map = {
    default_independent_unverified: "Default independent (unverified)",
    caller_supplied: "Caller-supplied (uncalibrated)",
    ignored_conditional_leg2: "Ignored (connecting train data missing)"
  };
  return map[source] || "Default independent (unverified)";
}

export function formatFogParamSource(source) {
  if (source === "visibility_interpolated") return "Continuous visibility interpolation (uncalibrated)";
  return "Discrete fog preset (uncalibrated)";
}

export function isSimulatedTrip(trip) {
  if (!trip) return true;
  if (String(trip.provider || "").toLowerCase() === "sim") return true;
  if (String(trip.dataKind || "").toLowerCase() === "simulated") return true;
  if (String(trip.dataSource || "").toLowerCase() === "simulator") return true;
  return !trip.provider;
}

export function isDemoOption(opt) {
  if (!opt) return true;
  if (opt.isDemoData != null) return Boolean(opt.isDemoData);
  if (opt.isDemo != null) return Boolean(opt.isDemo);
  if (String(opt.kind || "").toLowerCase().includes("demo")) return true;
  return false;
}

/**
 * Determine whether waiting rooms / nearby hotels at the interchange should be
 * proactively recommended for either:
 *   Case 1 (MISSED_OR_AT_RISK): missed connection, disrupted, or high risk of missing Train 2.
 *   Case 2 (LONG_WAIT): Train 1 arrives early / on time while Train 2 is very late (long wait).
 */
export function evaluateStayNeed(trip) {
  if (!trip) {
    return { recommended: false, reason: null, waitMin: null, title: "", message: "", tone: "neutral" };
  }
  const stn = trip.transferStn || "Interchange";
  const state = String(trip.state || "").toUpperCase();
  if (trip.mu == null && state === "UNKNOWN") {
    return {
      recommended: false,
      reason: null,
      waitMin: null,
      tone: "neutral",
      title: `Waiting Rooms & Nearby Hotels (${stn})`,
      message: "Waiting-room and hotel suggestions will update once live train delay data is available."
    };
  }
  const gap = Number(trip.gapMin ?? 0);
  const mct = Number(trip.mctMin ?? 20);
  const mu1 = Number.isFinite(Number(trip.mu)) ? Number(trip.mu) : 0;
  const mu2 = trip.muConn != null && Number.isFinite(Number(trip.muConn)) ? Number(trip.muConn) : 0;
  const effectiveWaitMin = Math.round(gap + mu2 - mu1);
  const effectiveMarginMin = effectiveWaitMin - mct;

  if (
    state === "CRITICAL" ||
    state === "AT_RISK" ||
    state === "DISRUPTED" ||
    trip.disrupted ||
    effectiveMarginMin < 0
  ) {
    return {
      recommended: true,
      reason: "MISSED_OR_AT_RISK",
      waitMin: effectiveWaitMin,
      tone: "danger",
      title: `Missed / High-Risk Connection — Waiting Rooms & Hotels (${stn})`,
      message:
        effectiveMarginMin < 0
          ? `Train ${trip.leg1?.train || "1"} is projected to arrive after Train ${trip.leg2?.train || "2"} departs. Book an IRCTC Retiring Room or nearby hotel at ${stn} while waiting for a backup train.`
          : `Connection risk at ${stn} is ${state.replace("_", " ").toLowerCase()}. Keep IRCTC Retiring Rooms & nearby hotels ready in case you miss Train ${trip.leg2?.train || "2"}.`
    };
  }

  if (effectiveWaitMin >= 90 || (mu2 >= 60 && effectiveWaitMin >= 75)) {
    const hrs = Math.floor(effectiveWaitMin / 60);
    const mins = effectiveWaitMin % 60;
    const waitText = hrs > 0 ? `${hrs}h ${mins}m` : `${mins}m`;
    return {
      recommended: true,
      reason: "LONG_WAIT",
      waitMin: effectiveWaitMin,
      tone: "warn",
      title: `Long Wait (~${waitText}) — Book Waiting Room or Hotel (${stn})`,
      message:
        mu2 >= 30
          ? `Train ${trip.leg1?.train || "1"} reaches ${stn} early while Train ${trip.leg2?.train || "2"} is ~+${Math.round(mu2)}m late. You have ~${waitText} to wait — ideal for an IRCTC Retiring Room or hourly hotel.`
          : `You have a ~${waitText} layover at ${stn} before Train ${trip.leg2?.train || "2"} departs. Book an IRCTC Retiring Room or hourly hotel to rest comfortably.`
    };
  }

  return {
    recommended: false,
    reason: null,
    waitMin: effectiveWaitMin,
    tone: "neutral",
    title: `Waiting Rooms & Nearby Hotels (${stn})`,
    message: "Available if you miss Train 2 or have a long wait at the interchange."
  };
}
