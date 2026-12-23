'use strict';
/**
 * How raw values are shortened before they reach a row, in one place: the
 * middleware writes with these functions and `erase` searches with them.
 */

const crypto = require('crypto');
const net = require('net');

function sha256(value) {
  return crypto.createHash('sha256').update(String(value), 'utf8').digest('hex');
}

const CROCKFORD = '0123456789ABCDEFGHJKMNPQRSTVWXYZ';

/** ULID: 48 bit milliseconds, 80 bit random, Crockford base32, 26 chars. */
function ulid(ms) {
  let t = Math.max(0, Math.floor(ms));
  let time = '';
  for (let i = 0; i < 10; i += 1) {
    time = CROCKFORD[t % 32] + time;
    t = Math.floor(t / 32);
  }
  const rand = crypto.randomBytes(10);
  let bits = 0;
  let acc = 0;
  let out = '';
  for (const byte of rand) {
    acc = (acc << 8) | byte;
    bits += 8;
    while (bits >= 5) {
      out += CROCKFORD[(acc >> (bits - 5)) & 31];
      bits -= 5;
    }
  }
  return time + out;
}

/**
 * IPv4 to its /24, IPv6 to its /64, the same cut as `_anonymize_ip` in the
 * API. IPv4-mapped IPv6 counts as IPv4. Anything unparseable is null rather
 * than the raw value: a raw address in the row is what the cut is for.
 */
function ipNet(raw) {
  let ip = String(raw || '').trim();
  if (ip.startsWith('[') && ip.endsWith(']')) ip = ip.slice(1, -1);
  const zone = ip.indexOf('%');
  if (zone !== -1) ip = ip.slice(0, zone);
  const mapped = /^::ffff:(\d+\.\d+\.\d+\.\d+)$/i.exec(ip);
  if (mapped) ip = mapped[1];
  if (net.isIPv4(ip)) return `${ip.split('.').slice(0, 3).join('.')}.0`;
  if (!net.isIPv6(ip)) return null;
  // Expand to eight groups, then keep four.
  let groups;
  let tail = ip;
  const v4 = /(\d+\.\d+\.\d+\.\d+)$/.exec(tail);
  if (v4) {
    const o = v4[1].split('.').map(Number);
    tail = tail.slice(0, -v4[1].length)
      + `${((o[0] << 8) | o[1]).toString(16)}:${((o[2] << 8) | o[3]).toString(16)}`;
  }
  if (tail.includes('::')) {
    const [head, rest] = tail.split('::');
    const h = head ? head.split(':') : [];
    const r = rest ? rest.split(':') : [];
    groups = h.concat(new Array(8 - h.length - r.length).fill('0'), r);
  } else {
    groups = tail.split(':');
  }
  const kept = groups.slice(0, 4).map((g) => (parseInt(g, 16) || 0).toString(16));
  return `${kept.join(':')}::`;
}

module.exports = { sha256, ulid, ipNet };
