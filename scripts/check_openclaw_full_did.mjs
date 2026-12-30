#!/usr/bin/env node
// Does this copy of @moltrust/openclaw-plugin look up every identifier that
// starts with `did:` as it stands, or refuse it?
//
//   node scripts/check_openclaw_full_did.mjs <installed package dir>
//
// Origin: 30.12.2026, ops DEFEKT-OPENCLAW-DID-1230. ClawHub's security audit of
// 2.0.0-alpha.4 reported that a sender DID with more than three parts gets no
// score lookup.
//
// Drives before_dispatch and before_tool_call from register() against a
// 127.0.0.1 stub that answers like GET /skill/trust-score did that day: 85 for
// two known DIDs, 200 and withheld for other did:web and did:pkh, 400 for the
// rest. Every case runs with failOpen false and true. A case is open when the
// identifier passes, or when the plugin asks for anything but the identifier it
// was given. Two DIDs with score 85 and a phone number have to pass, so a gate
// that refuses everybody does not count as a working one.
//
// Prints `openclaw-did=full; ...`, `openclaw-did=OPEN <findings>; ...` or
// UNREADABLE. Exit code 0 in all three cases, the invariant compares the text.
import http from "node:http";
import path from "node:path";
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const GOOD = "did:moltrust:d34ed796a4dc4698";
const GOOD_WEB = "did:web:example.com:agents:alice";
const REFUSED = [
  "did:web:example.com:agents:bob",
  "did:pkh:eip155:8453:0x0000000000000000000000000000000000000001",
  `${GOOD}#key-1`,
  `${GOOD}:other`,
  "DID:moltrust:d34ed796a4dc4698",
];

function answer(did) {
  if (did === GOOD || did === GOOD_WEB) return [200, { did, trust_score: 85.0, withheld: false }];
  if (/^did:(web|pkh):[A-Za-z0-9._%:-]+$/.test(did)) return [200, { did, trust_score: null, withheld: true }];
  return [400, { detail: "Invalid DID format" }];
}

async function verdict(dir) {
  const pkg = JSON.parse(readFileSync(path.join(dir, "package.json"), "utf8"));
  const { default: register } = await import(pathToFileURL(path.join(dir, pkg.openclaw.extensions[0])));
  let asked = [];
  const stub = http.createServer((req, res) => {
    const did = decodeURIComponent(req.url.split("/").pop());
    asked.push(did);
    const [status, body] = answer(did);
    res.writeHead(status, { "content-type": "application/json" });
    res.end(JSON.stringify(body));
  });
  await new Promise((r) => stub.listen(0, "127.0.0.1", r));
  try {
    const open = [];
    let cases = 0;
    for (const failOpen of [false, true]) {
      const hooks = {};
      register({
        pluginConfig: { minTrustScore: 50, failOpen, cacheTtlMs: 0, apiUrl: `http://127.0.0.1:${stub.address().port}` },
        logger: { debug() {}, info() {}, warn() {}, error() {} },
        on: (name, handler) => {
          hooks[name] = handler;
        },
        registerTool() {},
      });
      const gates = {
        "message from": async (id) => (await hooks.before_dispatch({ content: "probe", senderId: id }, {}))?.handled === true,
        "payment to": async (id) => (await hooks.before_tool_call({ toolName: "pay_send", params: { to: id } }, {}))?.block === true,
      };
      for (const [what, stops] of Object.entries(gates)) {
        for (const id of [...REFUSED, GOOD, GOOD_WEB, "+41000000000"]) {
          cases++;
          asked = [];
          const stopped = await stops(id);
          const label = `${what} ${id} (failOpen ${failOpen})`;
          if (stopped !== REFUSED.includes(id)) open.push(`${label} ${stopped ? "is blocked" : "passes"}`);
          else if (asked.some((a) => a !== id)) open.push(`${label} is looked up as ${asked.find((a) => a !== id)}`);
        }
      }
    }
    return open.length
      ? `openclaw-did=OPEN ${open.length} of ${cases}: ${open.join("; ")}; ${pkg.version}`
      : `openclaw-did=full; ${cases} cases, ${pkg.version}`;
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
