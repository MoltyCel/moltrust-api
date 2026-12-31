/**
 * An identifier that starts with `did:` is looked up as it stands or refused,
 * for senders and for counterparties (ops DEFEKT-OPENCLAW-DID-1230).
 *
 * The score answers below are the ones GET /skill/trust-score gave on
 * 30.12.2026: a multi-part did:web or did:pkh is answered 200 and withheld, a
 * did:moltrust with anything after its id is answered 400.
 */
import { describe, expect, it, vi } from "vitest";
import { MolTrustClient } from "../src/client.js";
import { makeBeforeDispatchHandler } from "../src/hooks/before-dispatch.js";
import { makeBeforeToolCallHandler } from "../src/hooks/before-tool-call.js";
import { DEFAULT_CONFIG } from "../src/openclaw-types.js";

const GOOD = "did:moltrust:d34ed796a4dc4698";
const GOOD_WEB = "did:web:example.com:agents:alice";
const LOW = "did:moltrust:157224190be24072";
const UNSCORED_WEB = "did:web:example.com:agents:bob";
const PKH = "did:pkh:eip155:8453:0x0000000000000000000000000000000000000001";

function gates(failOpen: boolean) {
  const asked: string[] = [];
  const answer = (did: string) => {
    const scores: Record<string, number> = { [GOOD]: 85, [GOOD_WEB]: 85, [LOW]: 10 };
    if (did in scores) return { status: 200, body: { did, trust_score: scores[did], withheld: false } };
    if (/^did:(web|pkh):[A-Za-z0-9._%:-]+$/.test(did)) {
      return { status: 200, body: { did, trust_score: null, withheld: true } };
    }
    return { status: 400, body: { detail: "Invalid DID format" } };
  };
  const cfg = { ...DEFAULT_CONFIG, minTrustScore: 50, failOpen, cacheTtlMs: 0 };
  const client = new MolTrustClient(cfg, {
    fetchImpl: (async (url: string | URL | Request) => {
      const did = decodeURIComponent(String(url).split("/").pop() ?? "");
      asked.push(did);
      const { status, body } = answer(did);
      return new Response(JSON.stringify(body), { status });
    }) as typeof fetch,
  });
  const logger = { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() };
  const dispatch = makeBeforeDispatchHandler({ cfg, client, logger });
  const toolCall = makeBeforeToolCallHandler({ cfg, client, logger });
  return {
    asked,
    message: async (senderId: string) => (await dispatch({ senderId }, {}))?.handled === true,
    payment: async (params: unknown) => {
      const r = (await toolCall({ toolName: "pay_send", params } as never, {})) as { block?: boolean } | undefined;
      return r?.block === true;
    },
  };
}

const REFUSED = [
  UNSCORED_WEB,
  PKH,
  `${LOW}#key-1`,
  `${LOW}?service=pay`,
  `${LOW}/path`,
  `${GOOD}:other`,
  `${GOOD}#key-1`,
  `${GOOD}@other`,
  `${GOOD},other`,
  `${GOOD}\u00e9`,
  `${GOOD}:`,
  "DID:moltrust:157224190be24072",
  "did:Moltrust:157224190be24072",
  `did:web:${"a".repeat(300)}`,
  "did:moltrust",
  "did:",
];

describe.each([false, true])("identifiers that start with did:, failOpen=%s", (failOpen) => {
  it.each(REFUSED)("refuses a message from %s", async (did) => {
    expect(await gates(failOpen).message(did)).toBe(true);
  });

  it.each(REFUSED)("blocks a payment to %s", async (did) => {
    expect(await gates(failOpen).payment({ to: did })).toBe(true);
  });

  it("refuses a sender with white space around the DID", async () => {
    expect(await gates(failOpen).message(` ${LOW}`)).toBe(true);
    expect(await gates(failOpen).message(`${GOOD}\n`)).toBe(true);
  });

  it("asks for the whole DID and never for a part of it", async () => {
    for (const did of [...REFUSED, GOOD_WEB, GOOD]) {
      const g = gates(failOpen);
      await g.message(did);
      await g.payment({ to: did });
      expect(g.asked.filter((a) => a !== did)).toEqual([]);
    }
  });

  it("lets a multi-part DID with a sufficient score through", async () => {
    const g = gates(failOpen);
    expect(await g.message(GOOD_WEB)).toBe(false);
    expect(await g.payment({ to: GOOD_WEB })).toBe(false);
    expect(g.asked).toEqual([GOOD_WEB, GOOD_WEB]);
  });
});

describe("DIDs inside tool parameters", () => {
  it.each([
    ["nested", { order: { payees: [{ id: LOW }] } }],
    ["as a key", { shares: { [LOW]: 1 } }],
    ["in a sentence", { memo: `For ${LOW}, thanks` }],
    ["after an underscore", { memo: `agent_${LOW}` }],
    ["second in a list", { to: `${GOOD},${LOW}` }],
    ["in embedded JSON", { body: JSON.stringify({ to: LOW }) }],
    ["next to a value JSON cannot hold", { to: LOW, amount: 10n }],
  ])("finds one %s", async (_where, params) => {
    const g = gates(false);
    expect(await g.payment(params)).toBe(true);
    expect(g.asked).toContain(LOW);
  });

  it("finds one in parameters that refer to themselves", async () => {
    const params: Record<string, unknown> = { to: LOW };
    params.self = params;
    expect(await gates(false).payment(params)).toBe(true);
  });

  it.each([
    ["a sentence", { memo: `Paid to ${GOOD}, (see ${GOOD_WEB}); done` }],
    ["a list", { to: `${GOOD},${GOOD_WEB}` }],
    ["embedded JSON", { body: JSON.stringify({ to: GOOD }) }],
    ["the word DID", { memo: `DID: ${GOOD} - what I did: nothing` }],
    ["a word that ends in did:", { memo: "candid:reply" }],
    ["no DID", { to: "0x0000000000000000000000000000000000000001", amount: 1, note: null }],
  ])("passes %s when every DID has a sufficient score", async (_what, params) => {
    expect(await gates(false).payment(params)).toBe(false);
  });
});

describe("senders without a DID", () => {
  it.each(["+41000000000", "alice@example.com", "candid:reply", "@did"])("passes %s without a lookup", async (id) => {
    const g = gates(false);
    expect(await g.message(id)).toBe(false);
    expect(g.asked).toEqual([]);
  });
});

describe("failOpen=true", () => {
  it("still passes a complete DID when the API is down", async () => {
    const cfg = { ...DEFAULT_CONFIG, minTrustScore: 50, failOpen: true, cacheTtlMs: 0 };
    const logger = { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() };
    for (const status of [429, 500, 503]) {
      const client = new MolTrustClient(cfg, {
        fetchImpl: (async () => new Response("no", { status })) as typeof fetch,
      });
      const handler = makeBeforeDispatchHandler({ cfg, client, logger });
      expect(await handler({ senderId: GOOD }, {})).toBeUndefined();
    }
  });
});
