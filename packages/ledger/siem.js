'use strict';
/**
 * Ledger rows for a SIEM: CEF lines and OCSF HTTP Activity events.
 *
 *   const { syslogSink, siemFileSink } = require('@moltrust/ledger/siem');
 *   app.use(ledger({
 *     sink: ['ledger.ndjson', syslogSink({ host: 'siem.internal', transport: 'tls', ca })],
 *     ...
 *   }));
 *
 * `toCef(row)` and `toOcsf(row)` are pure functions of one row (schema v1).
 * The mapping, field by field, is `MAPPING` below; a test holds it and the
 * actual output together.
 *
 * Both formats say what was checked. The caller's DID goes into the user
 * fields (`suser`, `actor.user.uid`) only when the gate verified it. A signer,
 * a payer or a claimed DID is something the request said about itself; it goes
 * into labelled custom fields, so a SIEM rule on "user" never matches a name
 * the caller made up.
 *
 * Retention and `erase` work on the NDJSON and SQLite ledgers. A row that went
 * to a SIEM, or into a file of `siemFileSink`, stays there until it is deleted
 * there. The hash chain also belongs to those two sinks: each fills in `prev`
 * itself, so an event that comes straight from the middleware has none. When
 * converting rows read back from a ledger, leave out its control rows (the
 * ones with a `chain` key); they are no requests.
 */

const fs = require('fs');
const net = require('net');
const path = require('path');
const { queueSink } = require('./sinks');
const { version: PRODUCT_VERSION } = require('./package.json');

const VENDOR = 'MolTrust';
const PRODUCT = 'AgentLedger';

// 1.3.0 and not the newest: Amazon Security Lake takes custom sources up to
// OCSF 1.3 (docs.aws.amazon.com/security-lake, "Collecting data from custom
// sources", read 2026-12-22). CI validates the same events against 1.10.0 too.
const OCSF_VERSION = '1.3.0';

/** Row field -> CEF key -> OCSF attribute. `null` means not exported there. */
const MAPPING = [
  { field: 'v', cef: 'cn1', ocsf: 'metadata.log_version' },
  { field: 'ts', cef: 'rt', ocsf: 'time' },
  { field: 'id', cef: 'externalId', ocsf: 'metadata.uid' },
  { field: 'method', cef: 'requestMethod', ocsf: 'http_request.http_method' },
  { field: 'path', cef: 'request', ocsf: 'http_request.url.path' },
  { field: 'query_sha256', cef: 'flexString1', ocsf: 'unmapped.query_sha256' },
  { field: 'status', cef: 'outcome', ocsf: 'http_response.code' },
  { field: 'ms', cef: 'cfp1', ocsf: 'duration' },
  { field: 'ip_net', cef: 'src', ocsf: 'src_endpoint.ip' },
  { field: 'ua', cef: 'requestClientApplication', ocsf: 'http_request.user_agent' },
  { field: 'id_level', cef: 'cs2', ocsf: 'unmapped.id_level' },
  { field: 'did', cef: 'suser', ocsf: 'actor.user.uid' },
  { field: 'trust_score', cef: 'cfp2', ocsf: 'unmapped.trust_score' },
  { field: 'credential_types', cef: 'cs6', ocsf: 'unmapped.credential_types' },
  { field: 'signer', cef: 'cs3', ocsf: 'unmapped.signer' },
  { field: 'payer', cef: 'cs4', ocsf: 'unmapped.payer' },
  { field: 'amount', cef: 'flexString2', ocsf: 'unmapped.amount' },
  { field: 'asset', cef: 'flexString2', ocsf: 'unmapped.asset' },
  { field: 'claimed_did_sha256', cef: 'cs5', ocsf: 'unmapped.claimed_did_sha256' },
  { field: 'decision', cef: 'act', ocsf: 'action_id' },
  { field: 'reason', cef: 'cs1', ocsf: 'status_detail' },
  { field: 'mode', cef: 'cat', ocsf: 'unmapped.mode' },
  { field: 'prev', cef: null, ocsf: 'unmapped.prev' },
  { field: 'site', cef: 'dvchost', ocsf: 'dst_endpoint.svc_name' },
];

function isSet(v) {
  return v !== undefined && v !== null && v !== '';
}

function eventTime(row) {
  const t = Date.parse(row.ts);
  if (!Number.isFinite(t)) throw new TypeError('row has no valid ts');
  return t;
}

// --------------------------------------------------------------------------
// CEF
// --------------------------------------------------------------------------

const REQUEST_MAX = 1023; // CEF dictionary length of requestUrl

