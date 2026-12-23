'use strict';
/**
 * The ledger as a check service for API gateways: `moltrust-ledger serve`.
 *
 * A gateway asks this service about each inbound call before it passes the
 * call on. Two ways in, because gateways describe the call differently:
 *
 *   /ext-authz<path>  Envoy ext_authz (HTTP), `path_prefix: /ext-authz`. The
 *                     method and the rest of the path are the caller's.
 *   /auth-request     nginx auth_request and Kong. The caller's method and URI
 *                     are in X-Original-Method and X-Original-URI, which the
 *                     gateway sets.
 *
 * The caller's address is in X-Real-IP, set by the gateway. Without it the row
 * has no ip_net; the gateway's own address would be the wrong answer.
 *
 * Two threads. This one speaks HTTP and keeps the time limit. The check, the
 * rows and the sinks live in gateway-worker.js, so that a check that hangs or
 * a SQLite file on a slow disk cannot hold up an answer.
 *
 *   log      (default) answered 200 at once; the check runs behind the answer.
 *            A check that takes longer than `timeoutMs` is counted, and the
 *            call has long passed. No request to this service gets anything
 *            but 200 in this mode, malformed ones and those of a misconfigured
 *            gateway included: nginx and Envoy turn other codes into an error
 *            for the caller.
 *   enforce  answered with the decision, 200 or the 403 of `requireMolTrust`.
 *            A check over the limit, a dead worker and an unreadable request
 *            are denials: this mode never lets a caller through unchecked.
 */

const http = require('http');
const path = require('path');
const { Worker } = require('worker_threads');
const { ulid, denyBody } = require('./index');

const DEFAULT_PORT = 8790;
const DEFAULT_TIMEOUT_MS = 50;
const DEFAULT_MAX_PENDING = 10000;
const ENVOY_PREFIX = '/ext-authz';
const FORWARDED_PATH = '/auth-request';
// nginx passes up to 32 KiB of request headers with its defaults, Envoy 60.
// Node's own default of 16 would refuse calls the gateway lets through.
const MAX_HEADER_BYTES = 256 * 1024;
const STATS_WAIT_MS = 200;
const CLOSE_WAIT_MS = 2000;

function first(value) {
  return Array.isArray(value) ? value[0] : value;
}

/** The call the gateway asks about, or null if the request does not name one. */
function readCall(req) {
  let method;
  let url;
  if (req.url.startsWith(ENVOY_PREFIX)) {
    method = req.method;
    url = req.url.slice(ENVOY_PREFIX.length) || '/';
  } else if (req.url.split('?')[0] === FORWARDED_PATH) {
    method = first(req.headers['x-original-method']);
    url = first(req.headers['x-original-uri']);
    if (!method || !url) return null;
  } else {
    return null;
  }
  return { method, url, headers: req.headers, ip: first(req.headers['x-real-ip']) || '' };
}

/**
 * Build the service. Options are those of `ledger()` that are plain data
 * (sink, mode, site, jwks, minScore, credentialType, …) and
 *
 *   timeoutMs    limit for one check, default 50
 *   maxPending   checks in flight, default 10000; beyond it calls are answered
 *                without a check and counted in `lost`
 *   workerFile, restartDelayMs   for tests
 *
 * Returns `{ listen(port, host), stats(), close() }`. `listen` rejects when the
 * options do not make a ledger (missing JWKS, unknown mode).
 */
