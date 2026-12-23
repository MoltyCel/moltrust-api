/**
 * before_install hook handler.
 *
 * Returning `{ block: true, blockReason }` stops the install. The host runs
 * this hook only in a process that has loaded the plugins, i.e. for installs
 * that go through the gateway. `openclaw plugins install` on the command line
 * does not reach it; `security.installPolicy` in the host's config covers both
 * (docs/plugins/hooks/lifecycle.md in the openclaw package).
 *
 * Strategy: compare the name of what is being installed with the configured
 * lists. A plugin is named by its package name, or by its plugin id when it
 * comes without a package; a skill is named by its skill name
 * (event.targetName). With an allowlist set, an install without any name is
 * blocked. We do not read DIDs from the filesystem here: that depends on the
 * plugin's layout and is too fragile for an install-time decision.
 */
import type {
  BeforeInstallContext,
  BeforeInstallEvent,
  BeforeInstallResult,
  MolTrustConfig,
  OpenClawLogger,
} from "../openclaw-types.js";

export interface BeforeInstallDeps {
  cfg: Required<MolTrustConfig>;
  logger: OpenClawLogger;
}

export function makeBeforeInstallHandler(deps: BeforeInstallDeps) {
  const { cfg, logger } = deps;

  return function beforeInstall(
    event: BeforeInstallEvent,
    _ctx: BeforeInstallContext,
  ): BeforeInstallResult {
    const name =
      event.plugin?.packageName ??
      event.plugin?.pluginId ??
      event.targetName ??
      event.request?.requestedSpecifier;

    const block = (why: string): BeforeInstallResult => {
      const reason = `[moltrust] install blocked: ${name ?? "unnamed package"} ${why}`;
      logger.warn(reason);
      return { block: true, blockReason: reason };
    };

    if (name && cfg.installBlocklist.includes(name)) {
      return block("is on the install blocklist");
    }
    if (cfg.installAllowlist.length > 0 && !(name && cfg.installAllowlist.includes(name))) {
      return block("is not on the install allowlist");
    }
    return undefined;
  };
}
