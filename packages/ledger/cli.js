#!/usr/bin/env node
'use strict';
/**
 * moltrust-ledger, the command line tool of the ledger.
 *
 *   moltrust-ledger serve --site shop-eu-1 --jwks jwks.json --ledger ledger.ndjson
 *
 * Exit codes: 0 done; 1 failed; 2 wrong usage.
 */

const { runServe, serveOptions, SERVE_USAGE } = require('./serve-cli');

const USAGE = SERVE_USAGE;

class UsageError extends Error {}

async function main(argv) {
  const [command, ...rest] = argv;
  if (command === '--help' || command === '-h' || command === 'help') {
    process.stdout.write(USAGE);
    return 0;
  }
  try {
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
