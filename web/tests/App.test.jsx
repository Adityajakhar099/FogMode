import React from "react";
import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

// Mock JourneyMap & Recharts so App component tests run cleanly in jsdom without Leaflet canvas/layout
vi.mock("../src/JourneyMap", () => ({
  default: ({ trip, focusTarget }) => (
    <div data-testid="journey-map" data-transfer={trip?.transferStn || ""} data-focus={focusTarget || ""} />
  )
}));

vi.mock("recharts", () => {
  const Stub = ({ children }) => <div>{children}</div>;
  return {
    ResponsiveContainer: Stub,
    AreaChart: Stub,
    Area: Stub,
    CartesianGrid: Stub,
    ReferenceLine: Stub,
    Tooltip: Stub,
    XAxis: Stub,
    YAxis: Stub
  };
});

const apiMock = vi.hoisted(() => ({
  health: vi.fn(),
  scenarios: vi.fn(),
  weather: vi.fn(),
  hotels: vi.fn(),
  railradarTrain: vi.fn(),
  listTrips: vi.fn(),
  createTrip: vi.fn(),
  getTrip: vi.fn(),
  patchTrip: vi.fn(),
  deleteTrip: vi.fn(),
  tickTrip: vi.fn(),
  explainTrip: vi.fn()
}));

const authHandlersRef = vi.hoisted(() => ({ current: {} }));

vi.mock("../src/api", () => ({
  api: apiMock,
  setAuthHandlers: vi.fn((h) => {
    authHandlersRef.current = h || {};
  })
}));

const authMock = vi.hoisted(() => ({
  clearSession: vi.fn(),
  confirmSignUp: vi.fn(),
  getValidAccessToken: vi.fn(),
  isAuthConfigured: vi.fn(),
  loadSession: vi.fn(),
  signIn: vi.fn(),
  signOut: vi.fn(),
  signUp: vi.fn()
}));

vi.mock("../src/auth", () => authMock);

import App from "../src/App";

const TRAIN1_RES = {
  number: "12424",
  name: "Rajdhani Express",
  source: "NDLS",
  destination: "DBRG",
  liveSummary: { delayMin: 18, currentStationName: "Etawah" },
  halts: [
    { code: "NDLS", name: "New Delhi", departure: "10:00", platform: "1" },
    { code: "CNB", name: "Kanpur Central", arrival: "14:00", departure: "14:05", platform: "2" },
    { code: "PRYJ", name: "Prayagraj", arrival: "16:30", platform: "4" }
  ]
};

const TRAIN2_VALID = {
  number: "12310",
  name: "Tejas Rajdhani",
  source: "NDLS",
  destination: "RJPB",
  halts: [
    { code: "NDLS", name: "New Delhi", departure: "11:00" },
    { code: "CNB", name: "Kanpur Central", arrival: "14:40", departure: "14:45", platform: "5" },
    { code: "PRYJ", name: "Prayagraj", arrival: "17:00", platform: "1" },
    { code: "PNBE", name: "Patna Jn", arrival: "21:00", platform: "3" }
  ]
};

const TRAIN2_NO_STOP = {
  number: "99999",
  name: "Bypass Express",
  source: "NDLS",
  destination: "HWH",
  halts: [
    { code: "NDLS", name: "New Delhi", departure: "11:00" },
    { code: "HWH", name: "Howrah", arrival: "23:00" }
  ]
};

