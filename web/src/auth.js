/**
 * Lightweight Amazon Cognito public-client authentication helper (zero external SDK deps).
 *
 * - Tokens are stored in `sessionStorage` (NOT `localStorage`) so sessions clear when the
 *   browser tab/window closes. Passwords are NEVER persisted.
 * - JWT signature verification is performed server-side by API Gateway's CognitoJwt authorizer;
 *   `decodeJwtPayload` is only used for display claims (`email`, `sub`, `exp`).
 */

const SESSION_KEY = "fogmode_auth_session_v1";
const ENV_REGION = typeof import.meta !== "undefined" && import.meta.env ? import.meta.env.VITE_COGNITO_REGION : "";
const ENV_CLIENT = typeof import.meta !== "undefined" && import.meta.env ? import.meta.env.VITE_COGNITO_CLIENT_ID : "";

let _overrideConfig = null;
let _refreshPromise = null;

export function configureAuth(cfg) {
  _overrideConfig = cfg;
}

export function getAuthConfig() {
  const region = (_overrideConfig?.region ?? ENV_REGION ?? "ap-south-1").trim();
  const clientId = (_overrideConfig?.clientId ?? ENV_CLIENT ?? "").trim();
  return { region, clientId };
}

export function isAuthConfigured() {
  return Boolean(getAuthConfig().clientId);
}

function getStorage() {
  if (typeof globalThis !== "undefined" && globalThis.sessionStorage) {
    return globalThis.sessionStorage;
  }
  return null;
}

export function decodeJwtPayload(token) {
  if (!token || typeof token !== "string") return null;
  const parts = token.split(".");
  if (parts.length !== 3) return null;
  try {
    const b64 = parts[1].replace(/-/g, "+").replace(/_/g, "/");
    const padded = b64 + "=".repeat((4 - (b64.length % 4)) % 4);
    const jsonStr =
      typeof atob === "function" ? atob(padded) : Buffer.from(padded, "base64").toString("utf-8");
    const parsed = JSON.parse(jsonStr);
    return parsed && typeof parsed === "object" ? parsed : null;
  } catch {
    return null;
  }
}

export function isSessionExpired(session, skewMs = 60_000, nowMs = Date.now()) {
  if (!session || !session.accessToken) return true;
  if (typeof session.expiresAtMs !== "number" || !Number.isFinite(session.expiresAtMs)) return true;
  return nowMs + skewMs >= session.expiresAtMs;
}

