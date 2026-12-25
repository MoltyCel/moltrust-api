#!/usr/bin/env node
'use strict';
/**
 * moltrust-ledger, the command line tool of the ledger.
 *
 *   moltrust-ledger export --from 2026-12-01 --to 2026-12-31 --format csv \
 *     --ledger /var/lib/moltrust/ledger.ndjson --out december.csv
 *   moltrust-ledger serve --site shop-eu-1 --jwks jwks.json --ledger ledger.ndjson
 *   moltrust-ledger erase --did did:web:agent.example --ledger ...
 *   moltrust-ledger purge --retention-days 90 --ledger ...
 *   moltrust-ledger verify-chain --ledger ...
 *
 * Exit codes: 0 done; 1 failed, or the chain does not hold; 2 wrong usage;
 * 3 done, but the ledger contains lines that are not readable rows. They are
 * missing from an export, and `erase` and `purge` could not look into them.
 */

const fs = require('fs');
const { parseArgs } = require('node:util');
const { exportCsv, parsePeriod } = require('./export');
const { runServe, serveOptions, SERVE_USAGE } = require('./serve-cli');
const { purge, erase, verifyChain } = require('./privacy');

const USAGE = `usage: moltrust-ledger export --from <limit> --to <limit> [--format csv]
                              [--ledger <path>] [--out <file>]

       moltrust-ledger erase (--did <did> | --ip-net <net> | --payer <0x...>)
                             [--include-path] [--ledger <path>]
       moltrust-ledger purge (--retention-days <7..730> | --profile <name>) [--ledger <path>]
       moltrust-ledger verify-chain [--expect <hash>] [--ledger <path>]

  --ledger       the ledger's sink path; default: $MOLTRUST_LEDGER

export
  --from, --to   YYYY-MM-DD (the whole UTC day, --to included) or a timestamp
                 with Z or an offset (--to excluded)
  --format       csv
  --out          a new file; default: standard output

erase            removes the rows of one caller and records that it did
  --did          rows identified by this DID, or naming it
  --ip-net       an IPv4 /24 or IPv6 /64, or an address in it
  --payer        the paying address
  --include-path also rows of other callers with the DID or address in the path

purge            removes the rows older than this many days
  --profile      standard (90 days) or regulated (184 days); with it,
                 --retention-days may not be shorter than the profile allows
verify-chain     checks that no row was changed or removed without a record
  --expect       a head printed earlier; it must still be part of the chain

${SERVE_USAGE}`;

class UsageError extends Error {}

function parse(argv, options) {
  let values;
  try {
    ({ values } = parseArgs({
      args: argv, options: Object.assign({ ledger: { type: 'string' } }, options),
    }));
  } catch (err) {
    throw new UsageError(err.message);
  }
  values.ledger = values.ledger || process.env.MOLTRUST_LEDGER;
  if (!values.ledger) throw new UsageError('--ledger is required (or set MOLTRUST_LEDGER)');
  return values;
}

/** Options are checked before anything is read; what is wrong there is usage. */
async function usage(promise) {
  try {
    return await promise;
  } catch (err) {
    throw err instanceof TypeError ? new UsageError(err.message) : err;
  }
}

function unreadableNote({ unreadable }) {
  if (!unreadable) return 0;
  process.stderr.write(`${unreadable} lines are not readable rows; the command could not look into them\n`);
  return 3;
}

async function runErase(argv) {
  const v = parse(argv, {
    did: { type: 'string' },
    'ip-net': { type: 'string' },
    payer: { type: 'string' },
    'include-path': { type: 'boolean', default: false },
  });
  const result = await usage(erase({
    ledger: v.ledger, did: v.did, ipNet: v['ip-net'], payer: v.payer, includePath: v['include-path'],
  }));
  process.stdout.write(`${result.rows} rows erased\n`);
  if (result.inPath) {
    process.stderr.write(`${result.inPath} rows of other callers have it in their path and were `
      + 'kept; --include-path erases them too\n');
  }
  return unreadableNote(result);
}

