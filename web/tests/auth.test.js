import assert from "node:assert/strict";
import { afterEach, beforeEach, describe, it } from "node:test";

import {
  clearSession,
  configureAuth,
  confirmSignUp,
  decodeJwtPayload,
  getValidAccessToken,
  isAuthConfigured,
  isSessionExpired,
  loadSession,
  saveSession,
  signIn,
  signOut,
  signUp
} from "../src/auth.js";
import { api, setAuthHandlers } from "../src/api.js";

function makeJwt(payload) {
  const header = Buffer.from(JSON.stringify({ alg: "RS256", typ: "JWT" })).toString("base64url");
  const body = Buffer.from(JSON.stringify(payload)).toString("base64url");
  return `${header}.${body}.sig`;
}

function makeMemoryStorage() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k),
    clear: () => map.clear(),
    _map: map
  };
}

let origFetch;
let origSessionStorage;
let storage;

beforeEach(() => {
  origFetch = globalThis.fetch;
  origSessionStorage = globalThis.sessionStorage;
  storage = makeMemoryStorage();
  globalThis.sessionStorage = storage;
  configureAuth({ region: "ap-south-1", clientId: "client-123" });
  setAuthHandlers({});
});

afterEach(() => {
  globalThis.fetch = origFetch;
  if (origSessionStorage === undefined) {
    delete globalThis.sessionStorage;
  } else {
    globalThis.sessionStorage = origSessionStorage;
  }
  configureAuth(null);
  setAuthHandlers({});
});

describe("auth.js helpers", () => {
  it("detects configuration and decodes JWT payloads safely", () => {
    assert.equal(isAuthConfigured(), true);
    configureAuth({ region: "ap-south-1", clientId: "" });
    assert.equal(isAuthConfigured(), false);

    const tok = makeJwt({ sub: "u-1", email: "a@example.com", exp: 1999999999 });
    assert.deepEqual(decodeJwtPayload(tok), { sub: "u-1", email: "a@example.com", exp: 1999999999 });
    assert.equal(decodeJwtPayload("not-a-jwt"), null);
    assert.equal(decodeJwtPayload(null), null);
  });

  it("evaluates session expiry with skew", () => {
    const now = 1_000_000;
    assert.equal(isSessionExpired(null, 60_000, now), true);
    assert.equal(isSessionExpired({ accessToken: "t", expiresAtMs: NaN }, 60_000, now), true);
    assert.equal(isSessionExpired({ accessToken: "t", expiresAtMs: now + 30_000 }, 60_000, now), true);
    assert.equal(isSessionExpired({ accessToken: "t", expiresAtMs: now + 120_000 }, 60_000, now), false);
  });

  it("signIn stores tokens in sessionStorage and never persists password", async () => {
    const idTok = makeJwt({ sub: "sub-42", email: "alice@example.com" });
    let captured;
    globalThis.fetch = async (url, opts) => {
      captured = { url, opts };
      return {
        ok: true,
        status: 200,
        json: async () => ({
          AuthenticationResult: {
            AccessToken: "access-abc",
            IdToken: idTok,
            RefreshToken: "refresh-xyz",
            ExpiresIn: 3600
          }
        })
      };
    };

    const sess = await signIn("  Alice@Example.com ", "MySecretPass123!");
    assert.equal(captured.url, "https://cognito-idp.ap-south-1.amazonaws.com/");
    assert.equal(captured.opts.headers["X-Amz-Target"], "AWSCognitoIdentityProviderService.InitiateAuth");
    assert.equal(sess.email, "alice@example.com");
    assert.equal(sess.sub, "sub-42");

    const storedRaw = storage.getItem("fogmode_auth_session_v1");
    assert.ok(storedRaw);
    assert.equal(storedRaw.includes("MySecretPass123!"), false);
    assert.equal(loadSession().accessToken, "access-abc");
  });

  it("signUp and confirmSignUp normalize email addresses", async () => {
    const bodies = [];
    globalThis.fetch = async (_url, opts) => {
      bodies.push(JSON.parse(opts.body));
      return { ok: true, status: 200, json: async () => ({}) };
    };
    await signUp(" Bob@Example.COM ", "Pass1234");
    await confirmSignUp(" Bob@Example.COM ", " 123456 ");
    assert.equal(bodies[0].Username, "bob@example.com");
    assert.equal(bodies[1].Username, "bob@example.com");
    assert.equal(bodies[1].ConfirmationCode, "123456");
  });

  it("getValidAccessToken refreshes expired token and clears session on failure", async () => {
    saveSession({
      accessToken: "old-access",
      idToken: makeJwt({ sub: "u1", email: "u1@example.com" }),
      refreshToken: "ref-1",
      expiresAtMs: Date.now() - 5000,
      email: "u1@example.com",
      sub: "u1"
    });

    globalThis.fetch = async () => ({
      ok: true,
      status: 200,
      json: async () => ({
        AuthenticationResult: {
          AccessToken: "new-access",
          ExpiresIn: 3600
        }
      })
    });

    const tok = await getValidAccessToken();
    assert.equal(tok, "new-access");
    assert.equal(loadSession().accessToken, "new-access");

    // Now simulate expired session + failed refresh
    saveSession({ ...loadSession(), expiresAtMs: Date.now() - 1000 });
    globalThis.fetch = async () => ({
      ok: false,
      status: 400,
      json: async () => ({ message: "Refresh Token has expired" })
    });
    const failed = await getValidAccessToken();
    assert.equal(failed, null);
    assert.equal(loadSession(), null);
  });

  it("signOut clears sessionStorage even if GlobalSignOut fails", async () => {
    saveSession({ accessToken: "a", expiresAtMs: Date.now() + 600_000 });
    globalThis.fetch = async () => {
      throw new Error("network down");
    };
    await signOut();
    assert.equal(loadSession(), null);
    clearSession();
  });
});

