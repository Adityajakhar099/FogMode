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
});
