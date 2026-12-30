/**
 * before_tool_call hook handler.
 *
 * Two checks for sensitive tool calls:
 *   1. own agentDid score (if cfg.agentDid set) >= cfg.minTrustScore
 *   2. every identifier in event.params that starts with `did:` is a complete
 *      DID with score >= cfg.minTrustScore. One that is no complete DID, or
 *      that the API rejects, blocks whatever cfg.failOpen says.
 *
 * Skipped when:
 *   - toolName starts with "moltrust_" (own tools — avoid recursion)
 *   - toolName not in any cfg.sensitivePrefixes AND cfg.gateAllTools is false.
 *     A tool of an MCP server is called <server>__<tool> by the host; a prefix
 *     matches the whole name or any part between the separators.
 *   - cfg.minTrustScore <= 0 (opt-in design)
 *
 * A score that is withheld, missing or not a number counts as below the
 * threshold and blocks, whatever cfg.failOpen says: the lookup succeeded and
 * returned no score (gateScore() in client.ts). 2.0.0-alpha.2 compared the
 * non-existent field `.score` and so let every DID through (external report
 * 19.12.2026).
 *
 * Failure mode (lookup errors — network, rate-limit, 5xx): controlled by
 * cfg.failOpen. Default cfg.failOpen=false → fail-CLOSED: block the call
 * with a clear blockReason ("API unreachable"). Opt-in cfg.failOpen=true →
 * warn-log and pass through (legacy v2.0.0-alpha.0 behavior, only for fleets
 * where availability beats trust-gating). See ADR 0001 + README "Security
 * Posture & Roadmap".
 */
import { gateScore, isRejectedDid, type MolTrustClient } from "../client.js";
import type {
  BeforeToolCallContext,
  BeforeToolCallEvent,
  BeforeToolCallResult,
  MolTrustConfig,
  OpenClawLogger,
} from "../openclaw-types.js";
import { extractDids, isCompleteDid, shown } from "../utils.js";

export interface BeforeToolCallDeps {
  cfg: Required<MolTrustConfig>;
  client: Pick<MolTrustClient, "getTrustScore">;
  logger: OpenClawLogger;
}

/** Between server and tool in the name of an MCP tool, e.g. wallet__pay_send. */
const MCP_SEPARATOR = "__";

function isSensitive(
  toolName: string,
  prefixes: string[],
  gateAll: boolean,
): boolean {
  if (gateAll) return true;
  // Every part, so that a server name with the separator in it hides nothing.
  const names = [toolName, ...toolName.split(MCP_SEPARATOR)];
  return prefixes.some((p) => names.some((n) => n.startsWith(p)));
}

export function makeBeforeToolCallHandler(deps: BeforeToolCallDeps) {
  const { cfg, client, logger } = deps;

  return async function beforeToolCall(
    event: BeforeToolCallEvent,
    _ctx: BeforeToolCallContext,
  ): Promise<BeforeToolCallResult> {
    const toolName = event.toolName;
    if (!toolName) return undefined;

    // Skip moltrust's own tools — avoid self-recursion. A tool of an MCP server
    // named moltrust_* is not one of them.
    if (toolName.startsWith("moltrust_") && !toolName.includes(MCP_SEPARATOR)) {
      return undefined;
    }

    if (!isSensitive(toolName, cfg.sensitivePrefixes, cfg.gateAllTools)) {
      return undefined;
    }

    if (cfg.minTrustScore <= 0) return undefined;

    // Check 1: own agent DID
    if (cfg.agentDid) {
      try {
        const score = gateScore(await client.getTrustScore(cfg.agentDid));
        if (score === null || score < cfg.minTrustScore) {
          const reason = `[moltrust] tool ${toolName} blocked: own agent ${cfg.agentDid} score ${score ?? "withheld/none"} < threshold ${cfg.minTrustScore}`;
          logger.warn(reason);
          return { block: true, blockReason: reason };
        }
      } catch (err) {
        const msg = (err as Error).message;
        if (cfg.failOpen) {
          logger.warn(
            `[moltrust] own DID score lookup failed (failOpen=true, allowing): ${msg}`,
          );
        } else {
          const reason = `[moltrust] tool ${toolName} blocked: own DID ${cfg.agentDid} score lookup failed and failOpen=false: ${msg}`;
          logger.warn(reason);
          return { block: true, blockReason: reason };
        }
      }
    }

    // Check 2: counterparty DIDs in params.
    // Lookups run in parallel via Promise.allSettled — sequential await per
    // counterparty was O(N × API-latency) and could add 200ms+ to a 4-DID
    // tool call. Block-priority is deterministic: first counterparty in
    // array order whose result triggers a block wins.
    const counterparties = extractDids(event.params).filter(
      (d) => d !== cfg.agentDid,
    );
    const malformed = counterparties.find((d) => !isCompleteDid(d));
    if (malformed !== undefined) {
      const reason = `[moltrust] tool ${toolName} blocked: counterparty ${shown(malformed)} is not a complete DID`;
      logger.warn(reason);
      return { block: true, blockReason: reason };
    }
    const results = await Promise.allSettled(
      counterparties.map((did) => client.getTrustScore(did)),
    );
    for (let i = 0; i < counterparties.length; i++) {
      const did = counterparties[i];
      const r = results[i];
      if (r.status === "fulfilled") {
        const score = gateScore(r.value);
        if (score === null || score < cfg.minTrustScore) {
          const reason = `[moltrust] tool ${toolName} blocked: counterparty ${did} score ${score ?? "withheld/none"} < threshold ${cfg.minTrustScore}`;
          logger.warn(reason);
          return { block: true, blockReason: reason };
        }
      } else {
        const msg = (r.reason as Error).message;
        if (isRejectedDid(r.reason)) {
          const reason = `[moltrust] tool ${toolName} blocked: no trust score for counterparty ${did}: ${msg}`;
          logger.warn(reason);
          return { block: true, blockReason: reason };
        }
        if (cfg.failOpen) {
          logger.warn(
            `[moltrust] counterparty ${did} lookup failed (failOpen=true, allowing): ${msg}`,
          );
        } else {
          const reason = `[moltrust] tool ${toolName} blocked: counterparty ${did} score lookup failed and failOpen=false: ${msg}`;
          logger.warn(reason);
          return { block: true, blockReason: reason };
        }
      }
    }

    return undefined;
  };
}
