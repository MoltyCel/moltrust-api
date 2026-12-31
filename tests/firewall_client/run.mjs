// The published @moltrust/agent-firewall against a registry under test.
//
//   node run.mjs <registry url> <did> <number of events to wait for>
//
// Caches the verified score of <did>, prints "ready", waits for a line on
// stdin, polls once and prints what the client made of the events as JSON.
import { once } from 'node:events';
import { MoltrustCaepClient } from '@moltrust/agent-firewall';

const [registryUrl, did, expected] = process.argv.slice(2);
const seen = { events: [], did_revoked: [], dropped: [], other_warnings: [] };
const logger = {
  warn: (msg, meta) =>
    (msg.startsWith('dropping malformed CAEP event') ? seen.dropped : seen.other_warnings).push([msg, String(meta?.message ?? JSON.stringify(meta))]),
};
const client = new MoltrustCaepClient({
  registryUrl,
  dangerouslyAllowHttp: true,
  dropUnsignedEvents: false,
  autoVerify: false,
  logger,
  polling: { watch: [did], logger, dangerouslyAllowHttp: true, registryUrl },
});
client.on('event', (e) => seen.events.push(e));
client.on('did_revoked', (d) => seen.did_revoked.push(d));

await client.getVerifiedScore(did);
seen.cached_before = client.cache.get(did) !== undefined && client.cache.get(did) !== null;
console.log('ready');
await once(process.stdin, 'data');

await client.start();
const deadline = Date.now() + 15_000;
while (seen.events.length + seen.dropped.length < Number(expected) && Date.now() < deadline) {
  await new Promise((r) => setTimeout(r, 50));
}
await new Promise((r) => setTimeout(r, 100));
seen.cached_after = client.cache.get(did) !== undefined && client.cache.get(did) !== null;
console.log(JSON.stringify(seen));
process.exit(0);