export function loadSession() {
  const storage = getStorage();
  if (!storage) return null;
  try {
    const raw = storage.getItem(SESSION_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" && parsed.accessToken ? parsed : null;
  } catch {
    return null;
  }
}

export function saveSession(session) {
  const storage = getStorage();
  if (!storage) return;
  if (!session) {
    storage.removeItem(SESSION_KEY);
    return;
  }
  // Explicitly store only non-password session fields.
  const safe = {
    accessToken: session.accessToken,
    idToken: session.idToken || null,
    refreshToken: session.refreshToken || null,
    expiresAtMs: session.expiresAtMs,
    email: session.email || null,
    sub: session.sub || null
  };
  storage.setItem(SESSION_KEY, JSON.stringify(safe));
}

export function clearSession() {
  _refreshPromise = null;
  saveSession(null);
}

async function cognitoCall(target, body) {
  const { region, clientId } = getAuthConfig();
  if (!clientId) {
    throw new Error("Authentication is not configured (VITE_COGNITO_CLIENT_ID is missing).");
  }
  const url = `https://cognito-idp.${encodeURIComponent(region)}.amazonaws.com/`;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 15_000);
  try {
    const res = await fetch(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/x-amz-json-1.1",
        "X-Amz-Target": `AWSCognitoIdentityProviderService.${target}`
      },
      body: JSON.stringify(body),
      signal: controller.signal
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const msg = data.message || data.Message || `Authentication failed (${res.status})`;
      const err = new Error(msg);
      err.code = data.__type ? String(data.__type).split("#").pop() : "AuthError";
      throw err;
    }
    return data;
  } catch (err) {
    if (err?.name === "AbortError") {
      throw new Error("Authentication request timed out. Please try again.");
    }
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

export async function signUp(email, password) {
  const { clientId } = getAuthConfig();
  const cleanEmail = String(email || "").trim().toLowerCase();
  return cognitoCall("SignUp", {
    ClientId: clientId,
    Username: cleanEmail,
    Password: password,
    UserAttributes: [{ Name: "email", Value: cleanEmail }]
  });
}

export async function confirmSignUp(email, code) {
  const { clientId } = getAuthConfig();
  return cognitoCall("ConfirmSignUp", {
    ClientId: clientId,
    Username: String(email || "").trim().toLowerCase(),
    ConfirmationCode: String(code || "").trim()
  });
}

export async function signIn(email, password) {
  const { clientId } = getAuthConfig();
  const cleanEmail = String(email || "").trim().toLowerCase();
  const res = await cognitoCall("InitiateAuth", {
    AuthFlow: "USER_PASSWORD_AUTH",
    ClientId: clientId,
    AuthParameters: {
      USERNAME: cleanEmail,
      PASSWORD: password
    }
  });
  const auth = res.AuthenticationResult;
  if (!auth?.AccessToken) {
    throw new Error("Unexpected authentication challenge from Cognito.");
  }
  const idClaims = decodeJwtPayload(auth.IdToken) || decodeJwtPayload(auth.AccessToken) || {};
  const expiresInSec = Number(auth.ExpiresIn || 3600);
  const session = {
    accessToken: auth.AccessToken,
    idToken: auth.IdToken || null,
    refreshToken: auth.RefreshToken || null,
    expiresAtMs: Date.now() + expiresInSec * 1000,
    email: idClaims.email || cleanEmail,
    sub: idClaims.sub || null
  };
  saveSession(session);
  return session;
}

export async function refreshSession() {
  if (_refreshPromise) return _refreshPromise;
  const current = loadSession();
  if (!current?.refreshToken) {
    clearSession();
    return null;
  }
  const { clientId } = getAuthConfig();
  _refreshPromise = (async () => {
    try {
      const res = await cognitoCall("InitiateAuth", {
        AuthFlow: "REFRESH_TOKEN_AUTH",
        ClientId: clientId,
        AuthParameters: {
          REFRESH_TOKEN: current.refreshToken
        }
      });
      const auth = res.AuthenticationResult;
      if (!auth?.AccessToken) {
        clearSession();
        return null;
      }
      const idClaims = decodeJwtPayload(auth.IdToken) || decodeJwtPayload(auth.AccessToken) || {};
      const expiresInSec = Number(auth.ExpiresIn || 3600);
      const updated = {
        accessToken: auth.AccessToken,
        idToken: auth.IdToken || current.idToken,
        refreshToken: current.refreshToken,
        expiresAtMs: Date.now() + expiresInSec * 1000,
        email: idClaims.email || current.email,
        sub: idClaims.sub || current.sub
      };
      saveSession(updated);
      return updated;
    } catch {
      clearSession();
      return null;
    } finally {
      _refreshPromise = null;
    }
  })();
  return _refreshPromise;
}

export async function getValidAccessToken() {
  const current = loadSession();
  if (!current) return null;
  if (!isSessionExpired(current)) return current.accessToken;
  const refreshed = await refreshSession();
  return refreshed ? refreshed.accessToken : null;
}

export async function signOut() {
  const current = loadSession();
  clearSession();
  if (!isAuthConfigured()) return;
  const { clientId } = getAuthConfig();
  let globalOk = false;
  if (current?.accessToken) {
    try {
      await cognitoCall("GlobalSignOut", { AccessToken: current.accessToken });
      globalOk = true;
    } catch {
      // Access token may already be expired; fall through to RevokeToken below.
    }
  }
  if (!globalOk && current?.refreshToken) {
    try {
      await cognitoCall("RevokeToken", { Token: current.refreshToken, ClientId: clientId });
    } catch {
      // Best-effort remote revoke; local session is already cleared.
    }
  }
}
