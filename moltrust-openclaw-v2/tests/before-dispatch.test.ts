import { describe, expect, it, vi } from "vitest";
import { makeBeforeDispatchHandler } from "../src/hooks/before-dispatch.js";
import { DEFAULT_CONFIG } from "../src/openclaw-types.js";

const stubLogger = () => ({
  debug: vi.fn(),
  info: vi.fn(),
  warn: vi.fn(),
  error: vi.fn(),
});

function makeClient(scoreByDid: Record<string, number>) {
  return {
    async getTrustScore(did: string) {
      const score = scoreByDid[did];
      if (score === undefined) throw new Error(`unknown DID: ${did}`);
      // Shape of /skill/trust-score (trust_score, not score): see
      // trust-score-api-shape.test.ts for why the stub must match it.
      return { did, trust_score: score, grade: "X", withheld: false };
    },
  };
}

function handler(over = {}, scores: Record<string, number> = {}, logger = stubLogger()) {
  return makeBeforeDispatchHandler({
    cfg: { ...DEFAULT_CONFIG, minTrustScore: 50, ...over },
    client: makeClient(scores),
    logger,
  });
}

describe("before_dispatch", () => {
  it("returns undefined when minTrustScore=0 (opt-in)", async () => {
    const r = await handler({ minTrustScore: 0 })({ senderId: "did:moltrust:any" }, {});
    expect(r).toBeUndefined();
  });

  it("claims a message from a low-score sender and names the reason in text", async () => {
    const r = await handler({}, { "did:moltrust:bad": 10 })({ senderId: "did:moltrust:bad" }, {});
    expect(r?.handled).toBe(true);
    expect(r?.text).toContain("did:moltrust:bad");
    expect(r?.text).toContain("blocked");
  });

  it("passes a sender at the threshold", async () => {
    const r = await handler({}, { "did:moltrust:ok": 50 })({ senderId: "did:moltrust:ok" }, {});
    expect(r).toBeUndefined();
  });

  it("passes a sender without a DID: there is nothing to look up", async () => {
    expect(await handler()({ senderId: "alice@example.com" }, {})).toBeUndefined();
    expect(await handler()({}, {})).toBeUndefined();
  });

  it("fails CLOSED by default on lookup error (claims the message)", async () => {
    const r = await handler()({ senderId: "did:moltrust:unknown" }, {});
    expect(r?.handled).toBe(true);
    expect(r?.text).toContain("lookup failed");
    expect(r?.text).toContain("failOpen=false");
  });

  it("fails OPEN when failOpen=true (passes the message)", async () => {
    const logger = stubLogger();
    const r = await handler({ failOpen: true }, {}, logger)({ senderId: "did:moltrust:unknown" }, {});
    expect(r).toBeUndefined();
    expect(logger.warn).toHaveBeenCalledWith(expect.stringContaining("failOpen=true"));
  });
});
