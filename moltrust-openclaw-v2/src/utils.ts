/**
 * What the gates treat as a DID (ops DEFEKT-OPENCLAW-DID-1230).
 *
 * An identifier that starts with `did:` is either a complete DID, which is
 * looked up as it stands, or it is refused. It is never shortened to a DID that
 * happens to be inside it, and never treated as an identity without a DID.
 */

/**
 * W3C DID Core 3.1: method name, then parts separated by colons, the last one
 * not empty. A DID URL (path, query, fragment) is not a DID.
 */
const COMPLETE_DID = /^did:[a-z0-9]+:[A-Za-z0-9._%:-]*[A-Za-z0-9._%-]$/;

/** The score API rejects a longer one. */
const MAX_DID_LENGTH = 256;

/** Any case, and behind white space or invisible characters. */
const CLAIMS_DID = /^[\s\p{Cf}]*did:/iu;

/**
 * A `did:` inside a text, up to a character that no URI may contain or to the
 * next DID of a list.
 */
const DID_IN_TEXT = /(?<![a-z0-9])did:(?:(?![,;]did:)[^\s"<>\\^`{|}])*/gi;

/** Punctuation that can follow a DID in a text and cannot belong to one. */
const TRAILING = ",;)]'!";

export function isCompleteDid(value: string): boolean {
  return value.length <= MAX_DID_LENGTH && COMPLETE_DID.test(value);
}

/** Whether a sender id presents itself as a DID, well-formed or not. */
export function claimsDid(value: string): boolean {
  return CLAIMS_DID.test(value);
}

function didsInText(text: string): string[] {
  const dids: string[] = [];
  for (const [match] of text.matchAll(DID_IN_TEXT)) {
    let end = match.length;
    while (TRAILING.includes(match[end - 1])) end--;
    const did = match.slice(0, end);
    // "DID: did:web:..." names the word, not an identifier.
    if (did.length > "did:".length || text.trim() === did) dids.push(did);
  }
  return dids;
}

/**
 * Every identifier in the parameters of a tool call that starts with `did:`,
 * in keys and values. The caller checks each with isCompleteDid().
 *
 * Walks the values itself: JSON.stringify throws on a BigInt or a cycle.
 */
export function extractDids(input: unknown): string[] {
  const found = new Set<string>();
  const seen = new Set<object>();
  const queue: unknown[] = [input];
  for (const value of queue) {
    if (typeof value === "string") {
      for (const did of didsInText(value)) found.add(did);
    } else if (value && typeof value === "object" && !seen.has(value)) {
      seen.add(value);
      for (const [key, inner] of Object.entries(value)) queue.push(key, inner);
    }
  }
  return Array.from(found);
}

/** An identifier for a log line or a reply: one line, bounded length. */
export function shown(identifier: string): string {
  return JSON.stringify(identifier.slice(0, 200));
}
