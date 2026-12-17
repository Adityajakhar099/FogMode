const DEFAULT_API = "https://9xi29q1tv3.execute-api.ap-south-1.amazonaws.com";
const ENV_API = typeof import.meta !== "undefined" && import.meta.env ? import.meta.env.VITE_API_URL : "";
export const API_URL = (ENV_API || DEFAULT_API).replace(/\/$/, "");
const DEFAULT_TIMEOUT_MS = 15000;

async function req(path, opts = {}) {
  const { timeoutMs = DEFAULT_TIMEOUT_MS, headers, ...rest } = opts;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${API_URL}${path}`, {
      headers: { "Content-Type": "application/json", ...(headers || {}) },
      signal: controller.signal,
      ...rest
    });
    const data = await res.json().catch(() => ({}));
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

export const api = {
  health: () => req("/health"),
  scenarios: () => req("/scenarios"),
  weather: (stn) => req(`/weather/${encodeURIComponent(stn)}`),
  railradarTrain: (number, withLive = true) =>
    req(`/railradar/train/${encodeURIComponent(number)}${withLive ? "?live=1" : ""}`),
  createTrip: (payload) => req("/trips", { method: "POST", body: JSON.stringify(payload) }),
  getTrip: (id) => req(`/trips/${encodeURIComponent(id)}`),
  patchTrip: (id, payload) => req(`/trips/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(payload) }),
  deleteTrip: (id) => req(`/trips/${encodeURIComponent(id)}`, { method: "DELETE" }),
  tickTrip: (id) => req(`/trips/${encodeURIComponent(id)}/tick`, { method: "POST" }),
  explainTrip: (id, question) =>
    req(`/trips/${encodeURIComponent(id)}/explain`, { method: "POST", body: JSON.stringify({ question }) })
};
