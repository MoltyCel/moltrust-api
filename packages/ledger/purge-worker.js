'use strict';
// The retention run of ledger() in a thread of its own, started by privacy.js.

const { parentPort, workerData } = require('node:worker_threads');
const { purge } = require('./privacy');

purge(workerData).then(
  (result) => parentPort.postMessage({ result }),
  (err) => parentPort.postMessage({ error: String(err && err.message) }),
);
