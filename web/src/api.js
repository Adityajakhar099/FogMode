const DEFAULT_API = "https://9xi29q1tv3.execute-api.ap-south-1.amazonaws.com";
const ENV_API = typeof import.meta !== "undefined" && import.meta.env ? import.meta.env.VITE_API_URL : "";
export const API_URL = (ENV_API || DEFAULT_API).replace(/\/$/, "");
const DEFAULT_TIMEOUT_MS = 15000;

let _getToken = null;
let _onUnauthorized = null;

export function setAuthHandlers({ getToken = null, onUnauthorized = null } = {}) {
  _getToken = getToken;
  _onUnauthorized = onUnauthorized;
}

const PUBLIC_PATHS = new Set(["/health", "/scenarios"]);

async function req(path, opts = {}) {
  const { timeoutMs = DEFAULT_TIMEOUT_MS, headers, ...rest } = opts;
  const pathname = String(path).split("?")[0];
  const isPublic = PUBLIC_PATHS.has(pathname);
  const reqHeaders = { "Content-Type": "application/json", ...(headers || {}) };
  if (!isPublic && typeof _getToken === "function") {
    const token = await _getToken();
    if (token) {
      reqHeaders.Authorization = `Bearer ${token}`;
    }
  }

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${API_URL}${path}`, {
      headers: reqHeaders,
      signal: controller.signal,
      ...rest
    });
    const data = await res.json().catch(() => ({}));
    if (res.status === 401 && !isPublic && typeof _onUnauthorized === "function") {
      _onUnauthorized();
    }
    if (!res.ok) {
      throw new Error(data.error || `Request failed (${res.status})`);
    }
    return data;
  } catch (err) {
    if (err?.name === "AbortError") {
      throw new Error("Request timed out while contacting the Fog Mode server. Please try again.");
    }
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

const TRIP_TOKEN_PREFIX = "fogmode_trip_tok_";

function _saveTripToken(tripId, token) {
  if (!tripId || !token || typeof localStorage === "undefined") return;
  try {
    localStorage.setItem(`${TRIP_TOKEN_PREFIX}${tripId}`, String(token));
  } catch {
    // Ignore storage quota/privacy-mode errors
  }
}

function _loadTripToken(tripId) {
  if (!tripId || typeof localStorage === "undefined") return null;
  try {
    return localStorage.getItem(`${TRIP_TOKEN_PREFIX}${tripId}`) || null;
  } catch {
    return null;
  }
}

function _clearTripToken(tripId) {
  if (!tripId || typeof localStorage === "undefined") return;
  try {
    localStorage.removeItem(`${TRIP_TOKEN_PREFIX}${tripId}`);
  } catch {
    // Ignore
  }
}

function _tripTokenHeaders(tripId) {
  const tok = _loadTripToken(tripId);
  return tok ? { "X-Trip-Token": tok } : undefined;
}

export const api = {
  health: () => req("/health"),
  scenarios: () => req("/scenarios"),
  weather: (stn) => req(`/weather/${encodeURIComponent(stn)}`),
  hotels: (stn, { tripId, radius, limit } = {}) => {
    const qs = new URLSearchParams();
    if (tripId) qs.set("tripId", tripId);
    if (radius !== undefined && radius !== null) qs.set("radius", String(radius));
    if (limit !== undefined && limit !== null) qs.set("limit", String(limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return req(`/hotels/${encodeURIComponent(stn)}${suffix}`);
  },
  railradarTrain: (number, withLive = true) =>
    req(`/railradar/train/${encodeURIComponent(number)}${withLive ? "?live=1" : ""}`),
  getProfile: () => req("/me"),
  updateProfile: (payload) => req("/me", { method: "PATCH", body: JSON.stringify(payload) }),
  addSearchHistory: (payload) => req("/me/history", { method: "POST", body: JSON.stringify(payload) }),
  clearSearchHistory: () => req("/me/history", { method: "DELETE" }),
  listTrips: () => req("/trips"),
  createTrip: async (payload) => {
    const res = await req("/trips", { method: "POST", body: JSON.stringify(payload) });
    if (res?.tripId && res?.manageToken) {
      _saveTripToken(res.tripId, res.manageToken);
    }
    return res;
  },
  getTrip: (id) => req(`/trips/${encodeURIComponent(id)}`),
  patchTrip: (id, payload) =>
    req(`/trips/${encodeURIComponent(id)}`, {
      method: "PATCH",
      headers: _tripTokenHeaders(id),
      body: JSON.stringify(payload)
    }),
  deleteTrip: async (id) => {
    const res = await req(`/trips/${encodeURIComponent(id)}`, {
      method: "DELETE",
      headers: _tripTokenHeaders(id)
    });
    _clearTripToken(id);
    return res;
  },
  tickTrip: (id) => req(`/trips/${encodeURIComponent(id)}/tick`, { method: "POST", headers: _tripTokenHeaders(id) }),
  explainTrip: (id, question, history) =>
    req(`/trips/${encodeURIComponent(id)}/explain`, {
      method: "POST",
      body: JSON.stringify(history && history.length ? { question, history } : { question })
    })
};
