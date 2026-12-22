'use strict';
/**
 * Syslog sink: RFC 5424 messages over UDP (RFC 5426), TCP (RFC 6587) or TLS
 * (RFC 5425), carrying a CEF line or an OCSF event.
 *
 * Like the file sinks it never throws into the request and never makes one
 * wait: rows are queued, sent after the current tick, and what cannot be sent
 * is counted (`stats().errors`). Syslog has no acknowledgement. A row counted
 * as written was handed to the operating system, not confirmed by the
 * collector, so keep a file sink next to this one when rows must not be lost.
 *
 * The TLS transport always verifies the collector's certificate; there is no
 * option to switch that off.
 */

const crypto = require('crypto');
const dgram = require('dgram');
const dns = require('dns');
const net = require('net');
const os = require('os');
const tls = require('tls');
const { queueSink } = require('./sinks');
const { formatOf } = require('./siem');

const TRANSPORTS = ['udp', 'tcp', 'tls'];
const FRAMINGS = ['octet-counting', 'newline'];
const CHUNK = 200; // messages per write on a stream
const COOLDOWN_MS = 1000; // after a failed connection, before the next one

/** RFC 5424 header fields are printable US-ASCII without spaces, "-" if empty. */
function headerField(value, max) {
  const s = String(value || '').replace(/[^\x21-\x7e]/g, '').slice(0, max);
  return s || '-';
}

// CEF severity in the row's terms -> syslog severity: a denial is a warning, a
// verified caller is informational, everyone else is a notice.
function syslogSeverity(row) {
  if (row.decision === 'deny') return 4;
  return row.decision === 'allow' || row.id_level === 'moltrust' ? 6 : 5;
}

/**
 * options:
 *   host       the collector. Required.
 *   port       default 514, 6514 for TLS.
 *   transport  'udp', 'tcp' or 'tls'. Required: UDP loses rows silently, so
 *              nobody should get it by leaving the option out.
 *   format     'cef' (default) or 'ocsf'.
 *   framing    TCP and TLS: 'octet-counting' (default) or 'newline' for
 *              receivers that split on line breaks.
 *   facility   0 to 23, default 16 (local0).
 *   appName, hostname   RFC 5424 header fields.
 *   ca, cert, key, servername   as in node:tls: contents, not paths.
 *   family     4 or 6 to resolve `host` to that address family only. Without
 *              it TCP and TLS try both; UDP, which cannot notice that nobody
 *              listens, takes IPv4 when the name has both.
 *   timeoutMs  for a lookup, a connection and one write, default 5000.
 *   maxPending rows held in memory, default 10000.
 *
 * `stats().lastError` is the reason the latest rows were lost, or null.
 */