describe("api.js auth integration", () => {
  it("attaches Bearer token on protected routes, omits on public routes, and handles 401", async () => {
    const calls = [];
    let unauthCount = 0;
    setAuthHandlers({
      getToken: async () => "jwt-token-99",
      onUnauthorized: () => {
        unauthCount += 1;
      }
    });

    globalThis.fetch = async (url, opts) => {
      calls.push({ url, headers: opts.headers });
      if (url.endsWith("/trips/expired")) {
        return { ok: false, status: 401, json: async () => ({ error: "Unauthorized" }) };
      }
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    };

    await api.health();
    await api.scenarios();
    await api.listTrips();
    await assert.rejects(() => api.getTrip("expired"), /Unauthorized/);

    assert.equal(calls[0].headers.Authorization, undefined);
    assert.equal(calls[1].headers.Authorization, undefined);
    assert.equal(calls[2].headers.Authorization, "Bearer jwt-token-99");
    assert.equal(unauthCount, 1);
  });

  it("deduplicates concurrent refreshSession calls into a single Cognito request", async () => {
    saveSession({
      accessToken: "expired",
      refreshToken: "ref-99",
      expiresAtMs: Date.now() - 5000
    });
    let fetchCount = 0;
    globalThis.fetch = async () => {
      fetchCount += 1;
      await new Promise((r) => setTimeout(r, 15));
      return {
        ok: true,
        status: 200,
        json: async () => ({ AuthenticationResult: { AccessToken: "fresh-tok", ExpiresIn: 3600 } })
      };
    };

    const [t1, t2, t3] = await Promise.all([getValidAccessToken(), getValidAccessToken(), getValidAccessToken()]);
    assert.equal(fetchCount, 1);
    assert.equal(t1, "fresh-tok");
    assert.equal(t2, "fresh-tok");
    assert.equal(t3, "fresh-tok");
  });

  it("signOut falls back to RevokeToken when GlobalSignOut fails on expired access token", async () => {
    saveSession({
      accessToken: "expired-access",
      refreshToken: "still-valid-refresh",
      expiresAtMs: Date.now() - 10_000
    });
    const targets = [];
    globalThis.fetch = async (_url, opts) => {
      const target = opts.headers["X-Amz-Target"].split(".").pop();
      targets.push(target);
      if (target === "GlobalSignOut") {
        return { ok: false, status: 400, json: async () => ({ message: "Access Token has expired" }) };
      }
      return { ok: true, status: 200, json: async () => ({}) };
    };

    await signOut();
    assert.deepEqual(targets, ["GlobalSignOut", "RevokeToken"]);
    assert.equal(loadSession(), null);
  });
});
