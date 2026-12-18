import assert from "node:assert/strict";
import { afterEach, describe, it } from "node:test";
import { api } from "../src/api.js";

const originalFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = originalFetch;
});

describe("api client error & timeout handling", () => {
  it("returns parsed JSON on success", async () => {
    globalThis.fetch = async () => ({
      ok: true,
      status: 200,
      json: async () => ({ ok: true, service: "fogmode" })
    });
    const res = await api.health();
    assert.deepEqual(res, { ok: true, service: "fogmode" });
  });

  it("propagates backend JSON error messages on non-OK status", async () => {
    globalThis.fetch = async () => ({
      ok: false,
      status: 400,
      json: async () => ({ error: "destStn must be different from transferStn." })
    });
    await assert.rejects(() => api.createTrip({}), /destStn must be different/);
  });

  it("falls back to HTTP status message when error body is not JSON", async () => {
    globalThis.fetch = async () => ({
      ok: false,
      status: 502,
      json: async () => {
        throw new SyntaxError("Unexpected token");
      }
    });
    await assert.rejects(() => api.health(), /Request failed \(502\)/);
  });

  it("converts AbortError into a user-friendly timeout error", async () => {
    globalThis.fetch = async () => {
      const err = new Error("The operation was aborted");
      err.name = "AbortError";
      throw err;
    };
    await assert.rejects(() => api.health(), /timed out/i);
  });

  it("stores manageToken per tripId, attaches X-Trip-Token only to matching trip, and clears on delete", async () => {
    const store = new Map();
    const origLS = globalThis.localStorage;
    globalThis.localStorage = {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => store.set(k, String(v)),
      removeItem: (k) => store.delete(k)
    };
    const seenHeaders = [];
    try {
      globalThis.fetch = async (url, opts) => {
        seenHeaders.push({ url, headers: opts?.headers || {} });
        if (url.endsWith("/trips") && opts?.method === "POST") {
          return { ok: true, status: 201, json: async () => ({ tripId: "trip-1", manageToken: "secret-tok-1" }) };
        }
        return { ok: true, status: 200, json: async () => ({ ok: true }) };
      };
      await api.createTrip({});
      await api.patchTrip("trip-1", { fog: "clear" });
      await api.patchTrip("trip-2", { fog: "clear" });
      await api.getTrip("trip-1");
      await api.deleteTrip("trip-1");
      await api.patchTrip("trip-1", { fog: "dense" });

      assert.equal(seenHeaders[1].headers["X-Trip-Token"], "secret-tok-1");
      assert.equal(seenHeaders[2].headers["X-Trip-Token"], undefined);
      assert.equal(seenHeaders[3].headers["X-Trip-Token"], undefined);
      assert.equal(seenHeaders[4].headers["X-Trip-Token"], "secret-tok-1");
      assert.equal(seenHeaders[5].headers["X-Trip-Token"], undefined);
    } finally {
      globalThis.localStorage = origLS;
    }
  });
});
