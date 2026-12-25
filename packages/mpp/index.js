const https = require('https');

const MOLTRUST_API = 'https://api.moltrust.ch';
const CACHE_TTL = 300000; // 5 min
// Where a denied caller registers: the address /trust/gate gives as register_url.
const REGISTER_URL = 'https://api.moltrust.ch/identity/register-pop';
const scoreCache = new Map();

async function getScore(wallet) {
  const cached = scoreCache.get(wallet);
  if (cached && Date.now() - cached.ts < CACHE_TTL) return cached.score;

  return new Promise((resolve) => {
    https.get(`${MOLTRUST_API}/wallet/${wallet}`, (res) => {
      let data = '';
      res.on('data', d => data += d);
      res.on('end', () => {
        try {
          const json = JSON.parse(data);
          // A wallet whose DID is revoked scores 0. /wallet answers it with
          // trust_score null, so without this line the shadow_score below
          // (25-40) would stand in for it.
          const revoked = Boolean(json.revoked) || json.grade === 'REVOKED';
          // trust_score is the score of a registered wallet; shadow_score is
          // only the activity estimate for wallets without one. `??` keeps a
          // trust_score of 0 as 0.
          const score = revoked ? 0 : (json.trust_score ?? json.shadow_score ?? 0);
          scoreCache.set(wallet, { score, ts: Date.now() });
          resolve(score);
        } catch { resolve(null); }
      });
    }).on('error', () => resolve(null));
  });
}

/**
 * Extract payer wallet from MPP/Payment Authorization header.
 *
 * mppx credential format (Authorization: Payment <base64>):
 * {
 *   challenge: { id, intent, method, realm, request: { amount, currency, recipient } },
 *   payload: { signature: "0x..." },
 *   source: "did:pkh:eip155:<chainId>:<address>"   ← payer address lives here
 * }
 *
 * Only `source` is read ("did:pkh:eip155:<chainId>:0xAddress",
 * "<chainId>:0xAddress" or "0xAddress"). It is the one field mppx binds to
 * the payer. `payload.address` and a top-level `from` are not verified by
 * mppx, so a credential without a source names no wallet.
 */
function extractWalletFromMPP(req) {
  const auth = req.headers['authorization'] || '';

  // Hard cap on the Authorization header before regex match. Without this
  // bound, the `\s+(.+)$` pattern below is polynomial-quadratic on
  // pathological inputs (a long header full of whitespace). 8 KiB is
  // generous for legitimate MPP envelopes.
  if (auth.length > 8192) return null;

  // mppx uses "Payment" prefix. Use bounded `\s{1,8}` and a non-greedy
  // grouping to avoid the polynomial backtracking case altogether.
  const match = auth.match(/^(?:Payment|MPP)\s{1,8}(\S.*)$/i);
  if (!match) return null;

  try {
    const json = JSON.parse(Buffer.from(match[1], 'base64').toString('utf8'));

    // The address is the last segment of the source. Nothing else in the
    // credential is a fallback: mppx settles a credential without a source
    // against the on-chain sender, which need not be any address named here.
    if (typeof json.source !== 'string') return null;
    const addr = json.source.split(':').pop();
    return /^0x[0-9a-fA-F]{40}$/.test(addr) ? addr : null;
  } catch { return null; }
}

function requireScore(options = {}) {
  const {
    minScore = 60,
    onDeny = null,
    allowUnregistered = false,
    // Published in 1.0.3 from a tree that never reached this repo; restored in
    // 1.0.4 so that a caller who set 'closed' keeps it (ops NPM-HYG).
    failBehavior = 'open',
  } = options;

  return async function moltrustMPPMiddleware(req, res, next) {
    const wallet = extractWalletFromMPP(req);

    if (!wallet) {
      if (allowUnregistered) return next();
      return res.status(403).json({
        error: 'trust_check_failed',
        reason: 'no_wallet_in_mpp_credential',
        message: 'No wallet address found in MPP Authorization credential.',
        register: REGISTER_URL
      });
    }

    const score = await module.exports.getScore(wallet);

    if (score === null) {
      if (failBehavior === 'closed') {
        return res.status(403).json({
          error: 'trust_api_unavailable',
          message: 'MolTrust API is unreachable. Request denied (failBehavior: closed).',
          wallet,
        });
      }
      // Fail-open (the default): if MolTrust API is unreachable, allow the request
      req.moltrust = { wallet, score: null, protocol: 'mpp', failOpen: true };
      return next();
    }

    if (score < minScore) {
      if (onDeny) return onDeny(req, res, { wallet, score, minScore });
      return res.status(403).json({
        error: 'trust_score_insufficient',
        wallet,
        score,
        required: minScore,
        message: `Trust score ${score} is below required ${minScore}.`,
        profile: `https://moltrust.ch/wallet/${wallet}`,
        register: REGISTER_URL
      });
    }

    req.moltrust = { wallet, score, protocol: 'mpp' };
    next();
  };
}

module.exports = { requireScore, getScore, extractWalletFromMPP };
