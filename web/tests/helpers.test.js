import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  STATE_META,
  computeJourneyGap,
  dedupeUncertaintyReasons,
  escapeHtml,
  evaluateStayNeed,
  fmtCachedTime,
  fmtClock,
  fmtMinutes,
  formatConnectingDelay,
  formatDisruptionReason,
  formatFogParamSource,
  formatMarginBadge,
  formatOptionVerification,
  formatPlatformChangeKind,
  formatRhoSource,
  formatRouteBasis,
  formatTrainDataStatus,
  formatUncertaintyReason,
  getSafeHttpUrl,
  getTransferPlatformChanges,
  isDemoOption,
  isSimulatedTrip,
  validateJourneyForm
} from "../src/helpers.js";

describe("escapeHtml", () => {
  it("escapes HTML metacharacters and handles null/undefined safely", () => {
    assert.equal(escapeHtml('<img src=x onerror="alert(1)">'), "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;");
    assert.equal(escapeHtml("A & B 'C'"), "A &amp; B &#39;C&#39;");
    assert.equal(escapeHtml(null), "");
    assert.equal(escapeHtml(undefined), "");
    assert.equal(escapeHtml("CNB"), "CNB");
  });
});

describe("Phase 6C helpers (formatPlatformChangeKind & getSafeHttpUrl)", () => {
  it("formats platform change provenance clearly and restricts URLs to http/https", () => {
    assert.equal(formatPlatformChangeKind("observed"), "Live observation");
    assert.match(formatPlatformChangeKind("estimated"), /Estimated/i);
    assert.equal(formatPlatformChangeKind("simulated"), "Simulated");
    assert.equal(formatPlatformChangeKind(null), "Unverified");

    assert.equal(getSafeHttpUrl("https://example.com/hotel"), "https://example.com/hotel");
    assert.equal(getSafeHttpUrl("http://example.com"), "http://example.com/");
    assert.equal(getSafeHttpUrl("javascript:alert(1)"), null);
    assert.equal(getSafeHttpUrl("data:text/html,<script>"), null);
    assert.equal(getSafeHttpUrl("not a url"), null);
    assert.equal(getSafeHttpUrl(null), null);
  });

  it("maps 3-leg arrival and departure platform changes without leaking prior station departures", () => {
    const changes = [
      { leg: "leg1", station: "CNB", from: "1", to: "4", kind: "observed" },
      { leg: "leg2", station: "CNB", from: "2", to: "3", kind: "observed" },
      { leg: "leg2_arr_t1", station: "PRYJ", from: "5", to: "6", kind: "estimated" },
      { leg: "leg3", station: "PRYJ", from: "8", to: "9", kind: "observed" },
      { leg: "leg2_arr_t1", station: "PRYJ", from: "6", to: "7", kind: "observed" }
    ];

    // Transfer 0 (CNB): leg1 arriving, leg2 departing
    const t0 = getTransferPlatformChanges(changes, 0);
    assert.equal(t0.arriving?.leg, "leg1");
    assert.equal(t0.arriving?.to, "4");
    assert.equal(t0.departing?.leg, "leg2");
    assert.equal(t0.departing?.to, "3");

    // Transfer 1 (PRYJ): latest leg2_arr_t1 arriving (NOT CNB's leg2!), leg3 departing
    const t1 = getTransferPlatformChanges(changes, 1);
    assert.equal(t1.arriving?.leg, "leg2_arr_t1");
    assert.equal(t1.arriving?.station, "PRYJ");
    assert.equal(t1.arriving?.to, "7");
    assert.equal(t1.departing?.leg, "leg3");
    assert.equal(t1.departing?.to, "9");

    // When only CNB leg2 departure changed, Transfer 1 arriving stays null (no leakage!)
    const onlyCnb = getTransferPlatformChanges([{ leg: "leg2", station: "CNB", from: "2", to: "3" }], 1);
    assert.equal(onlyCnb.arriving, null);
    assert.equal(onlyCnb.departing, null);
  });
});

describe("fmtClock", () => {
  it("formats minutes from 10:00 demo origin and avoids :60 rollover bug", () => {
    assert.equal(fmtClock(0), "10:00");
    assert.equal(fmtClock(60), "11:00");
    assert.equal(fmtClock(179.9), "13:00");
    assert.equal(fmtClock(1440), "10:00");
    assert.equal(fmtClock(-15), "09:45");
    assert.equal(fmtClock(null), "N/A");
    assert.equal(fmtClock(Number.NaN), "N/A");
  });
});

