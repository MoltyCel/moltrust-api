/**
 * What a current OpenClaw host demands before it runs any of this plugin.
 *
 * Origin: 23.12.2026, ops DEFEKT-OPENCLAW-HOST-1223. Under OpenClaw 2026.12.18
 * the published 2.0.0-alpha.3 was installed and never started, so nothing was
 * gated. The other suites call the hook handlers directly and stayed green.
 *
 * These cases go through register() and apply the host's rules to what it
 * hands over (docs in the openclaw package, 2026.12.18):
 *   - plugins/manifest/capabilities.md, "activation reference": no
 *     `activation.onStartup: true`, no start with the gateway;
 *   - same file, "contracts reference": every registered tool is listed in
 *     `contracts.tools`;
 *   - plugins/building-plugins.md: a tool has `execute(id, params)` and returns
 *     `{ content, details }`; the host drops a tool without it as malformed;
 *   - plugins/hooks/reference.md: `inbound_claim` runs only for conversations
 *     bound to the plugin, `before_dispatch` for every inbound message.
 * tests/host/host-lab.mjs proves the same inside a running gateway.
 */
import { readFileSync } from "node:fs";
import { describe, expect, it, vi } from "vitest";
import register from "../src/index.js";

const read = (name: string) =>
  JSON.parse(readFileSync(new URL(`../${name}`, import.meta.url), "utf8"));
const manifest = read("openclaw.plugin.json");
const pkg = read("package.json");

const LOW = "did:moltrust:probelow000000001";
const GOOD = "did:moltrust:probegood00000001";

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Any = any;

function start(config: Record<string, unknown> = {}) {
  const hooks = new Map<string, Any>();
  const tools = new Map<string, Any>();
  const logger = { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() };
  register({
    pluginConfig: config,
    logger,
    on: (name: string, handler: Any) => hooks.set(name, handler),
    registerTool: (tool: Any) => tools.set(tool.name, tool),
  } as Any);
  return { hooks, tools, logger };
}

function answerScores() {
  return vi.spyOn(globalThis, "fetch").mockImplementation(async (url: Any) => {
    const did = decodeURIComponent(String(url).split("/").pop() ?? "");
    const trust_score = did === GOOD ? 85 : 10;
    return new Response(JSON.stringify({ did, trust_score, grade: "X", withheld: false, flags: [] }));
  });
}

describe("OpenClaw host contract", () => {
  it("starts with the gateway", () => {
    expect(manifest.activation?.onStartup).toBe(true);
  });

  it("declares exactly the tools it registers", () => {
    const { tools } = start();
    expect([...(manifest.contracts?.tools ?? [])].sort()).toEqual([...tools.keys()].sort());
    expect(tools.size).toBeGreaterThan(0);
  });

  it("gives every tool an execute() that returns content and details", async () => {
    const fetchSpy = answerScores();
    try {
      for (const tool of start().tools.values()) {
        expect(typeof tool.execute, `${tool.name}.execute`).toBe("function");
        const result = await tool.execute("call-1", {});
        expect(result.content[0].type).toBe("text");
        expect(typeof result.content[0].text).toBe("string");
        expect(result).toHaveProperty("details");
      }
    } finally {
      fetchSpy.mockRestore();
    }
  });

  it("answers moltrust_trust_score through execute()", async () => {
    const fetchSpy = answerScores();
    try {
      const result = await start().tools.get("moltrust_trust_score").execute("call-1", { identifier: GOOD });
      expect(result.content[0].text).toContain("85/100");
    } finally {
      fetchSpy.mockRestore();
    }
  });

  it("gates messages on before_dispatch, which the host calls for every message", async () => {
    const fetchSpy = answerScores();
    try {
      const { hooks } = start({ minTrustScore: 50 });
      expect([...hooks.keys()]).not.toContain("inbound_claim");
      const gate = hooks.get("before_dispatch");
      const blocked = await gate({ content: "hi", channel: "a2a", senderId: LOW }, {});
      expect(blocked).toMatchObject({ handled: true });
      // The host sends `text`; the `reply` of inbound_claim is not read here.
      expect(blocked.text).toContain(LOW);
      expect(await gate({ content: "hi", channel: "a2a", senderId: GOOD }, {})).toBeUndefined();
    } finally {
      fetchSpy.mockRestore();
    }
  });

  it("states the oldest host it was tested on, so an older one refuses the install", () => {
    expect(pkg.openclaw.compat?.pluginApi).toMatch(/^>=2026\.\d+\.\d+$/);
    expect(pkg.openclaw.build?.openclawVersion).toMatch(/^2026\.\d+\.\d+$/);
  });

  it("carries one version in package.json and the manifest", () => {
    expect(manifest.version).toBe(pkg.version);
  });
});