function gateway(options) {
  const o = Object.assign({}, options);
  const mode = o.mode === undefined ? 'log' : o.mode;
  const logging = mode === 'log';
  const timeoutMs = o.timeoutMs === undefined ? DEFAULT_TIMEOUT_MS : o.timeoutMs;
  if (!Number.isInteger(timeoutMs) || timeoutMs < 1) {
    throw new TypeError('timeoutMs must be a whole number of milliseconds, 1 or more');
  }
  const maxPending = o.maxPending || DEFAULT_MAX_PENDING;
  const workerFile = o.workerFile || path.join(__dirname, 'gateway-worker.js');
  const restartDelayMs = o.restartDelayMs || 1000;
  for (const k of ['timeoutMs', 'maxPending', 'workerFile', 'restartDelayMs']) delete o[k];

  const counters = {
    passed: 0, // answered 200
    denied: 0, // answered 403
    timeouts: 0, // checks over the limit
    unrecognised: 0, // requests that name no call: the gateway is misconfigured
    unparsed: 0, // requests Node's HTTP parser refused
    lost: 0, // calls answered without a row: worker down, or too many in flight
    workerRestarts: 0,
  };
  // Checks in flight, by row id. An entry stays until the worker has decided,
  // also after its answer went out.
  const pending = new Map();
  const statsWaiters = new Map();
  let statsSeq = 0;
  let worker = null; // null while there is none that is ready
  let restartTimer = null;
  let closing = false;

  // ---- answers -----------------------------------------------------------

  function pass(res, id) {
    counters.passed += 1;
    const headers = { 'content-length': '0', 'cache-control': 'no-store' };
    if (id) headers['x-ledger-id'] = id;
    res.writeHead(200, headers);
    res.end();
  }

  function deny(res, id, body) {
    counters.denied += 1;
    const text = JSON.stringify(body);
    const headers = {
      'content-type': 'application/json; charset=utf-8',
      'content-length': Buffer.byteLength(text),
      'cache-control': 'no-store',
    };
    if (id) headers['x-ledger-id'] = id;
    res.writeHead(403, headers);
    res.end(text);
  }

  /** An answer that does not rest on a check. */
  function unchecked(res, reason, detail) {
    if (logging) pass(res, null);
    else deny(res, null, denyBody({ reason, detail }));
  }

  /** The same on a bare socket, where there is no response object. */
  function uncheckedSocket(socket) {
    if (!socket.writable) return;
    counters[logging ? 'passed' : 'denied'] += 1;
    socket.end(`HTTP/1.1 ${logging ? '200 OK' : '403 Forbidden'}\r\n`
      + 'Content-Length: 0\r\nConnection: close\r\n\r\n');
  }

  // ---- worker ------------------------------------------------------------

  function finish(id, entry) {
    pending.delete(id);
    clearTimeout(entry.timer);
    worker.postMessage({ type: 'final', id, end: entry.end, timedOut: entry.timedOut });
  }

  function onDecision({ id, allowed, body }) {
    const entry = pending.get(id);
    if (!entry) return;
    if (entry.res) {
      entry.end = Date.now();
      if (allowed) pass(entry.res, id);
      else deny(entry.res, id, body);
      entry.res = null;
    }
    finish(id, entry);
  }

  function onTimeout(id, entry) {
    counters.timeouts += 1;
    if (!entry.res) return; // log mode: answered before the check began
    entry.end = Date.now();
    entry.timedOut = true;
    deny(entry.res, id, denyBody({
      reason: 'gate_timeout', detail: `no decision within ${timeoutMs} ms`,
    }));
    entry.res = null;
  }

  function startWorker() {
    return new Promise((resolve, reject) => {
      const w = new Worker(workerFile, { workerData: o });
      let ready = false;
      let failure = null;
      w.on('message', (m) => {
        if (m.type === 'ready') {
          ready = true;
          worker = w;
          resolve();
        } else if (m.type === 'decision') {
          onDecision(m);
        } else if (m.type === 'stats') {
          const waiter = statsWaiters.get(m.seq);
          if (waiter) waiter(m.stats);
        }
      });
      w.on('error', (err) => { failure = err; });
      w.on('exit', () => {
        if (worker === w) worker = null;
        if (!ready) {
          reject(failure || new Error('the ledger worker ended before it was ready'));
          return;
        }
        for (const entry of pending.values()) {
          clearTimeout(entry.timer);
          counters.lost += 1;
          if (entry.res) unchecked(entry.res, 'gate_unavailable', 'the check service is restarting');
        }
        pending.clear();
        scheduleRestart();
      });
    });
  }

  function scheduleRestart() {
    if (closing) return;
    restartTimer = setTimeout(() => {
      counters.workerRestarts += 1;
      startWorker().catch(scheduleRestart);
    }, restartDelayMs);
  }

  // ---- requests ----------------------------------------------------------

  function check(req, res) {
    const call = readCall(req);
    if (!call) {
      counters.unrecognised += 1;
      unchecked(res, 'gate_bad_request', `expected ${ENVOY_PREFIX}<path>, or ${FORWARDED_PATH} `
        + 'with X-Original-Method and X-Original-URI');
      return;
    }
    if (!worker || pending.size >= maxPending) {
      counters.lost += 1;
      unchecked(res, 'gate_unavailable', 'the check service cannot take this call now');
      return;
    }
    const now = Date.now();
    const id = ulid(now);
    const entry = { res, end: now, timedOut: false, timer: null };
    if (logging) {
      pass(res, id);
      entry.res = null;
    }
    pending.set(id, entry);
    entry.timer = setTimeout(onTimeout, timeoutMs, id, entry);
    worker.postMessage(Object.assign({ type: 'check', id, now }, call));
  }

  function workerStats() {
    if (!worker) return Promise.resolve(null);
    statsSeq += 1;
    const seq = statsSeq;
    return new Promise((resolve) => {
      const done = (value) => {
        clearTimeout(timer);
        statsWaiters.delete(seq);
        resolve(value);
      };
      const timer = setTimeout(done, STATS_WAIT_MS, null);
      statsWaiters.set(seq, done);
      worker.postMessage({ type: 'stats', seq });
    });
  }

  /** Counters of the service; `ledger` is those of the rows, null if the worker does not answer. */
  async function stats() {
    const rows = await workerStats();
    return Object.assign({ mode, timeoutMs }, counters, { inFlight: pending.size, ledger: rows });
  }

  function onRequest(req, res) {
    req.resume();
    if (req.url === '/healthz') {
      res.writeHead(worker ? 200 : 503, { 'content-type': 'text/plain' });
      res.end(worker ? 'ok\n' : 'no worker\n');
      return;
    }
    if (req.url === '/stats') {
      stats().then((s) => {
        res.writeHead(200, { 'content-type': 'application/json', 'cache-control': 'no-store' });
        res.end(`${JSON.stringify(s)}\n`);
      });
      return;
    }
    try {
      check(req, res);
    } catch (_) {
      counters.lost += 1;
      if (!res.headersSent) unchecked(res, 'gate_error', 'the check service failed');
    }
  }

  const server = http.createServer({ maxHeaderSize: MAX_HEADER_BYTES }, onRequest);
  // Longer than the gateways in examples/ keep an idle connection, so that it
  // is never this side that closes one the gateway is about to use.
  server.keepAliveTimeout = 75 * 1000;
  server.on('checkExpectation', onRequest);
  server.on('clientError', (err, socket) => {
    if (err.code === 'ECONNRESET') return;
    counters.unparsed += 1;
    uncheckedSocket(socket);
  });
  server.on('connect', (req, socket) => {
    counters.unrecognised += 1;
    uncheckedSocket(socket);
  });

  async function listen(port, host) {
    await startWorker();
    await new Promise((resolve, reject) => {
      server.once('error', reject);
      server.listen(port === undefined ? DEFAULT_PORT : port, host || '127.0.0.1', () => {
        server.removeListener('error', reject);
        resolve();
      });
    });
    return server.address();
  }

  /** Stop taking calls, write out what is queued, end the worker. */
  async function close() {
    closing = true;
    clearTimeout(restartTimer);
    if (server.listening) {
      await new Promise((resolve) => {
        const force = setTimeout(() => server.closeAllConnections(), CLOSE_WAIT_MS);
        server.close(() => { clearTimeout(force); resolve(); });
        server.closeIdleConnections();
      });
    }
    // The worker writes a row on `final`, which follows its decision. Asking it
    // to close before the last one went out would lose that row.
    const until = Date.now() + CLOSE_WAIT_MS;
    while (pending.size && Date.now() < until) {
      await new Promise((resolve) => { setTimeout(resolve, 5); });
    }
    const w = worker;
    if (!w) return;
    await new Promise((resolve) => {
      w.once('exit', resolve);
      w.postMessage({ type: 'close' });
    });
  }

  return { listen, stats, close };
}

module.exports = { gateway, DEFAULT_PORT, DEFAULT_TIMEOUT_MS };
