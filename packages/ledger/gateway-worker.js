'use strict';
/**
 * The checking half of the gateway service (gateway.js): decides, builds rows
 * and owns the sinks, on its own thread.
 *
 * A row is written on `final`, not with the decision: only the HTTP thread
 * knows whether the decision came in time, and a row that says `allow` for a
 * call that was answered 403 would be a false record.
 */

const { parentPort, workerData } = require('worker_threads');
const { recorder, makeRow, denyBody } = require('./index');

const book = recorder(workerData);
const open = new Map();

function check(m) {
  let decision;
  try {
    decision = book.decide(m.method, String(m.url).split('?')[0], m.headers, m.now);
  } catch (_) {
    book.counters.gateErrors += 1;
    decision = { allowed: false, reason: 'gate_error', detail: '' };
  }
  open.set(m.id, { call: m, decision });
  parentPort.postMessage({
    type: 'decision',
    id: m.id,
    allowed: decision.allowed === true,
    body: decision.allowed === true ? null : denyBody(decision),
  });
}

function final(m) {
  const { call, decision } = open.get(m.id);
  open.delete(m.id);
  try {
    book.emit(makeRow({
      id: m.id,
      end: m.end,
      method: call.method,
      url: call.url,
      headers: call.headers,
      ip: call.ip,
      status: null, // the gateway knows these two: docs/gateway.md
      ms: null,
      decision: m.timedOut ? { allowed: false, reason: 'gate_timeout' } : decision,
      mode: book.mode,
      site: book.site,
    }));
  } catch (_) {
    book.counters.rowErrors += 1;
  }
}

parentPort.on('message', (m) => {
  if (m.type === 'check') check(m);
  else if (m.type === 'final') final(m);
  else if (m.type === 'stats') parentPort.postMessage({ type: 'stats', seq: m.seq, stats: book.stats() });
  else if (m.type === 'close') book.close().finally(() => parentPort.close());
});

parentPort.postMessage({ type: 'ready' });
