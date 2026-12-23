'use strict';
/**
 * gateway-worker.js with a gate that misbehaves on request, for the tests:
 *
 *   x-test-block-ms: n   blocks the worker's thread for n ms inside decide()
 *   x-test-crash: 1      throws outside every catch, which ends the worker
 *
 * Blocking is the honest stand-in for a slow check: nothing on that thread, no
 * timer included, runs until it is over.
 */

const x402 = require('@moltrust/x402');

const real = x402.gateFor;
x402.gateFor = (options) => {
  const decide = real(options);
  return (method, path, headers, now) => {
    const ms = Number(headers['x-test-block-ms'] || 0);
    if (ms) Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);
    if (headers['x-test-crash']) process.exit(1);
    return decide(method, path, headers, now);
  };
};

require('../gateway-worker');
