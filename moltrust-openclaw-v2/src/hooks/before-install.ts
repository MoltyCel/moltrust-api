/**
 * before_install hook handler.
 *
 * Returning `{ block: true, blockReason }` stops the install. The host runs
 * this hook only in a process that has loaded the plugins, i.e. for installs
 * that go through the gateway. `openclaw plugins install` on the command line
 * does not reach it; `security.installPolicy` in the host's config covers both
 * (docs/plugins/hooks/lifecycle.md in the openclaw package).
 *
 * Strategy: compare the names of what is being installed with the configured
 * lists. The host gives a package name, a plugin id, a skill name
 * (event.targetName) and the requested package, and leaves out what it does not
 * know: a bundle from npm comes without its package name.
 *
 *   - The blocklist matches any of these names.
 *   - The allowlist accepts one: the package name, else the plugin id or skill
 *     name. A plugin picks its own id, so an id does not vouch for a package
 *     whose name is known.
 *   - With either list set, an install without any name is blocked.
 *
 * We do not read DIDs from the filesystem here: that depends on the plugin's
 * layout and is too fragile for an install-time decision.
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

/** `npm:@scope/name@1.0.0` → `@scope/name`. A path stays a path. */
function requestedPackage(specifier: string | undefined): string | undefined {
  return specifier?.replace(/^npm:/, "").replace(/(?<=.)@[^@/]*$/, "");
}

export function makeBeforeInstallHandler(deps: BeforeInstallDeps) {
  const { cfg, logger } = deps;

  return function beforeInstall(
    event: BeforeInstallEvent,
    _ctx: BeforeInstallContext,
  ): BeforeInstallResult {
    // Most specific first; the first one is the name the allowlist checks.
    const names = [
      event.plugin?.packageName,
      event.plugin?.pluginId,
      event.targetName,
      requestedPackage(event.request?.requestedSpecifier),
    ].filter((n): n is string => Boolean(n));
    const [name] = names;

    const block = (what: string, why: string): BeforeInstallResult => {
      const reason = `[moltrust] install blocked: ${what} ${why}`;
      logger.warn(reason);
      return { block: true, blockReason: reason };
    };

    if (!name) {
      return cfg.installBlocklist.length > 0 || cfg.installAllowlist.length > 0
        ? block("unnamed package", "cannot be checked against the install lists")
        : undefined;
    }
    const listed = names.find((n) => cfg.installBlocklist.includes(n));
    if (listed) return block(listed, "is on the install blocklist");
    if (cfg.installAllowlist.length > 0 && !cfg.installAllowlist.includes(name)) {
      return block(name, "is not on the install allowlist");
    }
    return undefined;
  };
}
