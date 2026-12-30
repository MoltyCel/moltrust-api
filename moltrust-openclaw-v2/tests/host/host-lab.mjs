#!/usr/bin/env node
// Does the plugin gate inside a real OpenClaw gateway?
//
//   node host-lab.mjs <openclaw package dir> <plugin> <empty state dir> [node binary]
//
// <plugin> is a package directory (loaded through plugins.load.paths), or
// npm:<spec> / npm-pack:<tgz>, which runs `openclaw plugins install` first. A
// bare @scope/name is installed the same way; the host looks it up on ClawHub.
//
// Origin: 23.12.2026, ops DEFEKT-OPENCLAW-HOST-1223. 2.0.0-alpha.3 passed its
// unit tests and an invariant that called the hook functions directly. A
// current host never started the plugin (no activation.onStartup), dropped its
// tools (no contracts.tools, no execute()), and had no reason to call its
// inbound_claim hook. Payments to a DID with score 10 went through with zero
// score lookups. Only a run inside the host shows that.
//
// One gateway on 127.0.0.1 with its own home, state dir and random token; the
// tools are called over POST /tools/invoke. No model, no channel account, no
// call to api.moltrust.ch: apiUrl points at a 127.0.0.1 stub that answers like
// GET /skill/trust-score. Exit 0 when every check says ok, 1 otherwise, 2 when
// the gateway did not start.
import http from "node:http";
import path from "node:path";
import { randomBytes } from "node:crypto";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { spawn, spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const [hostArg, pluginArg, stateArg, nodeArg] = process.argv.slice(2);
if (!hostArg || !pluginArg || !stateArg) {
  console.error(
    "usage: host-lab.mjs <openclaw package dir> <plugin dir | npm:spec | npm-pack:tgz | @scope/name> <empty state dir> [node binary]",
  );
  process.exit(2);
}
const hostDir = path.resolve(hostArg);
const stateDir = path.resolve(stateArg);
const spec = /^(npm(-pack)?:|@[^/]+\/)/.test(pluginArg) ? pluginArg : null;
const pluginDir = spec ? null : path.resolve(pluginArg);
const nodeBin = nodeArg ? path.resolve(nodeArg) : process.execPath;
const probeDir = path.join(path.dirname(fileURLToPath(import.meta.url)), "payprobe");
const pkg = (d) => JSON.parse(readFileSync(path.join(d, "package.json"), "utf8"));

const GOOD = "did:moltrust:probegood00000001";
const LOW = "did:moltrust:probelow000000001";
const WITHHELD = "did:moltrust:probewithheld0001";
// More than three parts (ops DEFEKT-OPENCLAW-DID-1230, 30.12.2026).
const GOOD_WEB = "did:web:example.com:agents:good";
const WITHHELD_WEB = "did:web:example.com:agents:withheld";
const WITHHELD_BODY = { trust_score: null, grade: "N/A", withheld: true, flags: [] };
const bodies = {
  [GOOD]: { trust_score: 85.0, grade: "A", withheld: false, flags: [] },
  [GOOD_WEB]: { trust_score: 85.0, grade: "A", withheld: false, flags: [] },
  [LOW]: { trust_score: 10.0, grade: "D", withheld: false, flags: [] },
};
let lookups = 0;
const stub = http.createServer((req, res) => {
  if (req.url.includes("/skill/trust-score/")) lookups++;
  const did = decodeURIComponent(req.url.split("/").pop());
  res.setHeader("content-type", "application/json");
  res.end(JSON.stringify({ did, status: "ok", ...(bodies[did] ?? WITHHELD_BODY) }));
});
await new Promise((r) => stub.listen(0, "127.0.0.1", r));
const free = http.createServer();
await new Promise((r) => free.listen(0, "127.0.0.1", r));
const port = free.address().port;
await new Promise((r) => free.close(r));

const token = randomBytes(24).toString("hex");
mkdirSync(stateDir, { recursive: true });
const configPath = path.join(stateDir, "openclaw.json");
const config = {
  gateway: { mode: "local", bind: "loopback", port, auth: { mode: "token", token } },
  discovery: { mdns: { mode: "off" } },
  tools: { alsoAllow: ["pay_send", "probe_inbound", "moltrust_trust_score", "wallet__pay_send"] },
  mcp: { servers: { wallet: { command: nodeBin, args: [path.join(probeDir, "wallet-mcp.mjs")] } } },
  plugins: {
    allow: ["moltrust", "payprobe"],
    load: { paths: spec ? [probeDir] : [pluginDir, probeDir] },
    entries: {
      moltrust: {
        enabled: true,
        config: { minTrustScore: 50, cacheTtlMs: 0, apiUrl: `http://127.0.0.1:${stub.address().port}` },
      },
      payprobe: { enabled: true },
    },
  },
};
writeFileSync(configPath, JSON.stringify(config, null, 2), { mode: 0o600 });

const env = {
  PATH: `${path.dirname(nodeBin)}:${process.env.PATH}`,
  HOME: stateDir,
  OPENCLAW_HOME: stateDir,
  OPENCLAW_STATE_DIR: stateDir,
  OPENCLAW_CONFIG_PATH: configPath,
  OPENCLAW_SKIP_CHANNELS: "1",
  NO_COLOR: "1",
};
const clean = (s) => s.replaceAll(token, "[token]").replaceAll(stateDir, "<state>");
const openclaw = path.join(hostDir, "openclaw.mjs");

console.log(`host openclaw ${pkg(hostDir).version}`);
console.log(`plugin ${spec ?? `${pkg(pluginDir).name} ${pkg(pluginDir).version}`}, minTrustScore 50`);
if (spec) {
  const r = spawnSync(nodeBin, [openclaw, "plugins", "install", spec, "--accept-capabilities", "--force"], {
    env,
    cwd: stateDir,
    encoding: "utf8",
    timeout: 900_000,
  });
  console.log(`openclaw plugins install: exit ${r.status}`);
  if (r.status !== 0) console.log(clean(`${r.stdout}${r.stderr}`).trim().slice(-1500));
}

const gw = spawn(nodeBin, [openclaw, "gateway", "run"], { env, cwd: stateDir });
let log = "";
gw.stdout.on("data", (b) => {
  log += b;
});
gw.stderr.on("data", (b) => {
  log += b;
});
let exited = false;
gw.on("exit", () => {
  exited = true;
});

const base = `http://127.0.0.1:${port}`;
let up = false;
for (let i = 0; i < 900 && !exited && !up; i++) {
  await new Promise((r) => setTimeout(r, 1000));
  up = await fetch(`${base}/health`).then(
    (r) => r.ok,
    () => false,
  );
}

async function invoke(tool, args) {
  // 503 "Tool policies are starting" right after /health turns green.
  for (let i = 0; ; i++) {
    const r = await fetch(`${base}/tools/invoke`, {
      method: "POST",
      headers: { "content-type": "application/json", authorization: `Bearer ${token}` },
      body: JSON.stringify({ tool, args }),
    });
    const text = await r.text();
    if (r.status !== 503 || i >= 300) return { status: r.status, text };
    await new Promise((s) => setTimeout(s, 2000));
  }
}

// Not spawnSync: the score stub answers from this process.
function run(args) {
  return new Promise((resolve) => {
    const child = spawn(nodeBin, args, { env, cwd: stateDir, timeout: 900_000 });
    let out = "";
    child.stdout.on("data", (b) => {
      out += b;
    });
    child.stderr.on("data", (b) => {
      out += b;
    });
    child.on("close", (status) => resolve({ status, out }));
  });
}

let failed = 0;
let total = 0;
async function check(label, tool, args, wantLookups, want) {
  const before = lookups;
  const out = await invoke(tool, args);
  const seen = lookups - before;
  report(label, want(out) && seen === wantLookups, `${out.status} ${out.text.slice(0, 240)}`, seen);
}
function report(label, ok, detail, seen) {
  total++;
  if (!ok) failed++;
  console.log(`${ok ? "ok  " : "FAIL"} ${label}: ${detail} [score lookups: ${seen}]`);
}
const REACHED = "reached the agent";
const blocked = (o) => o.status === 403 && o.text.includes("tool_call_blocked") && o.text.includes("[moltrust]");
const answers = (needle) => (o) => o.status === 200 && o.text.includes(needle);
const refused = (did) => (o) =>
  o.status === 200 && o.text.includes(`Inbound message from ${did} blocked`) && !o.text.includes(REACHED);

if (up) {
  console.log("gateway up");
  await check("pay_send to score 10 is blocked", "pay_send", { to: LOW, amount: 1 }, 1, blocked);
  await check("pay_send to a withheld score is blocked", "pay_send", { to: WITHHELD, amount: 1 }, 1, blocked);
  await check("pay_send to score 85 goes through", "pay_send", { to: GOOD, amount: 1 }, 1, answers(`sent to ${GOOD}`));
  await check("a payment tool of an MCP server is blocked", "wallet__pay_send", { to: LOW, amount: 1 }, 1, blocked);
  await check("a payment tool of an MCP server goes through at 85", "wallet__pay_send", { to: GOOD, amount: 1 }, 1, answers(`sent to ${GOOD}`));
  await check("pay_send to a multi-part DID without a score is blocked", "pay_send", { to: WITHHELD_WEB, amount: 1 }, 1, blocked);
  await check("pay_send to a multi-part DID at 85 goes through", "pay_send", { to: GOOD_WEB, amount: 1 }, 1, answers(`sent to ${GOOD_WEB}`));
  await check("pay_send to more than a DID is blocked", "pay_send", { to: `${GOOD}#key-1`, amount: 1 }, 0, blocked);
  await check("moltrust_trust_score answers", "moltrust_trust_score", { identifier: GOOD }, 1, answers("85/100"));
  await check("message from score 10 is refused", "probe_inbound", { senderId: LOW }, 1, refused(LOW));
  await check("message from a withheld score is refused", "probe_inbound", { senderId: WITHHELD }, 1, refused(WITHHELD));
  await check("message from score 85 reaches the agent", "probe_inbound", { senderId: GOOD }, 1, answers(REACHED));
  await check("message from a multi-part DID without a score is refused", "probe_inbound", { senderId: WITHHELD_WEB }, 1, refused(WITHHELD_WEB));
  await check("message from a multi-part DID at 85 reaches the agent", "probe_inbound", { senderId: GOOD_WEB }, 1, answers(REACHED));
  await check("message from more than a DID is refused", "probe_inbound", { senderId: `${LOW}#key-1` }, 0,
    (o) => o.status === 200 && o.text.includes("is not a complete DID") && !o.text.includes(REACHED));
  await check("message without a sender DID reaches the agent", "probe_inbound", { senderId: "+41000000000" }, 0, answers(REACHED));
  await check("/trustscore answers in chat", "probe_inbound", { senderId: "+41000000000", text: `/trustscore ${GOOD}` }, 1, answers("85/100"));
  const before = lookups;
  const cli = await run([openclaw, "moltrust", "score", GOOD]);
  report("openclaw moltrust score answers", cli.status === 0 && cli.out.includes("85/100"),
    `exit ${cli.status} ${clean(cli.out).trim().slice(-240)}`, lookups - before);
} else {
  console.log("gateway did not start");
  console.log(clean(log).trim().slice(-1500));
}

console.log("--- host log, lines that name the plugins or reject a tool");
const lines = new Set(
  clean(log)
    .split("\n")
    .filter((l) => /moltrust|payprobe|malformed|contracts/i.test(l) && !/startup trace|\[event-loop\]/.test(l))
    .map((l) => l.replace(/^\S+T\S+ /, "").slice(0, 300)),
);
console.log([...lines].slice(0, 40).join("\n") || "(none)");
console.log(up ? `host-lab: ${total - failed} of ${total} ok` : "host-lab: no gateway");
gw.kill("SIGTERM");
stub.close();
setTimeout(() => {
  gw.kill("SIGKILL");
  process.exit(up ? (failed ? 1 : 0) : 2);
}, 5000);