describe("fmtCachedTime & fmtMinutes", () => {
  it("handles null, invalid, and numeric values safely without turning null into zero", () => {
    assert.equal(fmtCachedTime(null), null);
    assert.equal(fmtCachedTime("not-a-date"), null);
    assert.ok(typeof fmtCachedTime("2026-12-17T10:30:00Z") === "string");
    assert.equal(fmtMinutes(null), "Unavailable");
    assert.equal(fmtMinutes(undefined), "Unavailable");
    assert.equal(fmtMinutes(0), "0 min");
    assert.equal(fmtMinutes(12.6, "min old"), "13 min old");
  });
});

describe("computeJourneyGap & validateJourneyForm", () => {
  const stations = { CNB: { mctMin: 20 }, PRYJ: { mctMin: 20 } };

  it("handles same-day and cross-midnight journeys and rejects gaps > 12h", () => {
    const same = computeJourneyGap("14:00", "14:45", 20, "normal");
    assert.equal(same.valid, true);
    assert.equal(same.crossesMidnight, false);
    assert.equal(same.gapMin, 45);
    assert.equal(same.bufferMin, 25);

    const mid = computeJourneyGap("23:30", "00:15", 20, "slow");
    assert.equal(mid.valid, true);
    assert.equal(mid.crossesMidnight, true);
    assert.equal(mid.gapMin, 45);
    assert.equal(mid.mctMin, 30);
    assert.equal(mid.bufferMin, 15);

    const longGap = computeJourneyGap("08:00", "21:00", 20, "normal");
    assert.equal(longGap.valid, false);
    assert.equal(longGap.gapMin, 780);
  });

  it("validates whitespace train numbers, same station, invalid email, and warnings", () => {
    const bad = validateJourneyForm(
      {
        leg1Train: "   ",
        leg2Train: "",
        schedArr: "14:00",
        schedDep: "14:45",
        transferStn: "CNB",
        destStn: "CNB",
        email: "bad-email"
      },
      stations
    );
    assert.ok(bad.errors.leg1Train);
    assert.ok(bad.errors.leg2Train);
    assert.ok(bad.errors.destStn);
    assert.ok(bad.errors.email);

    const warn = validateJourneyForm(
      {
        leg1Train: "12424",
        leg2Train: "12424",
        schedArr: "23:50",
        schedDep: "00:05",
        transferStn: "CNB",
        destStn: "PRYJ",
        profile: "normal"
      },
      stations
    );
    assert.equal(Object.keys(warn.errors).length, 0);
    assert.ok(warn.warnings.some((w) => w.includes("same train number")));
    assert.ok(warn.warnings.some((w) => w.includes("Overnight")));
    assert.ok(warn.warnings.some((w) => w.includes("shorter")));
  });
});

describe("formatConnectingDelay (Milestone 2.1 invariant)", () => {
  it("shows Confirmed on schedule (0m) ONLY when CONFIRMED_ON_TIME and muConn rounds to 0", () => {
    assert.equal(
      formatConnectingDelay({ leg2DataStatus: "CONFIRMED_ON_TIME", muConn: 0 }).text,
      "Confirmed on schedule (0m)"
    );
    assert.equal(
      formatConnectingDelay({ leg2DataStatus: "CONFIRMED_ON_TIME", muConn: -2 }).text,
      "Early (-2m)"
    );
    assert.equal(formatConnectingDelay({ leg2DataStatus: "STALE", muConn: 0 }).text, "Stale (+0m last report)");
    assert.equal(formatConnectingDelay({ leg2DataStatus: "CONFIRMED_DELAYED", muConn: 0 }).text, "On schedule (unverified)");
    assert.equal(formatConnectingDelay({ leg2DataStatus: "MISSING", muConn: null }).text, "Unavailable");
    assert.equal(formatConnectingDelay({ leg2DataStatus: "UNKNOWN_STATUS", muConn: null }).text, "Status unknown");
    assert.equal(formatConnectingDelay({ leg2DataStatus: "DISRUPTED", muConn: null }).text, "Disrupted");
  });
});