function syslogSink(options) {
  const o = options || {};
  if (typeof o.host !== 'string' || !o.host) throw new TypeError('syslog sink needs a host');
  if (!TRANSPORTS.includes(o.transport)) {
    throw new TypeError(`transport must be one of ${TRANSPORTS.join(', ')}`);
  }
  if (o.rejectUnauthorized === false) {
    throw new TypeError('certificate verification cannot be switched off; pass the CA in `ca`');
  }
  const format = formatOf(o.format === undefined ? 'cef' : o.format);
  const framing = o.framing === undefined ? 'octet-counting' : o.framing;
  if (!FRAMINGS.includes(framing)) throw new TypeError(`framing must be one of ${FRAMINGS.join(', ')}`);
  const facility = o.facility === undefined ? 16 : o.facility;
  if (!Number.isInteger(facility) || facility < 0 || facility > 23) {
    throw new TypeError('facility must be an integer from 0 to 23');
  }
  const port = o.port === undefined ? (o.transport === 'tls' ? 6514 : 514) : o.port;
  if (!Number.isInteger(port) || port < 1 || port > 65535) throw new TypeError('port is not valid');
  const timeoutMs = o.timeoutMs === undefined ? 5000 : o.timeoutMs;
  if (!(timeoutMs > 0)) throw new TypeError('timeoutMs must be positive');

  if (o.family !== undefined && o.family !== 4 && o.family !== 6) {
    throw new TypeError('family must be 4 or 6');
  }
  if (o.transport === 'tls') {
    // Bad material is an error of the configuration, so it surfaces here and
    // not as lost rows later. createSecureContext ignores a `ca` that is not a
    // certificate (a path, say), hence the explicit parse.
    for (const ca of [].concat(o.ca === undefined ? [] : o.ca)) {
      try {
        new crypto.X509Certificate(ca); // eslint-disable-line no-new
      } catch (_) {
        throw new TypeError('ca must be the contents of a PEM or DER certificate');
      }
    }
    tls.createSecureContext({ ca: o.ca, cert: o.cert, key: o.key });
  }

  const host = headerField(o.hostname || os.hostname(), 255);
  const app = headerField(o.appName || 'moltrust-ledger', 48);
  let lost = 0;
  let lastError = null;

  // MSG goes out as UTF-8 without a byte order mark, which RFC 5424 calls
  // MSG-ANY: several CEF parsers do not find "CEF:" behind a BOM.
  function message(row) {
    const body = format.line(row); // throws on a row without a valid ts
    const pri = facility * 8 + syslogSeverity(row);
    const ts = new Date(row.ts).toISOString();
    return Buffer.from(`<${pri}>1 ${ts} ${host} ${app} ${process.pid} ${format.msgid} - ${body}`, 'utf8');
  }

  // ---- UDP: one message per datagram ----
  let udp = null;

  /** Settle with the promise or fail after timeoutMs. */
  function limited(promise, what) {
    let timer;
    return Promise.race([promise, new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error(`${what} timeout`)), timeoutMs);
    })]).finally(() => clearTimeout(timer));
  }

  function dropUdp(s) {
    if (udp === s) udp = null;
    try { s.close(); } catch (_) { /* already closed */ }
  }

  // Bound before the first send: when the implicit bind of send() fails, Node
  // emits 'error' and never calls the send callback.
  function openUdp(type) {
    return new Promise((resolve, reject) => {
      const s = dgram.createSocket(type);
      s.once('error', (err) => { dropUdp(s); reject(err); });
      s.bind(0, () => {
        s.on('error', () => dropUdp(s));
        s.unref();
        udp = s;
        resolve(s);
      });
    });
  }

  /** Both senders return the number of messages that did not go out. */
  async function sendDatagrams(messages) {
    let target;
    try {
      const found = await limited(dns.promises.lookup(o.host, { family: o.family || 0, all: true }), 'lookup');
      target = found.find((a) => a.family === 4) || found[0];
      const type = target.family === 6 ? 'udp6' : 'udp4';
      if (udp && udp.type !== type) dropUdp(udp);
      if (!udp) await limited(openUdp(type), 'bind');
    } catch (err) {
      lastError = err;
      return messages.length;
    }
    let failed = 0;
    for (const m of messages) {
      const s = udp;
      try {
        if (!s) throw new Error('socket closed');
        await limited(new Promise((resolve, reject) => {
          s.send(m, port, target.address, (err) => (err ? reject(err) : resolve()));
        }), 'send');
      } catch (err) {
        lastError = err;
        failed += 1;
      }
    }
    return failed;
  }

  // ---- TCP and TLS: one connection, kept open ----
  let sock = null;
  let notBefore = 0;

  function forget(s) {
    if (sock === s) sock = null;
    s.destroy();
  }

  async function connect() {
    const wait = notBefore - Date.now();
    if (wait > 0) await new Promise((resolve) => setTimeout(resolve, wait));
    return new Promise((resolve, reject) => {
      const secure = o.transport === 'tls';
      const base = { host: o.host, port, family: o.family };
      const s = secure ? tls.connect(Object.assign(base, {
        ca: o.ca,
        cert: o.cert,
        key: o.key,
        servername: o.servername || (net.isIP(o.host) ? undefined : o.host),
        minVersion: 'TLSv1.2',
        rejectUnauthorized: true,
      })) : net.connect(base);
      const timer = setTimeout(() => s.destroy(new Error('connect timeout')), timeoutMs);
      const fail = (err) => {
        clearTimeout(timer);
        notBefore = Date.now() + COOLDOWN_MS;
        reject(err || new Error('connection closed'));
      };
      s.once('error', fail);
      const closed = () => fail();
      s.once('close', closed);
      s.once(secure ? 'secureConnect' : 'connect', () => {
        clearTimeout(timer);
        s.removeListener('error', fail);
        s.removeListener('close', closed);
        s.on('error', () => forget(s));
        s.on('end', () => forget(s));
        s.on('close', () => forget(s));
        s.resume(); // a collector has nothing to say, but its FIN has to be seen
        s.setKeepAlive(true, 30000);
        sock = s;
        resolve(s);
      });
    });
  }

  function writeStream(s, data) {
    return new Promise((resolve, reject) => {
      const done = (err) => {
        clearTimeout(timer);
        s.removeListener('close', closed);
        s.unref(); // an idle connection must not keep the host's process alive
        if (err) { forget(s); reject(err); } else resolve();
      };
      const closed = () => done(new Error('connection closed'));
      const timer = setTimeout(() => done(new Error('write timeout')), timeoutMs);
      s.once('close', closed);
      s.ref();
      s.write(data, done);
    });
  }

  function frame(m) {
    return framing === 'newline'
      ? Buffer.concat([m, Buffer.from('\n')])
      : Buffer.concat([Buffer.from(`${m.length} `), m]);
  }

  async function sendStream(messages) {
    for (let i = 0; i < messages.length; i += CHUNK) {
      const data = Buffer.concat(messages.slice(i, i + CHUNK).map(frame));
      try {
        const reused = sock;
        try {
          await writeStream(reused || await connect(), data);
        } catch (err) {
          // A connection that was already open may have died while idle. One
          // fresh attempt; a collector can then see a row twice, never a
          // different row under the same id.
          if (!reused) throw err;
          await writeStream(await connect(), data);
        }
      } catch (err) {
        lastError = err;
        return messages.length - i;
      }
    }
    return 0;
  }

  const send = o.transport === 'udp' ? sendDatagrams : sendStream;
  const q = queueSink(async (messages) => {
    const failed = await send(messages);
    if (failed === 0) lastError = null;
    lost += failed; // with the batch, so that `written` never runs backwards
  }, o);

  return {
    type: `syslog-${o.transport}`,
    write: (row) => q.write(message(row)),
    flush: q.flush,
    stats() {
      const s = q.stats();
      return Object.assign(s, {
        written: s.written - lost,
        errors: s.errors + lost,
        lastError: lastError && (lastError.code || lastError.message),
      });
    },
    async close() {
      await q.flush();
      if (udp) dropUdp(udp);
      const s = sock;
      if (s) {
        sock = null;
        await new Promise((resolve) => {
          const timer = setTimeout(() => { s.destroy(); resolve(); }, 1000);
          s.once('close', () => { clearTimeout(timer); resolve(); });
          s.ref();
          s.end();
        });
      }
    },
  };
}

module.exports = { syslogSink };
