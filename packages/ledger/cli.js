#!/usr/bin/env node
'use strict';
/**
 * moltrust-ledger, the command line tool of the ledger:
 *
 *   moltrust-ledger export --from 2026-12-01 --to 2026-12-31 --format csv \
 *     --ledger /var/lib/moltrust/ledger.ndjson --out december.csv
 *   moltrust-ledger serve --site shop-eu-1 --jwks jwks.json --ledger ledger.ndjson
 *
 * Exit codes: 0 done; 1 failed; 2 wrong usage; 3 done, but the ledger contains
 * lines that are not readable rows and are missing from the export.
 */

const fs = require('fs');
const { parseArgs } = require('node:util');
const { exportCsv, parsePeriod } = require('./export');
const { runServe, serveOptions, SERVE_USAGE } = require('./serve-cli');

const USAGE = `usage: moltrust-ledger export --from <limit> --to <limit> [--format csv]
                              [--ledger <path>] [--out <file>]

  --from, --to   YYYY-MM-DD (the whole UTC day, --to included) or a timestamp
                 with Z or an offset (--to excluded)
  --format       csv
  --ledger       the ledger's sink path; default: $MOLTRUST_LEDGER
  --out          a new file; default: standard output

${SERVE_USAGE}`;

class UsageError extends Error {}

async function runExport(argv) {
  let values;
  try {
    ({ values } = parseArgs({
      args: argv,
      options: {
        from: { type: 'string' },
        to: { type: 'string' },
        format: { type: 'string', default: 'csv' },
        ledger: { type: 'string' },
        out: { type: 'string' },
      },
    }));
  } catch (err) {
    throw new UsageError(err.message);
  }
  const ledger = values.ledger || process.env.MOLTRUST_LEDGER;
  if (!values.from || !values.to) throw new UsageError('--from and --to are required');
  if (values.format !== 'csv') throw new UsageError(`--format ${values.format}: only csv is supported`);
  if (!ledger) throw new UsageError('--ledger is required (or set MOLTRUST_LEDGER)');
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

async function main(argv) {
  const [command, ...rest] = argv;
  if (command === '--help' || command === '-h' || command === 'help') {
    process.stdout.write(USAGE);
    return 0;
  }
  try {
    if (command === 'export') return await runExport(rest);
    if (command === 'serve') {
      let options;
      try {
        options = serveOptions(rest, process.env);
      } catch (err) {
        throw new UsageError(err.message);
      }
      return await runServe(options);
    }
    throw new UsageError(command ? `unknown command ${command}` : 'a command is required');
  } catch (err) {
    process.stderr.write(`moltrust-ledger: ${err.message}\n`);
    if (!(err instanceof UsageError)) return 1;
    process.stderr.write(USAGE);
    return 2;
  }
}

main(process.argv.slice(2)).then((code) => { process.exitCode = code; });
