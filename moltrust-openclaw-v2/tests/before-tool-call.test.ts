import { describe, expect, it, vi } from "vitest";
import { makeBeforeToolCallHandler } from "../src/hooks/before-tool-call.js";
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

type Block = { block?: boolean; blockReason?: string };

describe("before_tool_call", () => {
  it("skips moltrust_* own tools (no recursion)", async () => {
    const h = makeBeforeToolCallHandler({
      cfg: {
        ...DEFAULT_CONFIG,
        minTrustScore: 50,
        agentDid: "did:moltrust:self",
      },
      client: makeClient({ "did:moltrust:self": 5 }),
      logger: stubLogger(),
    });
    const r = await h({ toolName: "moltrust_verify", params: {} }, {});
    expect(r).toBeUndefined();
  });

  it("skips non-sensitive tools when gateAllTools=false", async () => {
    const h = makeBeforeToolCallHandler({
      cfg: {
        ...DEFAULT_CONFIG,
        minTrustScore: 50,
        agentDid: "did:moltrust:self",
      },
      client: makeClient({ "did:moltrust:self": 5 }),
      logger: stubLogger(),
    });
    const r = await h({ toolName: "safe_tool", params: {} }, {});
    expect(r).toBeUndefined();
  });

  it("skips entirely when minTrustScore<=0 (opt-in)", async () => {
    const h = makeBeforeToolCallHandler({
      cfg: {
        ...DEFAULT_CONFIG,
        agentDid: "did:moltrust:self",
      },
      client: makeClient({ "did:moltrust:self": 5 }),
      logger: stubLogger(),
    });
    const r = await h({ toolName: "pay_send", params: {} }, {});
    expect(r).toBeUndefined();
  });

  it("blocks sensitive call when own DID below threshold", async () => {
    const h = makeBeforeToolCallHandler({
      cfg: {
        ...DEFAULT_CONFIG,
        minTrustScore: 50,
        agentDid: "did:moltrust:self",
      },
      client: makeClient({ "did:moltrust:self": 10 }),
      logger: stubLogger(),
    });
    const r = (await h({ toolName: "pay_send", params: { to: "X" } }, {})) as
      | Block
      | undefined;
    expect(r?.block).toBe(true);
    expect(r?.blockReason).toContain("did:moltrust:self");
  });

  it("blocks when counterparty DID in params is below threshold", async () => {
    const h = makeBeforeToolCallHandler({
      cfg: {
        ...DEFAULT_CONFIG,
        minTrustScore: 50,
        agentDid: "did:moltrust:self",
      },
      client: makeClient({
        "did:moltrust:self": 90,
        "did:moltrust:bad": 10,
      }),
      logger: stubLogger(),
    });
    const r = (await h(
      {
        toolName: "pay_send",
        params: { to: "did:moltrust:bad", amount: 100 },
      },
      {},
    )) as Block | undefined;
    expect(r?.block).toBe(true);
    expect(r?.blockReason).toContain("did:moltrust:bad");
  });

  it("passes when both own and counterparty meet threshold", async () => {
    const h = makeBeforeToolCallHandler({
      cfg: {
        ...DEFAULT_CONFIG,
        minTrustScore: 50,
        agentDid: "did:moltrust:self",
      },
      client: makeClient({
        "did:moltrust:self": 90,
        "did:moltrust:peer": 80,
      }),
      logger: stubLogger(),
    });
    const r = await h(
      { toolName: "pay_send", params: { to: "did:moltrust:peer" } },
      {},
    );
    expect(r).toBeUndefined();
  });

  it("gateAllTools=true gates non-prefix tools too", async () => {
    const h = makeBeforeToolCallHandler({
      cfg: {
        ...DEFAULT_CONFIG,
        minTrustScore: 50,
        gateAllTools: true,
        agentDid: "did:moltrust:self",
      },
      client: makeClient({ "did:moltrust:self": 10 }),
      logger: stubLogger(),
    });
    const r = (await h({ toolName: "innocent_tool", params: {} }, {})) as
      | Block
      | undefined;
    expect(r?.block).toBe(true);
  });

  // The host names an MCP server's tool <server>__<tool>. Up to 2.0.0-alpha.3
  // the prefixes were compared with the whole name, so no MCP payment tool was
  // gated (ops DEFEKT-OPENCLAW-HOST-1223).
  it.each(["wallet__pay_send", "moltrust_wallet__pay_send", "x402_pay__send", "my__wallet__pay_send"])(
    "gates the payment tool %s",
    async (toolName) => {
      const h = makeBeforeToolCallHandler({
        cfg: { ...DEFAULT_CONFIG, minTrustScore: 50 },
        client: makeClient({ "did:moltrust:bad": 10 }),
        logger: stubLogger(),
      });
      const r = (await h({ toolName, params: { to: "did:moltrust:bad" } }, {})) as Block | undefined;
      expect(r?.block).toBe(true);
    },
  );

  it.each(["wallet__balance", "wallet__repay_plan", "display_pay_history"])(
    "leaves %s alone",
    async (toolName) => {
      const h = makeBeforeToolCallHandler({
        cfg: { ...DEFAULT_CONFIG, minTrustScore: 50 },
        client: makeClient({ "did:moltrust:bad": 10 }),
        logger: stubLogger(),
      });
      expect(await h({ toolName, params: { to: "did:moltrust:bad" } }, {})).toBeUndefined();
    },
  );

  it("fails CLOSED by default on lookup error (blocks the call)", async () => {
    const logger = stubLogger();
    const h = makeBeforeToolCallHandler({
      cfg: {
        ...DEFAULT_CONFIG,
        minTrustScore: 50,
        agentDid: "did:moltrust:unknown",
      },
      client: makeClient({}),
      logger,
    });
    const r = (await h({ toolName: "pay_send", params: {} }, {})) as
      | Block
      | undefined;
    expect(r?.block).toBe(true);
    expect(r?.blockReason).toContain("failOpen=false");
    expect(logger.warn).toHaveBeenCalledWith(
      expect.stringContaining("lookup failed"),
    );
  });

  it("fails OPEN when failOpen=true is explicitly set (allows the call)", async () => {
    const logger = stubLogger();
    const h = makeBeforeToolCallHandler({
      cfg: {
        ...DEFAULT_CONFIG,
        minTrustScore: 50,
        agentDid: "did:moltrust:unknown",
        failOpen: true,
      },
      client: makeClient({}),
      logger,
    });
    const r = await h({ toolName: "pay_send", params: {} }, {});
    expect(r).toBeUndefined();
    expect(logger.warn).toHaveBeenCalledWith(
      expect.stringContaining("failOpen=true"),
    );
  });

  it("fails CLOSED on counterparty lookup error (default)", async () => {
    const logger = stubLogger();
    const h = makeBeforeToolCallHandler({
      cfg: {
        ...DEFAULT_CONFIG,
        minTrustScore: 50,
        agentDid: "did:moltrust:self",
      },
      client: makeClient({ "did:moltrust:self": 90 }),
      logger,
    });
    const r = (await h(
      {
        toolName: "pay_send",
        params: { to: "did:moltrust:unknown" },
      },
      {},
    )) as Block | undefined;
    expect(r?.block).toBe(true);
    expect(r?.blockReason).toContain("counterparty");
    expect(r?.blockReason).toContain("failOpen=false");
  });

  it("combinatorial: own DID OK + counterparty lookup fails + failOpen=true → ALLOW", async () => {
    const logger = stubLogger();
    const h = makeBeforeToolCallHandler({
      cfg: {
        ...DEFAULT_CONFIG,
        minTrustScore: 50,
        agentDid: "did:moltrust:self",
        failOpen: true,
      },
      client: makeClient({ "did:moltrust:self": 90 }),
      logger,
    });
    const r = await h(
      {
        toolName: "pay_send",
        params: { to: "did:moltrust:unknown" },
      },
      {},
    );
    expect(r).toBeUndefined();
    expect(logger.warn).toHaveBeenCalledWith(
      expect.stringContaining(
        "counterparty did:moltrust:unknown lookup failed (failOpen=true",
      ),
    );
  });
});