// One event is one line. Line breaks have an escape in extension values;
// every other control character, and the Unicode line separators some readers
// split on, becomes a space.
// eslint-disable-next-line no-control-regex
const CONTROL = /[\u0000-\u0009\u000b\u000c\u000e-\u001f\u007f-\u009f\u2028\u2029]/g;

function cefHeader(value) {
  return String(value).replace(/[\r\n]/g, ' ').replace(CONTROL, ' ')
    .replace(/\\/g, '\\\\').replace(/\|/g, '\\|');
}

function cefValue(value) {
  return String(value).replace(CONTROL, ' ')
    .replace(/\\/g, '\\\\').replace(/=/g, '\\=')
    .replace(/\r/g, '\\r').replace(/\n/g, '\\n');
}

/** 5 for a denial, 1 for a verified caller, 3 for anyone the gate did not verify. */
function cefSeverity(row) {
  if (row.decision === 'deny') return 5;
  return row.decision === 'allow' || row.id_level === 'moltrust' ? 1 : 3;
}

const CEF_NAMES = {
  pass: 'Agent request logged',
  allow: 'Agent request allowed',
  deny: 'Agent request denied',
};

/** One CEF:0 line, without a line break. */
function toCef(row) {
  const ext = [];
  const put = (key, value) => { if (isSet(value)) ext.push(`${key}=${cefValue(value)}`); };
  const custom = (key, label, value) => {
    if (!isSet(value)) return;
    ext.push(`${key}Label=${label}`, `${key}=${cefValue(value)}`);
  };

  put('rt', eventTime(row));
  put('externalId', row.id);
  put('dvchost', row.site);
  put('cat', row.mode);
  put('act', row.decision);
  put('requestMethod', row.method);
  put('request', isSet(row.path) ? String(row.path).slice(0, REQUEST_MAX) : null);
  put('outcome', row.status);
  // `src` is IPv4 only in CEF; IPv6 has its own custom address field.
  if (net.isIPv4(row.ip_net || '')) put('src', row.ip_net);
  else if (net.isIPv6(row.ip_net || '')) custom('c6a2', 'Source IPv6 Address', row.ip_net);
  put('requestClientApplication', row.ua);
  put('suser', row.did);
  custom('cs1', 'reason', row.reason);
  custom('cs2', 'idLevel', row.id_level);
  custom('cs3', 'signerUnverified', row.signer);
  custom('cs4', 'payerUnverified', row.payer);
  custom('cs5', 'claimedDidSha256', row.claimed_did_sha256);
  custom('cs6', 'credentialTypes', Array.isArray(row.credential_types)
    ? row.credential_types.join(',') : row.credential_types);
  custom('cn1', 'schemaVersion', row.v);
  custom('cfp1', 'durationMs', row.ms);
  custom('cfp2', 'trustScore', row.trust_score);
  custom('flexString1', 'querySha256', row.query_sha256);
  // Two fields share the last free slot; "-" holds the place of a missing one.
  if (isSet(row.amount) || isSet(row.asset)) {
    custom('flexString2', 'amountAsset', `${row.amount || '-'} ${row.asset || '-'}`);
  }

  const head = ['CEF:0', VENDOR, PRODUCT, PRODUCT_VERSION, row.decision,
    CEF_NAMES[row.decision] || 'Agent request', cefSeverity(row)];
  return `${head.map((h, i) => (i === 0 ? h : cefHeader(h))).join('|')}|${ext.join(' ')}`;
}

// --------------------------------------------------------------------------
// OCSF HTTP Activity, class 4002
// --------------------------------------------------------------------------

const ACTIVITY = {
  CONNECT: [1, 'Connect'], DELETE: [2, 'Delete'], GET: [3, 'Get'], HEAD: [4, 'Head'],
  OPTIONS: [5, 'Options'], POST: [6, 'Post'], PUT: [7, 'Put'], TRACE: [8, 'Trace'],
};

const OCSF_SEVERITY = { 1: [1, 'Informational'], 3: [2, 'Low'], 5: [3, 'Medium'] };

// In log mode nothing was decided: the request went through (Allowed) and the
// ledger only wrote it down (Logged).
const ACTIONS = {
  pass: [1, 'Allowed', 17, 'Logged'],
  allow: [1, 'Allowed', 1, 'Allowed'],
  deny: [2, 'Denied', 2, 'Blocked'],
};

// Fields without an OCSF attribute that means the same. A trust score is not
// put into `risk_score`: it counts the other way round.
const UNMAPPED = ['id_level', 'trust_score', 'credential_types', 'signer', 'payer', 'amount',
  'asset', 'claimed_did_sha256', 'query_sha256', 'mode', 'prev'];

