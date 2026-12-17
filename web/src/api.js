const DEFAULT_API = "https://9xi29q1tv3.execute-api.ap-south-1.amazonaws.com";
export const API_URL = (import.meta.env.VITE_API_URL || DEFAULT_API).replace(/\/$/, "");

async function req(path, opts = {}) {
  const res = await fetch(`${API_URL}${path}`, {
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    ...opts
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || `Request failed (${res.status})`);
  }
  return data;
}

export const api = {
  health: () => req("/health"),
  scenarios: () => req("/scenarios"),
  weather: (stn) => req(`/weather/${encodeURIComponent(stn)}`),
  createTrip: (payload) => req("/trips", { method: "POST", body: JSON.stringify(payload) }),
  getTrip: (id) => req(`/trips/${encodeURIComponent(id)}`),
  patchTrip: (id, payload) => req(`/trips/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(payload) }),
  deleteTrip: (id) => req(`/trips/${encodeURIComponent(id)}`, { method: "DELETE" }),
  tickTrip: (id) => req(`/trips/${encodeURIComponent(id)}/tick`, { method: "POST" }),
  explainTrip: (id, question) =>
    req(`/trips/${encodeURIComponent(id)}/explain`, { method: "POST", body: JSON.stringify({ question }) })
};
