/**
 * Vendored subset of the OpenClaw plugin SDK types, read from the openclaw
 * package 2026.12.18 (dist/config-contracts-*.d.ts, docs/plugins/hooks).
 * Vendored so that the plugin has no runtime dependency on the host package.
 *
 * Types cannot show whether a host still calls a hook. That is what
 * tests/host/host-lab.mjs is for; .github/workflows/openclaw-host.yml runs it
 * on the oldest declared host (package.json, openclaw.compat.pluginApi) and on
 * npm's latest. Set the floor only to a version that run has passed on.
 */

// ─── Logger ──────────────────────────────────────────────────────────────────

export interface OpenClawLogger {
  debug(msg: string, ...args: unknown[]): void;
  info(msg: string, ...args: unknown[]): void;
  warn(msg: string, ...args: unknown[]): void;
  error(msg: string, ...args: unknown[]): void;
}

// ─── Hook event/context shapes (subset of upstream) ──────────────────────────

export interface BeforeInstallEvent {
  targetType?: string;
  /** Plugin id or skill name. */
  targetName?: string;
  request?: { kind?: string; mode?: "install" | "update"; requestedSpecifier?: string };
  plugin?: { pluginId?: string; packageName?: string; manifestId?: string; version?: string };
  skill?: { installId?: string };
}
export type BeforeInstallContext = Record<string, unknown>;
export type BeforeInstallResult =
  | undefined
  | void
  | { block?: boolean; blockReason?: string };

export interface BeforeToolCallEvent {
  toolName: string;
  params: Record<string, unknown>;
  runId?: string;
  toolCallId?: string;
}
export interface BeforeToolCallContext {
  sessionKey?: string;
  channelId?: string;
  accountId?: string;
  conversationId?: string;
}
export type BeforeToolCallResult =
  | undefined
  | void
  | { block?: boolean; blockReason?: string };

export interface BeforeDispatchEvent {
  content?: string;
  channel?: string;
  sessionKey?: string;
  senderId?: string;
  isGroup?: boolean;
}
export interface BeforeDispatchContext {
  channelId?: string;
  accountId?: string;
  conversationId?: string;
  senderId?: string;
}
/** `handled: true` ends the turn before the model; `text` goes to the sender. */
export interface BeforeDispatchResult {
  handled: boolean;
  text?: string;
}

export interface GatewayStartEvent {
  port?: number;
}
export type GatewayStartContext = Record<string, unknown>;
export type GatewayStartResult = void | undefined;

// ─── Hook map ────────────────────────────────────────────────────────────────

export interface OpenClawHooks {
  before_install: (
    event: BeforeInstallEvent,
    ctx: BeforeInstallContext,
  ) => BeforeInstallResult | Promise<BeforeInstallResult>;
  before_tool_call: (
    event: BeforeToolCallEvent,
    ctx: BeforeToolCallContext,
  ) => BeforeToolCallResult | Promise<BeforeToolCallResult>;
  before_dispatch: (
    event: BeforeDispatchEvent,
    ctx: BeforeDispatchContext,
  ) => BeforeDispatchResult | undefined | Promise<BeforeDispatchResult | undefined>;
  gateway_start: (
    event: GatewayStartEvent,
    ctx: GatewayStartContext,
  ) => GatewayStartResult | Promise<GatewayStartResult>;
  gateway_stop?: () => void | Promise<void>;
}

// ─── v1 surface kept (tools, commands, services, RPC, CLI) ───────────────────

export interface ToolResult {
  content: Array<{ type: "text"; text: string }>;
  details: unknown;
}

export interface ToolSpec {
  name: string;
  description: string;
  parameters: Record<string, unknown>;
  execute: (toolCallId: string, params: Record<string, unknown>) => Promise<ToolResult>;
}

export interface CommandSpec {
  name: string;
  description: string;
  acceptsArgs?: boolean;
  requireAuth?: boolean;
  handler: (
    ctx: { args?: string },
  ) => Promise<{ text: string }> | { text: string };
}

export interface ServiceSpec {
  id: string;
  start: () => Promise<void> | void;
  stop?: () => Promise<void> | void;
}

export type GatewayMethodHandler = (env: {
  params?: Record<string, unknown>;
  respond: (ok: boolean, data: unknown) => void;
}) => Promise<void> | void;

export type CliRegistrar = (env: { program: unknown }) => void;

// ─── Plugin API ──────────────────────────────────────────────────────────────

export interface OpenClawPluginApi {
  pluginConfig?: unknown;
  config?: { plugins?: { entries?: Record<string, { config?: unknown }> } };
  logger: OpenClawLogger;
  on<K extends keyof OpenClawHooks>(
    hook: K,
    handler: NonNullable<OpenClawHooks[K]>,
  ): void;
  registerTool?(spec: ToolSpec): void;
  registerCommand?(spec: CommandSpec): void;
  registerService?(spec: ServiceSpec): void;
  registerGatewayMethod?(name: string, handler: GatewayMethodHandler): void;
  registerCli?(registrar: CliRegistrar, opts?: { commands?: string[] }): void;
}

// ─── Plugin config consumed at runtime ───────────────────────────────────────

export interface MolTrustConfig {
  apiKey?: string;
  apiUrl?: string;
  minTrustScore?: number;
  agentDid?: string;
  verifyOnStart?: boolean;
  sensitivePrefixes?: string[];
  gateAllTools?: boolean;
  installAllowlist?: string[];
  installBlocklist?: string[];
  cacheTtlMs?: number;
  failOpen?: boolean;
  registerMoltrustTools?: boolean;
}

export const DEFAULT_CONFIG: Required<MolTrustConfig> = {
  apiKey: "",
  apiUrl: "https://api.moltrust.ch",
  minTrustScore: 0,
  agentDid: "",
  verifyOnStart: false,
  sensitivePrefixes: ["pay_", "transfer_", "x402_", "agent_call_"],
  gateAllTools: false,
  installAllowlist: [],
  installBlocklist: [],
  cacheTtlMs: 10_000,
  failOpen: false,
  registerMoltrustTools: true,
};