function makeMultiLegDetail() {
  return {
    trip: {
      tripId: "trip-ml-1",
      status: "ACTIVE",
      provider: "railradar",
      leg1: { train: "12424", boardingStn: "NDLS", schedArr: "14:00" },
      leg2: { train: "12418", schedDep: "14:45", destArr: "17:00" },
      transferStn: "CNB",
      destStn: "PRYJ",
      gapMin: 45,
      mctMin: 20,
      state: "SAFE",
      riskScore: 0.12,
      overallState: "AT_RISK",
      overallRiskScore: 0.86,
      leg1Status: "RUNNING",
      leg1DataStatus: "CONFIRMED_ON_TIME",
      leg2Status: "RUNNING",
      leg2DataStatus: "CONFIRMED_ON_TIME",
      mu: 5,
      sigma: 4,
      muConn: 0,
      staleMin: 2,
      fog: "light",
      legs: [
        { train: "12424", boardingStn: "NDLS", schedArr: "14:00" },
        { train: "12418", schedDep: "14:45", schedArr: "17:00", destStn: "PRYJ", destArr: "17:00" },
        { train: "12302", schedDep: "17:45", destStn: "PNBE", destArr: "21:30" }
      ],
      transfers: [
        {
          station: "CNB",
          destStn: "PRYJ",
          gapMin: 45,
          mctMin: 20,
          state: "SAFE",
          riskScore: 0.12,
          leg1Status: "RUNNING",
          leg1DataStatus: "CONFIRMED_ON_TIME",
          leg2Status: "RUNNING",
          leg2DataStatus: "CONFIRMED_ON_TIME",
          staleMin: 2
        },
        {
          station: "PRYJ",
          destStn: "PNBE",
          gapMin: 45,
          mctMin: 20,
          state: "AT_RISK",
          riskScore: 0.86,
          riskScoreRange: [0.72, 0.94],
          mu: 38,
          sigma: 10,
          muConn: null,
          leg1Status: "RUNNING",
          leg1DataStatus: "STALE",
          leg2Status: "UNKNOWN",
          leg2DataStatus: "MISSING",
          conditionalOnLeg2Schedule: true,
          staleMin: 40
        }
      ],
      platformChanges: [
        { leg: "leg2_arr_t1", from: "1", to: "3", kind: "live_confirmed", station: "PRYJ" },
        { leg: "leg3", from: "4", to: "7", kind: "live_confirmed", station: "PRYJ" }
      ]
    },
    snapshots: [{ nowMin: 10, p: 0.12 }],
    alerts: [{ state: "AT_RISK", p: 0.86, why: "Transfer 2 delay escalated" }],
    options: [
      { train: "12394", name: "Sampoorna Kranti", depLabel: "18:30", depMin: 1110, waitMin: 60, isDemo: true, statusVerified: false }
    ]
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  apiMock.health.mockResolvedValue({ ok: true });
  apiMock.scenarios.mockResolvedValue({
    scenarios: [{ name: "fog_patch", title: "Winter Fog Patch", description: "Test" }],
    stations: { CNB: { mctMin: 20, name: "Kanpur" } }
  });
  apiMock.listTrips.mockResolvedValue({ trips: [] });
  authMock.isAuthConfigured.mockReturnValue(false);
  authMock.loadSession.mockReturnValue(null);
  authMock.signOut.mockResolvedValue();
});

