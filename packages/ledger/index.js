'use strict';
/**
 * Agent inbound ledger for Express.
 *
 *   const { ledger } = require('@moltrust/ledger');
 *   app.use(ledger({ sink: 'ledger.ndjson', mode: 'log', site: 'shop-eu', jwks: 'jwks.json' }));
 *
 * One row per inbound call, schema v1 (README, "Row schema"): who called as far
 * as the request shows it, what, when, and with which result. The identity
 * check is `gateFor` from @moltrust/x402, offline against a JWKS the host
 * holds; nothing on the request path calls the network.
 *
 * Two modes.
 *
 *   log      (default) every request goes through, whatever the gate says.
 *            The ledger records and decides nothing. A failing sink, a
 *            malformed header or a bug in row building is counted and never
 *            reaches the request: invariant c-ledger-log-never-blocks.
 *   enforce  answers exactly like `requireMolTrust` from @moltrust/x402: an
 *            allowed caller goes through with `req.moltrust` set, anyone else
 *            gets the same 403 body (or the host's `onDeny`). The row is
 *            written either way.
 *
 * Auto-registration of an operator DID is off and cannot be switched on. A
 * ledger is installed by a customer to watch their own traffic; registering
 * an account at MolTrust on their behalf is not part of that. For the same
 * reason the 403 carries no registration invite (no `operatorDid`).
 */

const {
  gateFor, gateBlock, loadJwks, REGISTER_HINT,
} = require('@moltrust/x402');
const { decodePaymentHeader } = require('@moltrust/x402/x402-gate');
const { sha256, ulid, ipNet } = require('./values');
const {
  purge, erase, verifyChain, retentionDays, scheduleRetention,
} = require('./privacy');
const { makeSink, ndjsonSink, sqliteSink } = require('./sinks');
const { FIELDS, SCHEMA_VERSION } = require('./schema');

const MODES = ['log', 'enforce'];
const UA_MAX = 300;
const PATH_MAX = 2048;
const FIELD_MAX = 300;

const ID_LEVELS = ['moltrust', 'signed', 'payment', 'claimed', 'anonymous'];

// Denials that come after both the attestation and the caller's proof have
// verified. The caller is then a known did:moltrust whom the host's policy
// turned down, which is still id_level=moltrust. Every other denial says
// nothing reliable about who called: `proof_invalid` carries the DID of an
// attestation the caller may have copied from someone else, and a replayed
// proof is someone else's request.
const VERIFIED_DENIALS = new Set([
  'score_withheld', 'track_record_invalid', 'score_missing',
  'score_below_minimum', 'credential_missing',
]);

// Options handed through to gateFor. Anything else stays with the ledger.
const GATE_OPTIONS = [
  'minScore', 'credentialType', 'requiredCredentials', 'maxAgeSeconds',
  'allowWithheld', 'allowTrackRecord', 'seen',
];

// --------------------------------------------------------------------------
// Small helpers
// --------------------------------------------------------------------------

function header(headers, name) {
  if (!headers) return '';
  const v = headers[name];
  if (Array.isArray(v)) return v.join(', ');
  return v === undefined || v === null ? '' : String(v);
}

function clip(value, max) {
  const s = String(value);
  return s.length > max ? s.slice(0, max) : s;
}

// --------------------------------------------------------------------------
// What the request shows about its caller
// --------------------------------------------------------------------------

/** The DID a caller names without proving it, or null. */
function claimedDid(headers) {
  const direct = header(headers, 'x-agent-did').trim() || header(headers, 'x-moltrust-did').trim();
  if (direct) return direct;
  const m = /^Bearer\s+(did:\S+)$/i.exec(header(headers, 'authorization').trim());
  return m ? m[1] : null;
}

/**
 * The signer of an RFC 9421 / Web Bot Auth request, or null. Version 0.1.0
 * reads it and does not check it (gap L5): a row with id_level=signed says
 * the request carried `Signature` and `Signature-Input`, not that they verify.
 * The Signature-Agent value (a domain) names the signer when present,
 * otherwise the `keyid` parameter of the first signature.
 */