function toOcsf(row) {
  const [activityId, activityName] = ACTIVITY[row.method] || [99, String(row.method || 'Unknown')];
  const [severityId, severity] = OCSF_SEVERITY[cefSeverity(row)];
  const [actionId, action, dispositionId, disposition] = ACTIONS[row.decision]
    || [0, 'Unknown', 0, 'Unknown'];
  const answered = Number.isInteger(row.status);

  const request = { url: { path: row.path } };
  // OCSF 1.3 lists eight methods. Any other one is activity 99 with its name
  // in activity_name, and stays readable in unmapped.method.
  if (ACTIVITY[row.method]) request.http_method = row.method;
  if (isSet(row.ua)) request.user_agent = row.ua;

  const unmapped = {};
  for (const k of UNMAPPED) if (isSet(row[k])) unmapped[k] = row[k];
  if (!ACTIVITY[row.method] && isSet(row.method)) unmapped.method = row.method;

  const event = {
    category_uid: 4,
    category_name: 'Network Activity',
    class_uid: 4002,
    class_name: 'HTTP Activity',
    activity_id: activityId,
    activity_name: activityName,
    type_uid: 400200 + activityId,
    type_name: `HTTP Activity: ${ACTIVITY[row.method] ? activityName : 'Other'}`,
    time: eventTime(row),
    severity_id: severityId,
    severity,
    action_id: actionId,
    action,
    disposition_id: dispositionId,
    disposition,
    status_id: answered ? (row.status < 400 ? 1 : 2) : 0,
    status: answered ? (row.status < 400 ? 'Success' : 'Failure') : 'Unknown',
    status_detail: row.reason,
    metadata: {
      version: OCSF_VERSION,
      profiles: ['host', 'security_control'],
      product: { name: PRODUCT, vendor_name: VENDOR, version: PRODUCT_VERSION },
      uid: row.id,
      log_name: 'agent-inbound-ledger',
      log_version: String(row.v),
      original_time: row.ts,
    },
    http_request: request,
    // OCSF 1.3 requires a response with a code. 0 is no HTTP status: it stands
    // for "not known", next to status_id 0 (Unknown): the client left before a
    // response, or the row comes from the gateway service.
    http_response: { code: answered ? row.status : 0 },
    src_endpoint: isSet(row.ip_net) ? { ip: row.ip_net } : { name: 'unknown' },
    dst_endpoint: { svc_name: row.site },
    unmapped,
  };
  if (answered) event.status_code = String(row.status);
  if (typeof row.ms === 'number') event.duration = Math.round(row.ms);
  if (isSet(row.did)) event.actor = { user: { uid: row.did, type_id: 99, type: 'Agent' } };
  return event;
}

// --------------------------------------------------------------------------
// Sinks
// --------------------------------------------------------------------------

// JSON leaves these characters as they are; some line readers split on them.
const SEPARATORS = /[\u007f-\u009f\u2028\u2029]/g;

function ocsfLine(row) {
  return JSON.stringify(toOcsf(row)).replace(SEPARATORS,
    (c) => `\\u${c.charCodeAt(0).toString(16).padStart(4, '0')}`);
}

const FORMATS = {
  cef: { msgid: 'CEF', line: toCef },
  ocsf: { msgid: 'OCSF', line: ocsfLine },
};

function formatOf(name) {
  if (!Object.hasOwn(FORMATS, name)) {
    throw new TypeError(`format must be one of ${Object.keys(FORMATS).join(', ')}`);
  }
  return FORMATS[name];
}

/**
 * A file with one CEF line or one OCSF event per row, for a SIEM agent that
 * reads files. The file is opened for each batch, so an external logrotate
 * can move it away without telling the process.
 */
function siemFileSink(file, options) {
  if (typeof file !== 'string' || !file) throw new TypeError('siem file sink needs a path');
  const o = options || {};
  const format = formatOf(o.format === undefined ? 'cef' : o.format);
  const target = path.resolve(file);
  const q = queueSink(async (lines) => {
    await fs.promises.appendFile(target, lines.map((l) => `${l}\n`).join(''), {
      encoding: 'utf8', mode: 0o640,
    });
  }, o);
  return {
    type: 'siem-file',
    path: target,
    write: (row) => q.write(format.line(row)),
    flush: q.flush,
    stats: q.stats,
    close: () => q.flush(),
  };
}

module.exports = {
  toCef,
  toOcsf,
  siemFileSink,
  get syslogSink() { return require('./syslog').syslogSink; },
  formatOf,
  MAPPING,
  OCSF_VERSION,
};
