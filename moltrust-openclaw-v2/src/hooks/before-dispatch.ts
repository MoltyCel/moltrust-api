/**
 * before_dispatch hook handler: gates inbound messages by the sender's score.
 *
 * The host calls it for every inbound message before the model runs.
 * `{ handled: true, text }` ends the turn there and sends `text` to the sender.
 * Up to 2.0.0-alpha.3 this was an inbound_claim handler, which a current host
 * calls only for conversations bound to the plugin; this plugin binds none
 * (ops DEFEKT-OPENCLAW-HOST-1223).
 *
 * Strategy:
 *   - cfg.minTrustScore <= 0 → no-op
 *   - the sender is gated when event.senderId starts with `did:`. The event
 *     carries no other identity, so a phone number or a chat handle passes.
 *   - a sender id that starts with `did:` and is no complete DID is refused
 *     without a lookup, whatever cfg.failOpen says; so is one the API rejects
 *   - score below the threshold → claim the message with a warning
 *   - a withheld, missing or non-numeric score counts as below the threshold,
 *     whatever cfg.failOpen says (gateScore() in client.ts)
 *
 * Failure mode (lookup errors): cfg.failOpen=false (default) refuses the
 * message, cfg.failOpen=true logs and passes it. The host logs and continues
 * when a before_dispatch handler throws or times out, which would let the
 * message through, so every failure has to end in a return value here.
 * See ADR 0001 + README "Security Posture & Roadmap".
 */
import { gateScore, isRejectedDid, type MolTrustClient } from "../client.js";
import type {
  BeforeDispatchContext,
  BeforeDispatchEvent,
  BeforeDispatchResult,
  MolTrustConfig,
  OpenClawLogger,
} from "../openclaw-types.js";
import { claimsDid, isCompleteDid, shown } from "../utils.js";

export interface BeforeDispatchDeps {
  cfg: Required<MolTrustConfig>;
  client: Pick<MolTrustClient, "getTrustScore">;
  logger: OpenClawLogger;
}

export function makeBeforeDispatchHandler(deps: BeforeDispatchDeps) {
  const { cfg, client, logger } = deps;

  return async function beforeDispatch(
    event: BeforeDispatchEvent,
    _ctx: BeforeDispatchContext,
  ): Promise<BeforeDispatchResult | undefined> {
    if (cfg.minTrustScore <= 0) return undefined;

    const senderDid = event.senderId;
    if (!senderDid || !claimsDid(senderDid)) return undefined;

    const complete = isCompleteDid(senderDid);
    const refuse = (why: string): BeforeDispatchResult => {
      const reason = `Inbound message from ${complete ? senderDid : shown(senderDid)} blocked: ${why}`;
      logger.warn(`[moltrust] ${reason}`);
      return { handled: true, text: `⚠️ ${reason}` };
    };

    if (!complete) return refuse("the sender id is not a complete DID");

    try {
      const score = gateScore(await client.getTrustScore(senderDid));
      if (score === null || score < cfg.minTrustScore) {
        return refuse(`trust score ${score ?? "withheld/none"} < ${cfg.minTrustScore}`);
      }
    } catch (err) {
      const msg = (err as Error).message;
      if (isRejectedDid(err)) return refuse(`no trust score for this DID: ${msg}`);
      if (!cfg.failOpen) {
        return refuse(`trust score lookup failed and failOpen=false: ${msg}`);
      }
      logger.warn(
        `[moltrust] inbound DID ${senderDid} lookup failed (failOpen=true, allowing): ${msg}`,
      );
    }
    return undefined;
  };
}