function signer(headers) {
  if (!header(headers, 'signature') || !header(headers, 'signature-input')) return null;
  const agent = header(headers, 'signature-agent').trim().replace(/^"(.*)"$/, '$1');
  if (agent) return clip(agent, FIELD_MAX);
  const m = /keyid="([^"]*)"/.exec(header(headers, 'signature-input'));
  return m && m[1] ? clip(m[1], FIELD_MAX) : null;
}

const ADDRESS = /^0x[0-9a-fA-F]{40}$/;
const INTEGER = /^[0-9]{1,78}$/;

/**
 * Payer, amount and asset from an x402 payment header, read and not checked;
 * `requireMoltrustVerdict` from @moltrust/x402 is the check. PAYMENT-SIGNATURE
 * (x402 v2) wins over X-Payment (v1). Without a well-formed payer address the
 * header counts as absent: a payment level that names no payer says nothing.
 */
function payment(headers) {
  const raw = header(headers, 'payment-signature').trim() || header(headers, 'x-payment').trim();
  if (!raw) return null;
  let data;
  try {
    data = decodePaymentHeader(raw);
  } catch (_) {
    return null;
  }
  const inner = data.payload && typeof data.payload === 'object' ? data.payload : {};
  const auth = inner.authorization && typeof inner.authorization === 'object' ? inner.authorization : {};
  if (typeof auth.from !== 'string' || !ADDRESS.test(auth.from)) return null;
  const accepted = data.accepted && typeof data.accepted === 'object' ? data.accepted : {};
  const value = typeof auth.value === 'number' && Number.isSafeInteger(auth.value)
    ? String(auth.value) : auth.value;
  return {
    payer: auth.from.toLowerCase(),
    amount: typeof value === 'string' && INTEGER.test(value) ? value : null,
    asset: typeof accepted.asset === 'string' && ADDRESS.test(accepted.asset)
      ? accepted.asset.toLowerCase() : null,
  };
}

/**
 * The identity part of a row from a gate decision and the request headers.
 * Exported for the test vectors and for ports; the middleware uses it too.
 */
function identify(decision, headers) {
  const verified = Boolean(decision)
    && (decision.allowed === true || VERIFIED_DENIALS.has(decision.reason))
    && typeof decision.did === 'string';
  const sig = signer(headers);
  const pay = payment(headers);
  const claim = claimedDid(headers);
  let level = 'anonymous';
  if (verified) level = 'moltrust';
  else if (sig) level = 'signed';
  else if (pay) level = 'payment';
  else if (claim) level = 'claimed';
  return {
    id_level: level,
    did: verified ? decision.did : null,
    trust_score: verified && typeof decision.trustScore === 'number' ? decision.trustScore : null,
    credential_types: verified && Array.isArray(decision.credentialTypes)
      ? decision.credentialTypes.slice() : null,
    signer: sig,
    payer: pay ? pay.payer : null,
    amount: pay ? pay.amount : null,
    asset: pay ? pay.asset : null,
    claimed_did_sha256: claim ? sha256(claim) : null,
  };
}

// --------------------------------------------------------------------------
// The middleware
// --------------------------------------------------------------------------

function splitUrl(url) {
  const raw = String(url || '/');
  const q = raw.indexOf('?');
  return {
    path: clip(q === -1 ? raw : raw.slice(0, q), PATH_MAX),
    query: q === -1 ? '' : raw.slice(q + 1),
  };
}

function remoteAddress(req) {
  // req.ip follows the host's own `trust proxy` setting in Express; without
  // Express, or without that setting, it is the socket peer.
  const ip = typeof req.ip === 'string' && req.ip ? req.ip : (req.socket && req.socket.remoteAddress);
  return ip || '';
}

