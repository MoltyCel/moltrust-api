'use strict';
/** `moltrust-ledger serve`: options, start, stop. The service is gateway.js. */

const { parseArgs } = require('node:util');
const { gateway, DEFAULT_PORT, DEFAULT_TIMEOUT_MS } = require('./gateway');
const { retentionDays } = require('./privacy');

const SERVE_USAGE = `usage: moltrust-ledger serve --site <name> --jwks <file> [--ledger <path>]
                             [--host 127.0.0.1] [--port ${DEFAULT_PORT}]
                             [--mode log|enforce] [--timeout-ms ${DEFAULT_TIMEOUT_MS}]
                             [--profile standard|regulated] [--retention-days <n>]
                             [--min-score <n>] [--credential-type <type>]

  --site             your name for this installation, written into every row
  --jwks             the MolTrust key set, a local file
  --ledger           the ledger's sink path; default: $MOLTRUST_LEDGER
  --host, --port     where to listen; the port belongs to the gateway alone
  --mode             log answers every call with 200; enforce denies with 403
  --timeout-ms       limit for one check
  --profile          standard (default) keeps rows 90 days; regulated keeps them
                     184 days, at least six months, and refuses less
  --retention-days   rows older than this are removed every day, 7 to 730
  --min-score, --credential-type
                     policy for --mode enforce, as in requireMolTrust
`;

function wholeNumber(name, text, min, max) {
  if (!/^\d+$/.test(text) || Number(text) < min || Number(text) > max) {
    throw new TypeError(`--${name} must be a whole number from ${min} to ${max}`);
  }
  return Number(text);
}

/** Options for gateway() and listen() from the arguments. Throws TypeError on wrong usage. */
function serveOptions(argv, env) {
  const { values: v } = parseArgs({
    args: argv,
    options: {
      site: { type: 'string' },
      jwks: { type: 'string' },
      ledger: { type: 'string' },
      host: { type: 'string', default: '127.0.0.1' },
      port: { type: 'string', default: String(DEFAULT_PORT) },
      mode: { type: 'string', default: 'log' },
      'timeout-ms': { type: 'string', default: String(DEFAULT_TIMEOUT_MS) },
      profile: { type: 'string' },
      'retention-days': { type: 'string' },
      'min-score': { type: 'string' },
      'credential-type': { type: 'string' },
    },
  });
  const sink = v.ledger || env.MOLTRUST_LEDGER;
  if (!v.site) throw new TypeError('--site is required');
  if (!v.jwks) throw new TypeError('--jwks is required');
  if (!sink) throw new TypeError('--ledger is required (or set MOLTRUST_LEDGER)');
  if (v.mode !== 'log' && v.mode !== 'enforce') throw new TypeError('--mode must be log or enforce');
  const service = {
    sink, mode: v.mode, site: v.site, jwks: v.jwks,
    timeoutMs: wholeNumber('timeout-ms', v['timeout-ms'], 1, 60000),
  };
  if (v.profile !== undefined) service.profile = v.profile;
  if (v['retention-days'] !== undefined) {
    service.retentionDays = wholeNumber('retention-days', v['retention-days'], 7, 730);
  }
  retentionDays(service.retentionDays, service.profile); // wrong pair: say so before listening
  if (v['min-score'] !== undefined) service.minScore = wholeNumber('min-score', v['min-score'], 0, 100);
  if (v['credential-type'] !== undefined) service.credentialType = v['credential-type'];
  return { service, host: v.host, port: wholeNumber('port', v.port, 0, 65535) };
}

/** Runs until SIGTERM or SIGINT, then writes out what is queued and returns 0. */
async function runServe({ service, host, port }) {
  const g = gateway(service);
  const at = await g.listen(port, host);
  process.stderr.write(`moltrust-ledger: ${service.mode} mode on ${at.address}:${at.port}, `
    + `limit ${service.timeoutMs} ms, rows to ${service.sink}, `
    + `kept ${retentionDays(service.retentionDays, service.profile)} days\n`);
  await new Promise((resolve) => {
    process.once('SIGTERM', resolve);
    process.once('SIGINT', resolve);
  });
  await g.close();
  return 0;
}

module.exports = { runServe, serveOptions, SERVE_USAGE };
