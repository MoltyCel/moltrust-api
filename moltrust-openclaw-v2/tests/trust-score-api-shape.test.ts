/**
 * The trust gate against the answer /skill/trust-score really gives.
 *
 * Origin: external report 19.12.2026 (ops DEFEKT-OPENCLAW-1219). In
 * 2.0.0-alpha.2 both gating hooks compared `.score`, a field the endpoint has
 * never returned; it returns `trust_score` (a number, or null with
 * withheld: true). `undefined < 50` is false, so with minTrustScore 50 and the
 * default failOpen=false every DID passed: withheld, revoked, any low score.
 * The older suites stubbed the client with `{did, score, grade}` and so tested
 * a shape that does not exist.
 *
 * These cases wire the real MolTrustClient to a fetch stub that returns the
 * bodies the live endpoint returned on 19.12.2026 (trimmed to the fields the
 * gate may read). Keep them in the endpoint's shape; do not stub the client.
 */
import { describe, expect, it, vi } from "vitest";
import { MolTrustClient } from "../src/client.js";
import { makeBeforeToolCallHandler } from "../src/hooks/before-tool-call.js";
import { makeBeforeDispatchHandler } from "../src/hooks/before-dispatch.js";
import { DEFAULT_CONFIG } from "../src/openclaw-types.js";

// GET https://api.moltrust.ch/skill/trust-score/<did>, 19.12.2026
const BODIES: Record<string, unknown> = {
  "did:moltrust:d34ed796a4dc4698": {
    did: "did:moltrust:d34ed796a4dc4698",
    trust_score: 85.0,
    grade: "A",
    withheld: false,
    flags: ["low_confidence", "ghost_agent"],
  },
  "did:moltrust:0000000000000000": {
    did: "did:moltrust:0000000000000000",
    trust_score: null,
    grade: "N/A",
    withheld: true,
    flags: [],
  },
  "did:moltrust:lowscore00000001": {
    did: "did:moltrust:lowscore00000001",
    trust_score: 10.0,
    grade: "D",
    withheld: false,
    flags: [],
  },
  "did:moltrust:revoked000000001": {
    did: "did:moltrust:revoked000000001",
    trust_score: 0.0,
    grade: "REVOKED",
    withheld: false,
    revoked: { at: "2026-12-01T00:00:00Z", reason: "key_compromise" },
    flags: ["revoked"],
  },
  // Not an endpoint answer: a body without trust_score must not pass either.
  "did:moltrust:noscorefield0001": {
    did: "did:moltrust:noscorefield0001",
    score: 90,
    grade: "A",
  },
};

const GOOD = "did:moltrust:d34ed796a4dc4698";
const WITHHELD = "did:moltrust:0000000000000000";
const LOW = "did:moltrust:lowscore00000001";
const REVOKED = "did:moltrust:revoked000000001";
const NOFIELD = "did:moltrust:noscorefield0001";

const fetchImpl = (async (url: string) => {
  const did = decodeURIComponent(String(url).split("/").pop() ?? "");
  return new Response(JSON.stringify(BODIES[did]), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}) as unknown as typeof fetch;

const logger = () => ({ debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() });

function cfg(over: Partial<typeof DEFAULT_CONFIG> = {}) {
  return { ...DEFAULT_CONFIG, minTrustScore: 50, cacheTtlMs: 0, ...over };
}

async function toolCall(agentDid: string, to?: string, over = {}) {
  const c = cfg({ agentDid, ...over });
  const h = makeBeforeToolCallHandler({
    cfg: c,
    client: new MolTrustClient(c, { fetchImpl }),
    logger: logger(),
  });
  const r = await h({ toolName: "pay_send", params: to ? { to, amount: 1 } : {} }, {});
  return (r as { block?: boolean } | undefined)?.block === true;
}

async function inbound(sender: string, over = {}) {
  const c = cfg(over);
  const h = makeBeforeDispatchHandler({
    cfg: c,
    client: new MolTrustClient(c, { fetchImpl }),
    logger: logger(),
  });
  const r = await h({ senderId: sender, content: "hi", metadata: { did: sender } }, {});
  return r?.handled === true;
}

describe("trust gate against the /skill/trust-score answer", () => {
  it("before_tool_call blocks a withheld own DID", async () => {
    expect(await toolCall(WITHHELD)).toBe(true);
  });
  it("before_tool_call blocks a withheld counterparty", async () => {
    expect(await toolCall(GOOD, WITHHELD)).toBe(true);
  });
  it("before_tool_call blocks an own DID with trust_score below the threshold", async () => {
    expect(await toolCall(LOW)).toBe(true);
  });
  it("before_tool_call blocks a revoked counterparty (trust_score 0)", async () => {
    expect(await toolCall(GOOD, REVOKED)).toBe(true);
  });
  it("before_tool_call blocks an answer without trust_score", async () => {
    expect(await toolCall(NOFIELD)).toBe(true);
  });
  it("failOpen=true covers lookup failures only, not a withheld score", async () => {
    expect(await toolCall(WITHHELD, undefined, { failOpen: true })).toBe(true);
    expect(await inbound(WITHHELD, { failOpen: true })).toBe(true);
  });
  it("before_dispatch blocks a withheld sender", async () => {
    expect(await inbound(WITHHELD)).toBe(true);
  });
  it("before_dispatch blocks a sender with trust_score below the threshold", async () => {
    expect(await inbound(LOW)).toBe(true);
  });
  it("before_dispatch blocks an answer without trust_score", async () => {
    expect(await inbound(NOFIELD)).toBe(true);
  });
  it("control: trust_score 85 passes both hooks", async () => {
    expect(await toolCall(GOOD)).toBe(false);
    expect(await toolCall(GOOD, GOOD)).toBe(false);
    expect(await inbound(GOOD)).toBe(false);
  });
});