async function runPurge(argv) {
  const v = parse(argv, { 'retention-days': { type: 'string' }, profile: { type: 'string' } });
  const days = v['retention-days'];
  if (days === undefined && v.profile === undefined) {
    throw new UsageError('--retention-days or --profile is required');
  }
  const result = await usage(purge({
    ledger: v.ledger, profile: v.profile, retentionDays: days === undefined ? undefined : Number(days),
  }));
  process.stdout.write(`${result.rows} rows removed\n`);
  return unreadableNote(result);
}

async function runVerify(argv) {
  const v = parse(argv, { expect: { type: 'string' } });
  const r = await usage(verifyChain({ ledger: v.ledger, expect: v.expect }));
  process.stdout.write(`${r.ok ? 'OK' : 'NOT OK'}: ${r.rows} rows, ${r.erased} erased, `
    + `${r.controls} erasure and retention rows\nhead ${r.head || 'none'}\n`);
  for (const p of r.problems) {
    process.stdout.write(`${p.code}${p.at ? ` at ${p.at}` : ''}: ${p.detail}\n`);
  }
  if (r.problemCount > r.problems.length) {
    process.stdout.write(`${r.problemCount - r.problems.length} more\n`);
  }
  return r.ok ? 0 : 1;
}

async function runExport(argv) {
  const values = parse(argv, {
    from: { type: 'string' },
    to: { type: 'string' },
    format: { type: 'string', default: 'csv' },
    out: { type: 'string' },
  });
  const { ledger } = values;
  if (!values.from || !values.to) throw new UsageError('--from and --to are required');
  if (values.format !== 'csv') throw new UsageError(`--format ${values.format}: only csv is supported`);
  try {
    parsePeriod(values.from, values.to);
  } catch (err) {
    throw new UsageError(`--${err.message}`);
  }

  let out = process.stdout;
  if (values.out !== undefined) {
    // 'wx': an export never overwrites anything, least of all the ledger.
    const handle = await fs.promises.open(values.out, 'wx', 0o640);
    out = handle.createWriteStream();
  }
  // Every write is awaited in exportCsv; this only keeps the event handled.
  out.on('error', () => {});

  let result;
  try {
    result = await exportCsv({ ledger, from: values.from, to: values.to, out });
    if (out !== process.stdout) {
      await new Promise((resolve, reject) => {
        out.once('error', reject);
        out.end(resolve);
      });
    }
  } catch (err) {
    if (out !== process.stdout) {
      // Half an export must not look like a whole one.
      out.destroy();
      await fs.promises.unlink(values.out).catch(() => {});
    }
    // The reader of the pipe has seen enough (`| head`).
    if (out === process.stdout && err.code === 'EPIPE') return 0;
    throw err;
  }
  process.stderr.write(`${result.rows} rows exported\n`);
  if (result.unreadable) {
    process.stderr.write(`${result.unreadable} lines are not readable rows and are missing `
      + `from the export, first at:\n${result.unreadableAt.map((p) => `  ${p}\n`).join('')}`);
    return 3;
  }
  return 0;
}

async function serve(argv) {
  let options;
  try {
    options = serveOptions(argv, process.env);
  } catch (err) {
    throw new UsageError(err.message);
  }
  return runServe(options);
}

const COMMANDS = {
  export: runExport, serve, erase: runErase, purge: runPurge, 'verify-chain': runVerify,
};

async function main(argv) {
  const [command, ...rest] = argv;
  if (command === '--help' || command === '-h' || command === 'help') {
    process.stdout.write(USAGE);
    return 0;
  }
  try {
    if (Object.hasOwn(COMMANDS, command || '')) return await COMMANDS[command](rest);
    throw new UsageError(command ? `unknown command ${command}` : 'a command is required');
  } catch (err) {
    process.stderr.write(`moltrust-ledger: ${err.message}\n`);
    if (!(err instanceof UsageError)) return 1;
    process.stderr.write(USAGE);
    return 2;
  }
}

main(process.argv.slice(2)).then((code) => { process.exitCode = code; });