describe("recommendation margin & verification badges", () => {
  it("does not mislabel INSUFFICIENT margin as comfortable", () => {
    assert.deepEqual(formatMarginBadge({ marginStatus: "INSUFFICIENT" }), {
      label: "Insufficient margin",
      tone: "danger"
    });
    assert.deepEqual(formatMarginBadge({ marginStatus: "TIGHT" }), {
      label: "Tight margin",
      tone: "warn"
    });
    assert.deepEqual(formatMarginBadge({ marginStatus: "COMFORTABLE" }), {
      label: "Comfortable margin",
      tone: "neutral"
    });
    assert.equal(formatMarginBadge({}), null);
  });

  it("prioritizes clock skew over verified flag", () => {
    assert.deepEqual(formatOptionVerification({ statusClockSkew: true, statusVerified: true }), {
      label: "Clock-skewed / unverified",
      tone: "warn"
    });
    assert.deepEqual(formatOptionVerification({ statusVerified: true }), {
      label: "Status verified",
      tone: "safe"
    });
    assert.deepEqual(formatOptionVerification({ statusStale: true }), {
      label: "Status stale",
      tone: "warn"
    });
    assert.deepEqual(formatOptionVerification({}), {
      label: "Unverified status",
      tone: "warn"
    });
  });
});

describe("status, uncertainty, provenance, and legacy trip compatibility", () => {
  it("dedupes generic contradictory code when a specific reason exists", () => {
    const deduped = dedupeUncertaintyReasons([
      "leg1_contradictory_duplicate_reports",
      "leg1_contradictory_reports",
      "leg2_contradictory_reports",
      "leg1_contradictory_duplicate_reports"
    ]);
    assert.deepEqual(deduped, ["leg1_contradictory_duplicate_reports", "leg2_contradictory_reports"]);
    assert.ok(formatUncertaintyReason("leg1_contradictory_duplicate_reports").includes("Conflicting"));
    assert.equal(formatUncertaintyReason("custom_future_code"), "custom future code");
  });

  it("formats all 6 states, disruption reasons, train statuses, and provenance cleanly", () => {
    for (const s of ["SAFE", "WATCH", "AT_RISK", "CRITICAL", "DISRUPTED", "UNKNOWN"]) {
      assert.ok(STATE_META[s]?.summary && STATE_META[s]?.action);
    }
    assert.equal(formatDisruptionReason("leg1_cancelled"), "First train cancelled");
    assert.equal(formatTrainDataStatus("CANCELLED", "DISRUPTED").tone, "danger");
    assert.equal(formatTrainDataStatus("RUNNING", "CONFIRMED_ON_TIME").tone, "safe");
    assert.equal(formatTrainDataStatus(undefined, undefined).label, "Unverified");
    assert.ok(formatRouteBasis("origin_at_transfer").includes("Originates at transfer"));
    assert.ok(formatRhoSource("caller_supplied").includes("uncalibrated"));
    assert.ok(formatFogParamSource("visibility_interpolated").includes("uncalibrated"));
    assert.equal(isSimulatedTrip({ provider: "sim" }), true);
    assert.equal(isSimulatedTrip({}), true);
    assert.equal(isSimulatedTrip({ provider: "http", dataKind: "observed", dataSource: "railradar" }), false);
    assert.equal(isDemoOption({ isDemoData: true }), true);
    assert.equal(isDemoOption({ isDemoData: false, isDemo: false }), false);
    assert.equal(isDemoOption({ isDemo: true }), true);
    assert.equal(isDemoOption({ kind: "demo-timetable" }), true);
    assert.equal(isDemoOption({ source: "railradar-live", isDemoData: false }), false);
  });
});

describe("evaluateStayNeed (interchange waiting rooms & hotels)", () => {
  it("triggers Case 1 for missed / high-risk connections and Case 2 for long waits when Train 2 is late", () => {
    const missed = evaluateStayNeed({
      transferStn: "CNB",
      state: "CRITICAL",
      gapMin: 45,
      mctMin: 20,
      mu: 65,
      muConn: 0,
      leg1: { train: "12424" },
      leg2: { train: "12418" }
    });
    assert.equal(missed.recommended, true);
    assert.equal(missed.reason, "MISSED_OR_AT_RISK");
    assert.equal(missed.tone, "danger");

    const longWait = evaluateStayNeed({
      transferStn: "CNB",
      state: "SAFE",
      gapMin: 50,
      mctMin: 20,
      mu: 0,
      muConn: 110,
      leg1: { train: "12424" },
      leg2: { train: "12418" }
    });
    assert.equal(longWait.recommended, true);
    assert.equal(longWait.reason, "LONG_WAIT");
    assert.equal(longWait.tone, "warn");
    assert.equal(longWait.waitMin, 160);

    const normal = evaluateStayNeed({
      transferStn: "CNB",
      state: "SAFE",
      gapMin: 45,
      mctMin: 20,
      mu: 5,
      muConn: 5
    });
    assert.equal(normal.recommended, false);
    assert.equal(normal.reason, null);
  });
});