/**
 * One row from plain values, so the middleware and the gateway service
 * (gateway.js) build the same row. `status` and `ms` are null where the caller
 * does not know them.
 */
function makeRow(c) {
  const { path, query } = splitUrl(c.url);
  const { decision, mode, headers } = c;
  const row = Object.assign(
    {
      v: SCHEMA_VERSION,
      ts: new Date(c.end).toISOString(),
      id: c.id || ulid(c.end),
      method: clip(String(c.method || '').toUpperCase(), 16),
      path,
      query_sha256: query ? sha256(query) : null,
      status: c.status,
      ms: c.ms,
      ip_net: ipNet(c.ip),
      ua: clip(header(headers, 'user-agent'), UA_MAX),
    },
    identify(decision, headers),
    {
      decision: mode === 'log' ? 'pass' : (decision.allowed === true ? 'allow' : 'deny'),
      reason: decision.allowed === true ? 'ok' : String(decision.reason || 'gate_error'),
      mode,
      prev: null,
      site: c.site,
    },
  );
  const ordered = {};
  for (const f of FIELDS) ordered[f] = row[f] === undefined ? null : row[f];
  return ordered;
}

function buildRow({ req, res, decision, mode, site, started, now }) {
  return makeRow({
    end: now(),
    method: req.method,
    url: req.originalUrl || req.url,
    headers: req.headers,
    ip: remoteAddress(req),
    status: res.headersSent || res.writableEnded ? res.statusCode : null,
    ms: Math.round(Number(process.hrtime.bigint() - started) / 1e3) / 1e3,
    decision,
    mode,
    site,
  });
}

/** The body of a denial, the same as `requireMolTrust` sends. */
function denyBody(decision) {
  return {
    error: decision.reason,
    detail: decision.detail,
    did: decision.did || null,
    docs: REGISTER_HINT,
    moltrustGate: gateBlock(decision, null),
  };
}

/**
 * Options checked, gate built, sinks opened: everything a ledger needs that
 * does not depend on how requests arrive. `ledger()` puts Express in front of
 * it, gateway-worker.js the gateway service.
 */
function recorder(options) {
  const o = options || {};
  if (o.autoRegister === true) {
    throw new TypeError('autoRegister cannot be switched on in the ledger');
  }
  const mode = o.mode === undefined ? 'log' : o.mode;
  if (!MODES.includes(mode)) throw new TypeError(`mode must be one of ${MODES.join(', ')}`);
  if (typeof o.site !== 'string' || !o.site.trim()) throw new TypeError('site is required');
  if (o.jwks === undefined || o.jwks === null) throw new TypeError('jwks is required');
  // Well-formed: half a surrogate pair does not survive a SQLite column, and
  // the row would no longer match its hash.
  const site = clip(o.site.trim(), FIELD_MAX).toWellFormed();
  const days = retentionDays(o.retentionDays, o.profile);
  const now = typeof o.now === 'function' ? o.now : Date.now;

  const gateOptions = { jwks: loadJwks(o.jwks), autoRegister: false };
  for (const k of GATE_OPTIONS) if (o[k] !== undefined) gateOptions[k] = o[k];
  const decide = gateFor(gateOptions);

  const sinks = (Array.isArray(o.sink) ? o.sink : [o.sink]).map(makeSink);
  const retention = scheduleRetention(
    sinks.filter((s) => ['ndjson', 'sqlite'].includes(s.type)).map((s) => s.path), days, now);
  const counters = { rows: 0, sinkErrors: 0, rowErrors: 0, gateErrors: 0 };

  function emit(row) {
    counters.rows += 1;
    for (const s of sinks) {
      try {
        s.write(row);
      } catch (_) {
        counters.sinkErrors += 1;
      }
    }
  }

  function stats() {
    const out = Object.assign({}, counters, retention.counts,
      { dropped: 0, pending: 0, rotateErrors: 0 });
    for (const s of sinks) {
      const st = typeof s.stats === 'function' ? s.stats() : {};
      out.sinkErrors += st.errors || 0;
      out.dropped += st.dropped || 0;
      out.pending += st.pending || 0;
      out.rotateErrors += st.rotateErrors || 0;
    }
    return out;
  }
  async function flush() {
    await Promise.all(sinks.map((s) => (typeof s.flush === 'function' ? s.flush() : null)));
  }
  async function close() {
    await retention.stop();
    await flush();
    await Promise.all(sinks.map((s) => (typeof s.close === 'function' ? s.close() : null)));
  }
  return {
    mode, site, now, decide, counters, emit, stats, flush, close, purge: retention.start,
  };
}

