'use strict';
/**
 * The syslog sink against a real rsyslogd on loopback: UDP, TCP and TLS.
 *
 *   node test/integration/rsyslog.js [path to rsyslogd]
 *
 * Two rsyslogd processes run in the foreground, unprivileged, with their files
 * in a temp directory: one takes UDP and TCP, one TLS. rsyslog writes what it
 * parsed (protocol version, priority, timestamp, app name, message id) next to
 * the body, so the comparison fails if rsyslog falls back to its RFC 3164
 * parser or cuts a frame. Needs rsyslog with the gtls stream driver
 * (Debian/Ubuntu: rsyslog, rsyslog-gnutls) and openssl.
 *
 * On Ubuntu AppArmor confines /usr/sbin/rsyslogd to its own directories; CI
 * passes a copy of the binary for that reason.
 */

const assert = require('node:assert/strict');
const { execFileSync, spawn } = require('node:child_process');
const fs = require('node:fs');
const net = require('node:net');
const path = require('node:path');

const { formatOf, syslogSink } = require('../../siem');
const { allRows } = require('../siem-rows');
const { tmpdir } = require('../helpers');

const RSYSLOGD = process.argv[2] || 'rsyslogd';
const PORTS = { udp: 15514, tcp: 15515, tls: 15516 };
const TEMPLATE = 'template(name="parsed" type="string" string="%protocol-version%\\t%pri%\\t'
  + '%timereported:::date-rfc3339%\\t%hostname%\\t%app-name%\\t%msgid%\\t%msg%\\n")';

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function until(check, what) {
  const end = Date.now() + 15000;
  for (;;) {
    if (await check()) return;
    if (Date.now() > end) throw new Error(`timed out: ${typeof what === 'function' ? what() : what}`);
    await sleep(100);
  }
}

const listening = (port) => new Promise((resolve) => {
  const s = net.connect(port, '127.0.0.1', () => { s.destroy(); resolve(true); });
  s.on('error', () => resolve(false));
});

function start(dir, name, conf) {
  const file = path.join(dir, `${name}.conf`);
  fs.writeFileSync(file, conf);
  execFileSync(RSYSLOGD, ['-N1', '-f', file], { stdio: 'inherit' });
  const p = spawn(RSYSLOGD, ['-n', '-f', file, '-i', path.join(dir, `${name}.pid`)], { stdio: 'inherit' });
  p.on('error', (err) => { console.error(err); process.exit(1); });
  return p;
}

const lines = (file) => (fs.existsSync(file)
  ? fs.readFileSync(file, 'utf8').split('\n').filter(Boolean) : []);

async function main() {
  const dir = tmpdir();
  const key = path.join(dir, 'key.pem');
  const crt = path.join(dir, 'crt.pem');
  execFileSync('openssl', ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2',
    '-subj', '/CN=localhost', '-addext', 'subjectAltName=DNS:localhost',
    '-keyout', key, '-out', crt], { stdio: 'ignore' });
  console.log(execFileSync(RSYSLOGD, ['-v'], { encoding: 'utf8' }).split('\n')[0]);

  const out = (t) => path.join(dir, `${t}.log`);
  const sink = (t) => `ruleset(name="${t}") { action(type="omfile" file="${out(t)}" template="parsed") }`;
  const daemons = [
    start(dir, 'plain', [
      `global(workDirectory="${dir}")`, TEMPLATE, sink('udp'), sink('tcp'),
      'module(load="imudp")', 'module(load="imtcp")',
      `input(type="imudp" address="127.0.0.1" port="${PORTS.udp}" ruleset="udp")`,
      `input(type="imtcp" address="127.0.0.1" port="${PORTS.tcp}" ruleset="tcp")`, '',
    ].join('\n')),
    start(dir, 'tls', [
      `global(workDirectory="${dir}" defaultNetstreamDriver="gtls" defaultNetstreamDriverCAFile="${crt}"`,
      `  defaultNetstreamDriverCertFile="${crt}" defaultNetstreamDriverKeyFile="${key}")`,
      TEMPLATE, sink('tls'),
      'module(load="imtcp" streamDriver.name="gtls" streamDriver.mode="1" streamDriver.authMode="anon")',
      `input(type="imtcp" address="127.0.0.1" port="${PORTS.tls}" ruleset="tls")`, '',
    ].join('\n')),
  ];

  try {
    await until(() => listening(PORTS.tcp), 'rsyslogd on TCP');
    await until(() => listening(PORTS.tls), 'rsyslogd on TLS');

    const rows = await allRows();
    for (const transport of ['udp', 'tcp', 'tls']) {
      const sent = [];
      for (const format of ['cef', 'ocsf']) {
        const s = syslogSink({
          host: 'localhost', port: PORTS[transport], transport, format, hostname: 'shop-eu',
          ca: transport === 'tls' ? fs.readFileSync(crt) : undefined,
        });
        for (const r of rows) {
          s.write(r);
          sent.push({ r, msgid: format.toUpperCase(), body: formatOf(format).line(r) });
        }
        await s.close();
        assert.deepEqual([s.stats().written, s.stats().errors], [rows.length, 0], `${transport} ${format}`);
      }
      await until(() => lines(out(transport)).length >= sent.length, () => `${transport}: ${lines(out(transport)).length} of ${sent.length} lines`);
      const got = lines(out(transport));
      assert.equal(got.length, sent.length);
      got.forEach((l, i) => {
        const [version, pri, ts, host, app, msgid, ...rest] = l.split('\t');
        const { r, msgid: wantId, body } = sent[i];
        const severity = r.decision === 'deny' ? 4 : (r.id_level === 'moltrust' ? 6 : 5);
        assert.deepEqual(
          [version, pri, Date.parse(ts), host, app, msgid],
          ['1', String(128 + severity), Date.parse(r.ts), 'shop-eu', 'moltrust-ledger', wantId],
        );
        assert.equal(rest.join('\t'), body);
      });
      console.log(`${transport}: ${got.length} of ${sent.length} messages, parsed as RFC 5424, bodies identical`);
      console.log(`  first: ${got[0].replace(/\t/g, ' | ').slice(0, 300)}`);
    }

    // Control: a collector whose certificate does not verify gets nothing.
    const before = lines(out('tls')).length;
    const wrong = syslogSink({ host: 'localhost', port: PORTS.tls, transport: 'tls' });
    wrong.write(rows[0]);
    await wrong.close();
    await sleep(500);
    assert.deepEqual([wrong.stats().written, wrong.stats().errors], [0, 1]);
    assert.equal(lines(out('tls')).length, before);
    console.log('tls control: unknown CA, 0 messages delivered, 1 counted as lost');
  } finally {
    daemons.forEach((p) => p.kill('SIGTERM'));
  }
}

main().then(() => console.log('rsyslog=ok'), (err) => { console.error(err); process.exitCode = 1; });