describe("App — Authentication & Session Isolation", () => {
  it("supports sign-up, confirm, sign-in, saved trips, and clears email on sign-out", async () => {
    const user = userEvent.setup();
    authMock.isAuthConfigured.mockReturnValue(true);
    authMock.signUp.mockResolvedValue({});
    authMock.confirmSignUp.mockResolvedValue({});
    authMock.signIn.mockResolvedValueOnce({ accessToken: "tok-a", email: "alice@example.com", sub: "u-a" });
    apiMock.listTrips.mockResolvedValueOnce({
      trips: [
        { tripId: "t-act", status: "ACTIVE", leg1: { train: "12424" }, leg2: { train: "12418" }, transferStn: "CNB", state: "SAFE" },
        { tripId: "t-end", status: "ENDED", leg1: { train: "11111" }, leg2: { train: "22222" }, transferStn: "CNB", state: "SAFE" }
      ]
    });

    render(<App />);
    expect(screen.getByText("Sign in to Fog Mode")).toBeInTheDocument();

    // Sign up -> Password eye toggle + mismatch check -> Confirm -> Sign in
    await user.click(screen.getByRole("button", { name: /need an account\? sign up/i }));
    await user.type(screen.getByLabelText(/email/i), "alice@example.com");
    const pwInput = screen.getByLabelText("Password");
    const confirmPwInput = screen.getByLabelText("Confirm Password");

    // Eye button toggles visibility
    expect(pwInput).toHaveAttribute("type", "password");
    await user.click(screen.getByRole("button", { name: /^show password$/i }));
    expect(pwInput).toHaveAttribute("type", "text");
    await user.click(screen.getByRole("button", { name: /^hide password$/i }));
    expect(pwInput).toHaveAttribute("type", "password");

    expect(confirmPwInput).toHaveAttribute("type", "password");
    await user.click(screen.getByRole("button", { name: /show confirm password/i }));
    expect(confirmPwInput).toHaveAttribute("type", "text");
    await user.click(screen.getByRole("button", { name: /hide confirm password/i }));
    expect(confirmPwInput).toHaveAttribute("type", "password");

    // Mismatched confirm password is rejected client-side
    await user.type(pwInput, "StrongPass1");
    await user.type(confirmPwInput, "DifferentPass1");
    await user.click(screen.getByRole("button", { name: /create account/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/passwords do not match/i);
    expect(authMock.signUp).not.toHaveBeenCalled();

    // Matching confirm password proceeds to verification
    await user.clear(confirmPwInput);
    await user.type(confirmPwInput, "StrongPass1");
    await user.click(screen.getByRole("button", { name: /create account/i }));
    expect(await screen.findByText(/verify your email/i)).toBeInTheDocument();

    await user.type(screen.getByLabelText(/verification code/i), "123456");
    await user.click(screen.getByRole("button", { name: /confirm email/i }));
    expect(await screen.findByText(/email verified/i)).toBeInTheDocument();

    await user.type(screen.getByLabelText("Password"), "StrongPass1");
    await user.click(screen.getByRole("button", { name: /^sign in$/i }));

    // Active saved trip shown; ended trip filtered out
    expect(await screen.findByText(/12424 → CNB → 12418/)).toBeInTheDocument();
    expect(screen.queryByText(/11111 → CNB → 22222/)).not.toBeInTheDocument();
    expect(screen.getByLabelText(/alert email/i)).toHaveValue("alice@example.com");

    // Sign out clears session & email so User B never sees Alice's email
    await user.click(screen.getByRole("button", { name: /sign out/i }));
    expect(await screen.findByText("Sign in to Fog Mode")).toBeInTheDocument();

    authMock.signIn.mockResolvedValueOnce({ accessToken: "tok-b", email: "bob@example.com", sub: "u-b" });
    apiMock.listTrips.mockResolvedValueOnce({ trips: [] });
    await user.clear(screen.getByLabelText(/email/i));
    await user.type(screen.getByLabelText(/email/i), "bob@example.com");
    await user.type(screen.getByLabelText("Password"), "BobPass123");
    await user.click(screen.getByRole("button", { name: /^sign in$/i }));
    expect(await screen.findByLabelText(/alert email/i)).toHaveValue("bob@example.com");
  });

  it("shows Server Offline pill when health check fails and displays sign-in error", async () => {
    const user = userEvent.setup();
    apiMock.health.mockRejectedValue(new Error("down"));
    authMock.isAuthConfigured.mockReturnValue(true);
    authMock.signIn.mockRejectedValue(new Error("Incorrect username or password"));

    render(<App />);
    expect(await screen.findByText("Server Offline")).toBeInTheDocument();

    await user.type(screen.getByLabelText(/email/i), "bad@example.com");
    await user.type(screen.getByLabelText("Password"), "WrongPass1");
    await user.click(screen.getByRole("button", { name: /^sign in$/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Incorrect username or password");
  });
});

describe("App — Live & Demo Journey Creation Forms", () => {
  it("guides live train lookup, rejects train missing interchange, and creates 3-leg trip", async () => {
    const user = userEvent.setup();
    apiMock.railradarTrain
      .mockResolvedValueOnce(TRAIN1_RES)
      .mockResolvedValueOnce(TRAIN2_NO_STOP)
      .mockResolvedValueOnce(TRAIN2_VALID);
    apiMock.createTrip.mockResolvedValue({ tripId: "trip-ml-1", subscriptionStatus: "none" });
    apiMock.getTrip.mockResolvedValue(makeMultiLegDetail());

    render(<App />);
    expect(await screen.findByText(/local\/unconfigured auth mode/i)).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /live trains/i })).toHaveAttribute("aria-selected", "true");

    // Load Train 1
    const loadBtns = screen.getAllByRole("button", { name: /load route/i });
    await user.click(loadBtns[0]);
    expect(await screen.findByText(/Rajdhani Express/)).toBeInTheDocument();

    // Load Train 2 that misses CNB
    await user.click(screen.getAllByRole("button", { name: /load route/i })[1]);
    expect(await screen.findByText(/does not stop at/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /analyze & protect my connection/i })).toBeDisabled();

    // Load valid Train 2
    await user.click(screen.getAllByRole("button", { name: /load route/i })[1]);
    expect(await screen.findByText(/Tejas Rajdhani/)).toBeInTheDocument();

    // Pace radio group accessibility
    const slowBtn = screen.getByRole("radio", { name: /slow/i });
    await user.click(slowBtn);
    expect(slowBtn).toHaveAttribute("aria-checked", "true");

    // Add extra connecting train 3 and validate empty submit
    await user.click(screen.getByRole("button", { name: /add another connecting train/i }));
    await user.click(screen.getByRole("button", { name: /analyze & protect my connection/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/fill train number/i);

    // Fill extra leg and submit
    await user.type(screen.getByLabelText("Connecting train 3 number"), "12302");
    await user.clear(screen.getByLabelText("Transfer 2 station"));
    await user.type(screen.getByLabelText("Transfer 2 station"), "PRYJ");
    await user.type(screen.getByLabelText("Leg 3 destination"), "PNBE");
    await user.click(screen.getByRole("button", { name: /analyze & protect my connection/i }));

    await waitFor(() => expect(apiMock.createTrip).toHaveBeenCalledTimes(1));
    const payload = apiMock.createTrip.mock.calls[0][0];
    expect(payload.legs).toHaveLength(3);
    expect(payload.transfers).toHaveLength(2);
    expect(payload.profile).toBe("slow");
  });

  it("handles demo simulator mode switch and error banner", async () => {
    const user = userEvent.setup();
    apiMock.createTrip.mockRejectedValueOnce(new Error("Server busy"));

    render(<App />);
    const demoTab = await screen.findByRole("tab", { name: /demo simulator/i });
    await user.click(demoTab);
    expect(demoTab).toHaveAttribute("aria-selected", "true");

    await user.click(screen.getByRole("button", { name: /launch demo scenario/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Server busy");
  });
});

describe("App — Multi-Leg Dashboard, Hotels, Alerts & Explainer", () => {
  it("switches transfers, isolates platform changes & status badges, and supports hotels/explainer/end", async () => {
    const user = userEvent.setup();
    const detail = makeMultiLegDetail();
    localStorage.setItem("fogmode_last_trip_v2", JSON.stringify(detail));
    apiMock.getTrip.mockResolvedValue(detail);
    apiMock.explainTrip.mockResolvedValue({ answer: "Transfer 2 is at risk due to a 38 min delay." });
    apiMock.deleteTrip.mockResolvedValue({ tripId: "trip-ml-1", status: "ENDED" });

    render(<App />);
    expect(await screen.findByText(/Multi-Leg Journey/)).toBeInTheDocument();

    // Transfer 1 shows no platform changes
    expect(screen.queryByText(/Platform changed:/i)).not.toBeInTheDocument();

    // Switch to Transfer 2
    const t2Tab = screen.getByRole("tab", { name: /T2: PRYJ/i });
    await user.click(t2Tab);
    expect(t2Tab).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText(/uncalibrated risk score \(not a calibrated probability\)/i)).toBeInTheDocument();
    expect(screen.getByText(/PF 1 → PF 3/)).toBeInTheDocument();
    expect(screen.getByText(/PF 4 → PF 7/)).toBeInTheDocument();

    // Keyboard-accessible train card focuses map
    const t2Card = screen.getByTitle(/Click to locate Train 2 on map/i);
    expect(t2Card).toHaveAttribute("tabIndex", "0");
    t2Card.focus();
    fireEvent.keyDown(t2Card, { key: "Enter" });
    expect(screen.getByTestId("journey-map")).toHaveAttribute("data-focus", "t1");

    // Hotels: loading -> OK (with XSS javascript: URL stripped) -> empty -> error
    let resolveHotels;
    apiMock.hotels.mockImplementationOnce(() => new Promise((r) => { resolveHotels = r; }));
    await user.click(screen.getByRole("button", { name: /find nearby hotels/i }));
    expect(screen.getByRole("button", { name: /searching/i })).toBeDisabled();

    resolveHotels({
      status: "OK",
      disclaimer: "Locations only. Live room availability is not verified.",
      hotels: [
        { id: "h1", name: "Safe Lodge", category: "hotel", distanceM: 250, website: "https://safelodge.example" },
        { id: "h2", name: "Bad Link Inn", category: "hotel", distanceM: 310, website: "javascript:alert(1)" }
      ]
    });
    expect(await screen.findByText("Safe Lodge")).toBeInTheDocument();
    expect(screen.getByText(/not verified/i)).toBeInTheDocument();
    const links = screen.getAllByRole("link", { name: "Website" });
    expect(links).toHaveLength(1);
    expect(links[0]).toHaveAttribute("href", "https://safelodge.example/");

    apiMock.hotels.mockResolvedValueOnce({ status: "OK", hotels: [] });
    await user.click(screen.getByRole("button", { name: /find nearby hotels/i }));
    expect(await screen.findByText(/no nearby lodging locations/i)).toBeInTheDocument();

    apiMock.hotels.mockRejectedValueOnce(new Error("Overpass rate limited"));
    await user.click(screen.getByRole("button", { name: /find nearby hotels/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Overpass rate limited");

    // Explainer
    await user.click(screen.getByRole("button", { name: "Why this risk?" }));
    expect(await screen.findByText(/38 min delay/i)).toBeInTheDocument();

    // End Journey deletes trip and returns to setup screen
    await user.click(screen.getAllByRole("button", { name: /end journey/i })[0]);
    await waitFor(() => expect(apiMock.deleteTrip).toHaveBeenCalledWith("trip-ml-1"));
    expect(await screen.findByText(/Your First Train/i)).toBeInTheDocument();
  });

  it("renders DISRUPTED state without numeric percentage and displays backup demo badge", async () => {
    const detail = {
      trip: {
        tripId: "t-dis",
        status: "ACTIVE",
        provider: "sim",
        leg1: { train: "12424", schedArr: "14:00" },
        leg2: { train: "12418", schedDep: "14:45" },
        transferStn: "CNB",
        destStn: "PRYJ",
        state: "DISRUPTED",
        disrupted: true,
        disruptionReason: "LEG2_CANCELLED",
        riskScore: null,
        fog: "dense"
      },
      snapshots: [],
      alerts: [],
      options: [{ train: "12394", name: "Backup Exp", depLabel: "16:00", depMin: 960, waitMin: 90, isDemo: true }]
    };
    localStorage.setItem("fogmode_last_trip_v2", JSON.stringify(detail));
    apiMock.getTrip.mockResolvedValue(detail);

    render(<App />);
    const banner = await screen.findByRole("status");
    expect(within(banner).getByText("DISRUPTED")).toBeInTheDocument();
    expect(screen.getByText(/Demo — not live/i)).toBeInTheDocument();
    expect(screen.getByText(/Backup Exp/)).toBeInTheDocument();
  });
});
