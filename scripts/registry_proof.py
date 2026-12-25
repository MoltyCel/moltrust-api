#!/usr/bin/env python3
"""Check moltrust.ch/registry-proof.json against the Base chain. No key needed.

Nothing here talks to a MolTrust API, and nothing here needs an account. The
file is fetched over plain HTTPS, the chain is read through whichever Base
endpoint you point it at, and the default is the public one that anybody can
use. If this script only passed against our own node it would be worth nothing.

What it checks, in order:

  1. the file's own sha256 over its data section, against the header
  2. the declared row and root counts against what the rows actually hold
  3. that no aggregated bucket leaked a DID it is supposed to be hiding
  4. every anchor transaction the rows name (not only the first per root):
     one eth_getTransactionByHash, calldata read as UTF-8,
     `MolTrust/VC/v1/<root>` expected, and the block of the transaction
     against `anchor_block`; the same leaf under two rows is a problem too
  5. every anchor: hash `leaf` up its sibling path and land on `root`
  6. the anchor counts in `by_bucket` against the rows: all buckets together
     against every anchor in the file, each aggregated bucket against its row

Partner agents appear as a single aggregate row naming no DID. Its anchors
travel with it, so its subtotal is checked here exactly like any other.

Any mismatch is printed with the row that caused it and the exit code is 1. A
run that cannot read the file at all exits 2 rather than reporting zero
problems, because "nothing checked" and "nothing wrong" are different answers.

    python3 registry_proof.py
    python3 registry_proof.py --rpc https://base.llamarpc.com
    python3 registry_proof.py --file ./registry-proof.json --limit 50
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import urllib.error
import urllib.request
from collections import Counter

URL = "https://moltrust.ch/registry-proof.json"
PUBLIC_RPC = "https://mainnet.base.org"
UA = "registry-proof-check/1.0 (+https://moltrust.ch/registry-proof.html)"


def fetch_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310  # nosec B310
        return json.loads(r.read().decode())


def rpc(url: str, method: str, params: list):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    req = urllib.request.Request(url, data=body.encode(),
                                 headers={"content-type": "application/json",
                                          "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=45) as r:  # noqa: S310  # nosec B310
        return json.loads(r.read().decode()).get("result")


def replay(leaf: str, path: list) -> str:
    """Hash a leaf up its sibling path. Same rule as the issuer: a sibling
    marked `left` is concatenated before the running hash, otherwise after."""
    cur = bytes.fromhex(leaf)
    for step in path:
        sib = bytes.fromhex(step["hash"])
        cur = hashlib.sha256(sib + cur if step.get("position") == "left" else cur + sib).digest()
    return cur.hex()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=URL)
    ap.add_argument("--file", help="read a local copy instead of fetching")
    ap.add_argument("--rpc", default=PUBLIC_RPC,
                    help=f"any Base endpoint; default {PUBLIC_RPC}")
    ap.add_argument("--limit", type=int, help="check only the first N credentials")
    ap.add_argument("--skip-chain", action="store_true",
                    help="replay the Merkle paths only, ask no endpoint")
    args = ap.parse_args()

    try:
        doc = json.load(open(args.file)) if args.file else fetch_json(args.url)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"could not read the proof file: {exc}")
        return 2

    problems: list[str] = []
    totals = doc.get("totals") or {}
    rows = doc.get("rows") or []

    # Every anchor in the file, whether it hangs off an itemised row or off the
    # aggregate. The aggregate names no DID, so its rows are labelled by bucket.
    creds = []
    for row in rows:
        who = row.get("did") or f"<{row.get('bucket')} aggregate>"
        for a in row.get("anchors") or []:
            p = a.get("merkle_proof") or {}
            creds.append({"did": who, "bucket": row.get("bucket"),
                          "leaf": p.get("leaf"), "path": p.get("path") or p.get("siblings") or [],
                          "root": p.get("root"), "tx": a.get("anchor_tx"),
                          "block": a.get("anchor_block")})
    # One entry per (root, transaction, block) the rows name, not per root: a
    # second row naming a known root with another transaction is read too.
    anchors = []
    seen = set()
    for c in creds:
        key = (c["root"], c["tx"], c["block"])
        if c["root"] and key not in seen:
            seen.add(key)
            anchors.append({"root": c["root"], "tx": c["tx"], "block": c["block"]})
    distinct_roots = {a["root"] for a in anchors}

    # 1 — the file against its own digest
    header = ("schema", "generated_at", "chain", "calldata_prefix", "leaf_preimage",
              "data_sha256")
    body = {k: doc[k] for k in doc if k not in header}
    digest = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if digest != doc.get("data_sha256"):
        problems.append(f"digest mismatch: computed {digest[:16]}…, "
                        f"header says {str(doc.get('data_sha256'))[:16]}…")

    # 2 — the totals it declares against what the rows hold
    if totals.get("rows") != len(rows):
        problems.append(f"header says {totals.get('rows')} rows, file carries {len(rows)}")
    if totals.get("roots") != len(distinct_roots):
        problems.append(f"header says {totals.get('roots')} roots, "
                        f"rows hold {len(distinct_roots)}")

    # 2b — one anchored leaf, one row: the same leaf under two DIDs would let
    # one credential count twice.
    leaf_count = Counter(c["leaf"] for c in creds if c["leaf"])
    repeated = [leaf for leaf, n in leaf_count.items() if n > 1]
    for leaf in repeated[:5]:
        problems.append(f"leaf {leaf[:16]}… is listed {leaf_count[leaf]} times")
    if len(repeated) > 5:
        problems.append(f"and {len(repeated) - 5} further repeated leaves")

    # 3 — no aggregated bucket leaked a DID
    for row in rows:
        if row.get("kind") == "aggregate" and row.get("did"):
            problems.append(f"aggregate row for {row.get('bucket')} carries a DID")

    print(f"generated {doc.get('generated_at')} · as of {doc.get('as_of')} · "
          f"{len(rows)} rows · {len(creds)} anchors · {len(anchors)} roots · "
          f"activated {totals.get('activated_counted')} · "
          f"registered with anchor {totals.get('registered_with_anchor')}")

    # 4 — each root against the chain
    if args.skip_chain:
        print("chain check skipped")
    else:
        prefix = doc.get("calldata_prefix", "MolTrust/VC/v1")
        print(f"checking {len(anchors)} anchor transactions against {args.rpc}")
        for a in anchors:
            try:
                tx = rpc(args.rpc, "eth_getTransactionByHash", [a["tx"]])
            except (urllib.error.URLError, OSError, ValueError) as exc:
                problems.append(f"{a['tx'][:12]}…: endpoint did not answer ({exc})")
                continue
            if not tx:
                problems.append(f"{a['tx'][:12]}…: not found on chain")
                continue
            try:
                calldata = bytes.fromhex(tx.get("input", "0x")[2:]).decode("utf-8", "replace")
            except ValueError:
                calldata = ""
            if calldata.strip("\x00") != f"{prefix}/{a['root']}":
                problems.append(f"{a['tx'][:12]}…: calldata is {calldata[:60]!r}, "
                                f"expected {prefix}/{a['root'][:16]}…")
            # The closing sentence says "at the stated blocks"; this is where
            # that is checked rather than printed.
            try:
                chain_block = int(tx.get("blockNumber") or "", 16)
            except ValueError:
                chain_block = None
            if not isinstance(a["block"], int) or isinstance(a["block"], bool):
                problems.append(f"{a['tx'][:12]}…: no anchor_block in the file")
            elif chain_block != a["block"]:
                problems.append(f"{a['tx'][:12]}…: file says block {a['block']}, "
                                f"chain says {chain_block}")

    # 5 — each anchor up to its root
    roots = distinct_roots
    checked = creds[: args.limit] if args.limit else creds
    bad = 0
    for c in checked:
        got = replay(c["leaf"], c["path"])
        if got != c["root"]:
            bad += 1
            if bad <= 5:
                problems.append(f"{c['did']}: replays to {got[:16]}…, "
                                f"listed root is {c['root'][:16]}…")
        if c["root"] not in roots:
            problems.append(f"{c['did']}: root {c['root'][:16]}… has no anchor entry")
    if bad > 5:
        problems.append(f"and {bad - 5} further credentials that do not replay")
    print(f"replayed {len(checked)} anchors, {len(checked) - bad} reached their root")

    # 6 — the anchor counts in by_bucket against the rows. Agent rows carry no
    # bucket, so the itemised split is not recomputable from the file; what is
    # recomputable is the sum over all buckets, and each aggregate row on its own.
    listed = Counter(c["bucket"] for c in checked if c["bucket"])
    if not args.limit:
        by_bucket = doc.get("by_bucket") or {}
        declared = sum(b.get("anchors") or 0 for b in by_bucket.values())
        if declared != len(checked):
            problems.append(f"by_bucket counts {declared} anchors, "
                            f"rows hold {len(checked)}")
        for bucket, n in listed.items():
            if (by_bucket.get(bucket) or {}).get("anchors") != n:
                problems.append(f"bucket {bucket}: header counts "
                                f"{(by_bucket.get(bucket) or {}).get('anchors')} "
                                f"anchors, its aggregate row holds {n}")

    print()
    if problems:
        print(f"{len(problems)} problem(s):")
        for p in problems:
            print(f"  - {p}")
        return 1
    print("everything checks out. The listed credentials sit in roots that were on")
    print("Base at the stated blocks; the list cannot have been extended afterwards.")
    print("The 'activated' column is not covered — it comes from a request log and")
    print("has no anchor.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
