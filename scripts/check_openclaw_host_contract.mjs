#!/usr/bin/env node
// Would a current OpenClaw host start this copy of @moltrust/openclaw-plugin,
// keep its tools, and reach a gate that blocks?
//
//   node scripts/check_openclaw_host_contract.mjs <installed package dir>
//
// Origin: 23.12.2026, ops DEFEKT-OPENCLAW-HOST-1223. 2.0.0-alpha.3 blocked when
// its hook functions were called directly, and a current host never called
// them. This check only uses what the host itself would use, by the rules in
// the openclaw package 2026.12.18:
//
//   - no start with the gateway without `activation.onStartup: true`
//     (docs/plugins/manifest/capabilities.md, "activation reference");
//   - a tool counts when it is listed in `contracts.tools` and has execute();
//   - before_tool_call and before_dispatch run for every call and message,
//     inbound_claim only for conversations bound to the plugin
//     (docs/plugins/hooks/reference.md);
//   - a tool of an MCP server is called <server>__<tool>
//     (docs/gateway/tools-invoke-http-api.md).
//
// Then it drives the two gates from register() against a 127.0.0.1 stub shaped
// like GET /skill/trust-score: score 10 and withheld block, score 85 passes.
//
// Then installAllowlist and installBlocklist (ops DEFEKT-OPENCLAW-1224, external
// report 24.12.2026: skills, bundles and packages without a name passed both).
// The before_install events below have the fields OpenClaw 2026.4.24 and
// 2026.12.21 fill in for each kind of install, recorded from their installer.
//
// It cannot see a rule the host adds later; .github/workflows/openclaw-host.yml
// runs the plugin inside npm's latest host every week for that.
//
// Prints `openclaw-host=gates; ...`, `openclaw-host=OPEN <findings>; ...` or
// UNREADABLE. Exit code 0 in all three cases, the invariant compares the text.
import http from "node:http";
import path from "node:path";
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const GOOD = "did:moltrust:probegood00000001";
const LOW = "did:moltrust:probelow000000001";
const WITHHELD = "did:moltrust:probewithheld0001";
const WITHHELD_BODY = { trust_score: null, grade: "N/A", withheld: true, flags: [] };
const BODIES = {
  [GOOD]: { trust_score: 85.0, grade: "A", withheld: false, flags: [] },
  [LOW]: { trust_score: 10.0, grade: "D", withheld: false, flags: [] },
};

// Each kind of install with every name the host gives for it. The blocklist has
// to match any of them, the allowlist has to stop all of them.
const plugin = (plugin, requestedSpecifier) => ({
  targetType: "plugin",
  targetName: plugin.pluginId,
  request: { mode: "install", requestedSpecifier },
  plugin,
});
const INSTALLS = [
  ["a package", plugin({ pluginId: "probe-plugin", packageName: "@probe/pkg" }, "@probe/pkg@1.0.0"), ["@probe/pkg", "probe-plugin"]],
  ["a bundle or a package without a name", plugin({ pluginId: "probe-plugin" }, "/tmp/probe"), ["probe-plugin"]],
  ["a bundle from npm", plugin({ pluginId: "probe-plugin" }, "@probe/pkg@1.0.0"), ["probe-plugin", "@probe/pkg"]],
  ["a skill", { targetType: "skill", targetName: "probe-skill", request: { mode: "install" } }, ["probe-skill"]],
];

async function openInstalls(hookWith) {
  const open = [];
  const other = ["@other/pkg", "other"];
  for (const [what, event, names] of INSTALLS) {
    const blocked = async (lists) => (await (await hookWith(lists))(event, {}))?.block === true;
    for (const name of names) {
      if (!(await blocked({ installBlocklist: [name] }))) open.push(`${what} passes the blocklist by ${name}`);
    }
    if (!(await blocked({ installAllowlist: other }))) open.push(`${what} passes the allowlist`);
    if (await blocked({ installAllowlist: [names[0]] })) open.push(`${what} is blocked while on the allowlist`);
    if (await blocked({ installBlocklist: other })) open.push(`${what} is blocked by other names`);
    if (await blocked({})) open.push(`${what} is blocked without lists`);
  }
  return open;
}

async function verdict(dir) {
  const read = (name) => JSON.parse(readFileSync(path.join(dir, name), "utf8"));
  const pkg = read("package.json");
  const manifest = read("openclaw.plugin.json");
  const open = [];

  if (manifest.activation?.onStartup !== true) {
    open.push("the host does not start it (activation.onStartup is not true)");
  }

  const stub = http.createServer((req, res) => {
    const did = decodeURIComponent(req.url.split("/").pop());
    res.setHeader("content-type", "application/json");
    res.end(JSON.stringify({ did, ...(BODIES[did] ?? WITHHELD_BODY) }));
  });
  await new Promise((r) => stub.listen(0, "127.0.0.1", r));
  try {
    const hooks = {};
    const tools = [];
    const silent = { debug() {}, info() {}, warn() {}, error() {} };
    const { default: register } = await import(pathToFileURL(path.join(dir, pkg.openclaw.extensions[0])));
    register({
      pluginConfig: { minTrustScore: 50, cacheTtlMs: 0, apiUrl: `http://127.0.0.1:${stub.address().port}` },
      logger: silent,
      on: (name, handler) => {
        hooks[name] = handler;
      },
      registerTool: (tool) => {
        tools.push(tool);
      },
    });

    const declared = manifest.contracts?.tools ?? [];
    const dropped = tools
      .filter((t) => !declared.includes(t.name) || typeof t.execute !== "function")
      .map((t) => t.name);
    if (dropped.length) open.push(`the host drops ${dropped.join(", ")} (contracts.tools or execute() missing)`);
    if (!tools.length) open.push("no tool registered");

    const call = (toolName) => (did) => ({ toolName, params: { to: did } });
    const gates = [
      ["pay_send", "before_tool_call", call("pay_send"), (r) => r?.block === true],
      ["wallet__pay_send", "before_tool_call", call("wallet__pay_send"), (r) => r?.block === true],
      ["a message", "before_dispatch", (did) => ({ content: "probe", senderId: did }), (r) => r?.handled === true && Boolean(r.text)],
    ];
    for (const [what, hook, event, blocks] of gates) {
      if (!hooks[hook]) {
        open.push(`no ${hook} hook`);
        continue;
      }
      for (const [label, did] of [["score 10", LOW], ["a withheld score", WITHHELD]]) {
        if (!blocks(await hooks[hook](event(did), {}))) open.push(`${what} passes at ${label}`);
      }
      if (blocks(await hooks[hook](event(GOOD), {}))) open.push(`${what} is blocked at score 85`);
    }

    // register() reads the lists, so each case registers its own copy.
    const installHook = (lists) => {
      let hook;
      register({
        pluginConfig: lists,
        logger: silent,
        on: (name, handler) => {
          if (name === "before_install") hook = handler;
        },
        registerTool() {},
      });
      return hook;
    };
    if (hooks.before_install) open.push(...(await openInstalls(installHook)));
    else open.push("no before_install hook");

    return open.length
      ? `openclaw-host=OPEN ${open.join("; ")}; ${pkg.version}`
      : `openclaw-host=gates; ${tools.length} tools, calls, messages and installs, ${pkg.version}`;
  } finally {
    stub.close();
  }
}

const dir = process.argv[2];
console.log(
  dir
    ? await verdict(path.resolve(dir)).catch((err) => `UNREADABLE: ${err.name} ${String(err.message).split("\n")[0].slice(0, 160)}`)
    : "UNREADABLE: no package directory given",
);
