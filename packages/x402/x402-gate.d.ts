/** Receiver-side gate for x402 payments. See x402-gate.js and the README. */

export const EXTENSION_KEY: 'moltrust';
export const RECEIPT_VERSION: 'moltrust-x402/v2';
/** Binds neither resource nor validity window; accepted only with `acceptLegacyV1: true`. */
export const LEGACY_RECEIPT_VERSION: 'moltrust-x402/v1';
export const OUTCOME_ALLOW: 'allow';
export const OUTCOME_DENY: 'deny';
export const OUTCOME_STEP_UP: 'step_up';
export const X402_VERB: 'x402.pay';
export const PAYMENT_HEADER: 'PAYMENT-SIGNATURE';
/** `expectedResource: ANY_RESOURCE`: no resource.url comparison. Only for a facilitator, which delivers no resource. */
export const ANY_RESOURCE: unique symbol;

export class ReceiptError extends Error {}

export type Verdict = 'PERMIT' | 'DENY' | 'PENDING';

export type DecisionReason =
  | 'ok'
  | 'receipt_missing'
  | 'receipt_invalid'
  | 'mandate_not_accepted'
  | 'receipt_tampered'
  | 'receipt_not_bound'
  | 'verdict_not_permit'
  | 'step_up_required'
  | 'payment_unreadable'
  | 'check_failed';

/** The transaction recomputed from an x402 payment (derivation rule in the README). */
export interface X402Transaction {
  action: { verb: 'x402.pay'; scheme: string; network: string; asset: string };
  from: string;
  to: string;
  amount: number;
  nonce: string;
  /** resource.url; absent only under the legacy v1 rule. */
  resource?: string;
  /** authorization.validAfter; absent only under the legacy v1 rule. */
  valid_after?: number;
  /** authorization.validBefore; absent only under the legacy v1 rule. */
  valid_before?: number;
}

/** allow: bound PERMIT. step_up: bound PENDING, approve at POST /enforce/ratify. deny: the rest. */
export type Outcome = 'allow' | 'deny' | 'step_up';

export interface PaymentDecision {
  /** Never true by omission. */
  allowed: boolean;
  reason: DecisionReason;
  detail: string;
  verdict: Verdict | null;
  core_digest: string | null;
  mandate_digest: string | null;
  transaction: X402Transaction | null;
  outcome: Outcome;
}

/** Return true for a mandate this receiver accepts for this payer. Anything else aborts. */
export type AcceptMandate = (
  mandate: Record<string, unknown>,
  mandateDigest: string,
  payer: string,
) => boolean;

export interface MoltrustReceipt {
  version: 'moltrust-x402/v2' | 'moltrust-x402/v1';
  mandate: Record<string, unknown>;
  record: { core: Record<string, unknown>; core_digest: string };
  ancestors?: Record<string, unknown>[];
}

/** Hook context as passed by x402ResourceServer and x402Facilitator (@x402/core). */
export interface HookContext {
  paymentPayload: unknown;
  requirements?: unknown;
  /** Set by x402HTTPResourceServer; `requestUrl` reads `request.adapter.getUrl()`. */
  transportContext?: unknown;
  [key: string]: unknown;
}

/**
 * The resource this server delivers for the request: a fixed URL, a function
 * of the hook context (`requestUrl` or your own), or `ANY_RESOURCE` for a
 * facilitator. `resource.url` of the payment must equal it, compared as sent.
 */
export type ExpectedResource = string | ((context: HookContext) => string) | typeof ANY_RESOURCE;

export type HookResult = void | { abort: true; reason: string; message?: string };

export function x402Transaction(
  paymentPayload: unknown,
  requirements?: unknown,
  options?: { version?: 'moltrust-x402/v2' | 'moltrust-x402/v1' },
): X402Transaction;
export function mandateDigest(mandate: unknown): string | null;
export function trustMandates(...digests: Array<string | string[]>): AcceptMandate;
export function checkPayment(
  paymentPayload: unknown,
  requirements: unknown,
  options: { acceptMandate: AcceptMandate; expectedResource?: string; acceptLegacyV1?: boolean },
): PaymentDecision;
/** The request URL from an @x402/core hook context. Throws ReceiptError without an HTTP request. */
export function requestUrl(context: HookContext): string;
/** Throws TypeError without `acceptMandate` or without `expectedResource`. */
export function requireMoltrustVerdict(options: {
  acceptMandate: AcceptMandate;
  /** Required. See ExpectedResource. */
  expectedResource: ExpectedResource;
  onDecision?: (decision: PaymentDecision) => void;
  acceptLegacyV1?: boolean;
}): (context: HookContext) => Promise<HookResult>;
export function decodePaymentHeader(value: string): Record<string, unknown>;
export function encodePaymentHeader(payload: unknown): string;
export function buildReceipt(
  mandate: Record<string, unknown>,
  paymentPayload: unknown,
  checkResponse: unknown,
  options?: { ancestors?: Record<string, unknown>[] },
): MoltrustReceipt;
export function buildX402Headers(
  mandate: Record<string, unknown>,
  paymentPayload: unknown,
  checkResponse: unknown,
  options?: { ancestors?: Record<string, unknown>[] },
): { 'PAYMENT-SIGNATURE': string };
