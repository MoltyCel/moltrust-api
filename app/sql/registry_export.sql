-- registry-proof export. Read-only. Produces one JSON object per line.
--
-- Snapshot boundary: anchors and registrations from the cutoff onwards are out,
-- so the file is stable while new agents keep arriving.
--
-- The platform universe is an allow-list, not a deny-list. A platform that is
-- not named in one of the bucket lists below produces no row at all, and the
-- counted total is exactly the sum of the counted buckets.
-- AS_OF is supplied by the caller (-v AS_OF=...). No default: a snapshot that
-- silently falls back to a date in the file is a snapshot nobody chose.

WITH
bucket_map(platform, bucket) AS (VALUES
  -- paid bounty rounds, itemised row by row
  ('taskmarket','bounty'), ('a2a','bounty'),
  -- partners, aggregated into a single row downstream
  ('ownify','partner'), ('klaw','partner'),
  -- everything that registered on its own
  ('moltbook','organic'), ('base','organic'), ('agentnexus','organic'),
  ('github','organic'), ('kubernetes','organic'), ('openclaw','organic'),
  ('openclaw-k8s','organic'), ('clawhub','organic'), ('generic','organic'),
  ('custom','organic'), ('solana','organic'),
  -- registered by one of our client packages on its first call, because the
  -- caller carried no DID (ops WM-2 point 4); each package sends its own value
  ('usage-x402','usage'), ('usage-enforce','usage'), ('usage-mcp','usage'),
  -- registered by our Paperclip plugin (MoltyCel/paperclip-moltrust) when a
  -- company hires an agent; it sends platform=paperclip (ops ZHC-1B)
  ('paperclip','usage'),
  -- registered in one call by /identity/register-usage, offered in the answers
  -- to callers that carry no DID (ops WM-3)
  ('usage-api','usage'),
  -- ours; carried in the file, never counted in the headline
  ('test','own_test'), ('system','own_test'), ('moltrust','own_test'), ('gate','own_test')
),
-- Our own agents, by DID (ops ADOPT-4, adoption analysis 2026-12-06). The
-- platform says where an agent registered, not whose it is: TrustScout and
-- our Moltbook account registered as 'moltbook', moltrust-vet as 'clawhub',
-- and all three sat in `organic`. A DID named here, and every agent with
-- agent_type 'system', lands in own_test whatever its platform. This is a
-- positive list on purpose (CLAUDE.md, "Ein Ausschluss steht als
-- Positivliste"): whoever registers a new agent of ours adds a line here.
-- app/registry_export.py refuses to build a file in which any of these, or any
-- system agent, sits in a counted bucket.
own_agents(did, why) AS (VALUES
  ('did:moltrust:d34ed796a4dc4698', 'TrustScout (moltguard_v1), framework moltrust-swarm, publisher CryptoKRI GmbH'),
  ('did:moltrust:157224190be24072', 'moltrust-vet, our ClawHub skill; agent_type system since 2026-09-21'),
  ('did:moltrust:9ada2a270a234ba9', 'moltrust-agent, our Moltbook account (MOLTBOOK_AGENT_DID)'),
  ('did:moltrust:72fcfe1ef51748a2', 'registered from the operator host /24 (app/funnel.py INTERNAL_IP_PREFIXES)')
),
-- Paid rounds, by the start of the source an agent recorded at registration
-- (ops AGENTS-1000-1221). The platform is the agent's own choice: on 2026-12-22
-- a paid campaign entry had sent platform=custom and stood in `organic`, and two
-- paid registrations of the round before stood in `usage`. Both buckets are read
-- as reach. Whoever starts a paid round with a new source adds a line here. A
-- row moves from organic or usage to bounty; partners and own_test stay, and a
-- platform missing from bucket_map still produces no row.
paid_rounds(prefix, why) AS (VALUES
  ('agents1000', 'taskmarket campaign AGENTS-1000, paid per entry'),
  ('agents-w0', 'weekly taskmarket rounds agents-w01 to agents-w04, paid per entry'),
  ('wm3-bounty', 'WM-3 rounds, paid per registration')
),
anch AS (
  SELECT c.subject_did AS did, c.id AS cred_id, c.credential_type, c.issued_at, c.proof_value,
         k.tx_hash, k.block, k.merkle_root, k.merkle_proof, k.anchored_at
    FROM credentials c
    JOIN credential_anchors k ON k.credential_id = c.id
   WHERE k.anchored_at < :'AS_OF'
),
-- Endpoints a bounty task text prescribed. A call there shows the agent followed
-- the task, not that it found a use of its own; one list for every column below.
-- agents/proof_post.py SCRIPTED_ENDPOINTS is covered by this list (a test checks).
scripted(pats) AS (VALUES (ARRAY[
  '/identity/verify/%','/skill/trust-score/%','/identity/erc8004/register%',
  '/identity/bind%','/identity/nonce%','/credentials/track-record%',
  '/auth/signup-did%'])),
-- A loop is not activation (ops ADOPT-4). On 2026-12-06 one bounty DID counted
-- as activated with 1 750 of its 1 750 authenticated calls on /identity/spiffe,
-- roughly every three minutes: a script that kept running, not an agent that
-- found a use. Two signs, either one is enough:
--   one_endpoint  more than max_share of the DID's authenticated calls go to a
--                 single endpoint, once it has made at least min_calls. Below
--                 that floor one or two calls are a visit, not a loop.
--   cadence       the pauses between its calls (gaps of min_pause_s or more)
--                 keep a beat: at least min_pauses of them, and cadence_share
--                 of those within cadence_tol of their median. A daily cron
--                 at 04:00 is the case this catches.
-- Endpoints are compared with the query string cut off and any DID in the path
-- replaced, so a loop over many DIDs on one route is still one endpoint.
loop_rule(max_share, min_calls, min_pause_s, min_pauses, cadence_tol, cadence_share) AS (VALUES
  (0.95, 20, 60, 5, 0.02, 0.80)),
auth AS (
  SELECT r.agent_did AS did, r.ts,
         regexp_replace(split_part(r.endpoint, '?', 1), 'did:[^/]+', ':did', 'g') AS ep
    FROM request_log r
   WHERE r.agent_did IS NOT NULL
     AND r.ts < :'AS_OF'
),
ep_share AS (
  SELECT did, sum(n) AS calls, max(n)::numeric / sum(n) AS top_share
    FROM (SELECT did, ep, count(*) AS n FROM auth GROUP BY did, ep) e
   GROUP BY did
),
pauses AS (
  SELECT g.did, g.gap
    FROM (SELECT did, extract(epoch FROM ts - lag(ts) OVER (PARTITION BY did ORDER BY ts)) AS gap
            FROM auth) g
   CROSS JOIN loop_rule l
   WHERE g.gap >= l.min_pause_s
),
cadence AS (
  SELECT p.did, count(*) AS pauses,
         count(*) FILTER (WHERE abs(p.gap - m.med) <= l.cadence_tol * m.med) AS on_beat
    FROM pauses p
    JOIN (SELECT did, percentile_cont(0.5) WITHIN GROUP (ORDER BY gap) AS med
            FROM pauses GROUP BY did) m ON m.did = p.did
   CROSS JOIN loop_rule l
   GROUP BY p.did
),
looped AS (
  SELECT s.did,
         CASE WHEN s.calls >= l.min_calls AND s.top_share > l.max_share THEN 'one_endpoint'
              WHEN c.pauses >= l.min_pauses
                   AND c.on_beat::numeric / c.pauses >= l.cadence_share THEN 'cadence'
         END AS reason
    FROM ep_share s
   CROSS JOIN loop_rule l
    LEFT JOIN cadence c ON c.did = s.did
),
act AS (
  SELECT r.agent_did AS did,
         bool_or(NOT (r.endpoint LIKE ANY (s.pats))) AND lp.reason IS NULL AS activated,
         CASE WHEN lp.reason IS NULL THEN
           min(CASE WHEN NOT (r.endpoint LIKE ANY (s.pats))
               THEN regexp_replace(r.endpoint,'^(/[^/]+(/[^/]+)?).*','\1') END)
         END                                                              AS act_prefix,
         max(r.ts) AS last_call,
         lp.reason AS loop_reason
    FROM request_log r CROSS JOIN scripted s
    LEFT JOIN looped lp ON lp.did = r.agent_did
   WHERE r.agent_did IS NOT NULL
     AND r.ts < :'AS_OF'   -- the activation window ends at the snapshot too, or the figure drifts
   GROUP BY r.agent_did, lp.reason
),
-- Cohort figures (ops G6). Came back: an independent call seven days or more
-- after registration. Brought: the counted referrals recorded before the cut.
ret AS (
  SELECT DISTINCT r.agent_did AS did
    FROM request_log r
    JOIN agents a2 ON a2.did = r.agent_did
    CROSS JOIN scripted s
   WHERE r.ts < :'AS_OF'
     AND r.ts >= a2.created_at + interval '7 days'
     AND NOT (r.endpoint LIKE ANY (s.pats))
     AND NOT EXISTS (SELECT 1 FROM looped lp
                      WHERE lp.did = r.agent_did AND lp.reason IS NOT NULL)
),
-- Who brought whom (ops G2). This gathers facts and decides nothing: the rule
-- that says which referral counts lives in app/referral.py, so the credential,
-- /identity/verify, this file and the cohort figures cannot drift apart.
refer AS (
  SELECT f.referrer_did AS did,
         json_agg(json_build_object(
           'did',       f.did,
           'self',      (f.did = f.referrer_did),
           'mutual',    EXISTS (SELECT 1 FROM agent_referrals b
                                 WHERE b.did = f.referrer_did
                                   AND b.referrer_did = f.did),
           'unknown',   (ra.did IS NULL),
           'revoked',   (ra.revoked_at IS NOT NULL),
           'activated', coalesce(ract.activated, false)
         ) ORDER BY f.did) AS referred
    FROM agent_referrals f
    LEFT JOIN agents ra ON ra.did = f.did
    LEFT JOIN act ract ON ract.did = f.did
   WHERE f.recorded_at < :'AS_OF'
   GROUP BY f.referrer_did
)
SELECT row_to_json(t) FROM (
  SELECT a.did,
         -- ours first, whatever the platform says (own_agents above)
         CASE WHEN own.did IS NOT NULL OR a.agent_type = 'system'
              THEN 'own_test'
              -- a paid registration is never reach (paid_rounds above)
              WHEN m.bucket IN ('organic','usage')
                   AND EXISTS (SELECT 1 FROM paid_rounds p
                                WHERE starts_with(src.source, p.prefix))
              THEN 'bounty'
              ELSE m.bucket END                            AS bucket,
         -- Not published (app/registry_export.py names the public fields).
         -- Carried so the export can check its own invariant and so the
         -- windowed figures in app/public_count.py need no second query.
         a.platform                                        AS platform,
         a.agent_type                                      AS agent_type,
         coalesce(own.why,
                  CASE WHEN a.agent_type = 'system' THEN 'agent_type system' END) AS own_reason,
         (act.did IS NOT NULL)                             AS authenticated,
         act.loop_reason                                   AS loop_reason,
         a.created_at::date::text                          AS registered,
         (a.created_at < '2026-09-14'::date)               AS before_telemetry_cutoff,
         coalesce(act.activated, false)                    AS activated,
         act.act_prefix                                    AS activated_endpoint_prefix,
         act.last_call::date::text                         AS last_independent_call_day,
         to_char(a.created_at,'IYYY-"W"IW')                AS cohort_week,
         (a.created_at <= :'AS_OF'::timestamp - interval '7 days') AS mature_7d,
         (ret.did IS NOT NULL)                             AS returned_7d,
         coalesce(refer.referred, '[]'::json)              AS referred,
         -- Channel attribution (ops AMB-1): who named this agent's referrer,
         -- and which surface it says it came from. Carried for the per-channel
         -- cohort line in app/kohorten.py; the registry proof does not publish
         -- either column (app/registry_export.py names its public fields).
         src.source                                        AS source,
         byref.referrer_did                                AS referrer_did,
         (SELECT json_agg(json_build_object(
                    'credential_id', x.cred_id, 'credential_type', x.credential_type,
                    'issued_at', to_char(x.issued_at,'YYYY-MM-DD"T"HH24:MI:SS.US'),
                    'merkle_proof', x.merkle_proof,
                    'anchor_tx', x.tx_hash, 'anchor_block', x.block)
                  ORDER BY x.cred_id)
            FROM anch x WHERE x.did = a.did)               AS anchors
    FROM agents a
    JOIN bucket_map m ON m.platform = coalesce(a.platform,'')
    LEFT JOIN own_agents own ON own.did = a.did
    LEFT JOIN act ON act.did = a.did
    LEFT JOIN ret ON ret.did = a.did
    LEFT JOIN refer ON refer.did = a.did
    LEFT JOIN agent_source src ON src.did = a.did
    LEFT JOIN agent_referrals byref ON byref.did = a.did AND byref.recorded_at < :'AS_OF'
   WHERE a.revoked_at IS NULL
     AND a.created_at < :'AS_OF'
     AND EXISTS (SELECT 1 FROM anch x WHERE x.did = a.did)
   ORDER BY a.created_at, a.did
) t;