/**
 * Build the ledger middleware.
 *
 * options:
 *   sink     where rows go: a path (".db", ".sqlite", ".sqlite3" -> SQLite,
 *            anything else -> NDJSON), `{ type: 'ndjson'|'sqlite', path }`
 *            (NDJSON also `rotate`), an object with `write(row)`, or an array
 *            of these. Required.
 *   mode     'log' (default) or 'enforce'.
 *   site     the installation's name, written into every row. Required.
 *   jwks     the MolTrust JWKS, a path or the parsed object. Required.
 *   onDeny   enforce mode only, as in requireMolTrust.
 *   minScore, credentialType, requiredCredentials, maxAgeSeconds,
 *   allowWithheld, allowTrackRecord, seen
 *            passed to gateFor unchanged.
 *   retentionDays
 *            rows older than this are removed at the start and once a day,
 *            7 to 730, default 90. Applies to file sinks.
 *   profile  'standard' (default, the values above) or 'regulated': kept 184
 *            days, at least six months; a smaller retentionDays is refused.
 *   now      () => milliseconds, for tests. Defaults to Date.now.
 *
 * The returned function carries `stats()`, `flush()`, `purge()` and `close()`.
 */
function ledger(options) {
  const o = options || {};
  const book = recorder(o);
  const {
    mode, site, now, decide, counters, emit,
  } = book;
  const onDeny = typeof o.onDeny === 'function' ? o.onDeny : null;

  function record(req, res, decision, started) {
    let done = false;
    const finish = () => {
      if (done) return;
      done = true;
      try {
        emit(buildRow({ req, res, decision, mode, site, started, now }));
      } catch (_) {
        counters.rowErrors += 1;
      }
    };
    // 'close' covers a client that hung up before the response finished.
    res.once('finish', finish);
    res.once('close', finish);
  }

  function middleware(req, res, next) {
    const started = process.hrtime.bigint();
    if (mode === 'log') {
      let decision;
      try {
        decision = decide(req.method, req.path || req.url, req.headers, now());
      } catch (_) {
        counters.gateErrors += 1;
        decision = { allowed: false, reason: 'gate_error', detail: '' };
      }
      try {
        if (decision.allowed) req.moltrust = decision;
        record(req, res, decision, started);
      } catch (_) {
        counters.rowErrors += 1;
      }
      return next();
    }

    // enforce: the same decision, the same answer as requireMolTrust.
    const decision = decide(req.method, req.path || req.url, req.headers, now());
    try {
      record(req, res, decision, started);
    } catch (_) {
      counters.rowErrors += 1;
    }
    if (decision.allowed) {
      req.moltrust = decision;
      return next();
    }
    if (onDeny) return onDeny(req, res, decision, gateBlock(decision, null));
    return res.status(403).json(denyBody(decision));
  }

  middleware.stats = book.stats;
  middleware.flush = book.flush;
  middleware.close = book.close;
  /** Run retention now and wait for it. It also runs by itself every day. */
  middleware.purge = book.purge;
  return middleware;
}

module.exports = {
  ledger,
  purge,
  erase,
  verifyChain,
  ndjsonSink,
  sqliteSink,
  identify,
  ipNet,
  ulid,
  recorder,
  makeRow,
  denyBody,
  FIELDS,
  ID_LEVELS,
  SCHEMA_VERSION,
};
