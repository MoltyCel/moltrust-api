#!/usr/bin/env python3
"""Recompute every anchored batch against the root in its own transaction.

Two things can go wrong after an anchor, and they look different:

  - a record's fields change, so its leaf no longer follows from it. The proof
    still replays, because the proof is about the leaf it was issued for. Only
    the link breaks. This is what happened on 2026-04-20.
  - a proof is wrong, so it does not walk back to the root at all. That was the
    padding bug in merkle_proof.

Neither shows up in anchor_status, which is why this runs weekly and reports to
Telegram rather than waiting to be asked.

What a batch has to satisfy since K6-18 (ops KLASSEN-SWEEP-1219, 19.12.2026):
the transaction is a self-send from the signer of its namespace, every leaf
follows from the row as it is now (credentials: the five columns of
compute_credential_leaf), and the root of all leaves is the root on chain.
Until then the VC audit replayed the stored leaf, which stays valid when the
row under it changes, and neither audit looked at the sender.

    python3 scripts/anchor_audit.py            # report
    python3 scripts/anchor_audit.py --quiet    # only speak up on drift
"""
import argparse, hashlib, json, os, sys
import asyncio
import pathlib
import asyncpg
from web3 import Web3

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.provenance.anchor import compute_leaf, merkle_root, merkle_proof, _credential_leaves  # noqa: E402
from app.provenance.reconcile import IPR_ANCHOR_SENDERS  # noqa: E402
from app.base_rpc import BaseRpcNotConfigured, base_rpc_url  # noqa: E402

from app import notify

notify.silence_http_request_logs()

IPR_PREFIX = "MolTrust/IPR/v1/"
VC_PREFIX = "MolTrust/VC/v1/"
KEY_PURPOSES = pathlib.Path(__file__).resolve().parents[1] / "config" / "key_purposes.json"


def vc_anchor_senders() -> set[str]:
    """The VC anchor signer, from the one place that names it."""
    cfg = json.loads(KEY_PURPOSES.read_text())
    return {cfg["zwecke"]["vc-anker"]["adresse"].lower()}


def chain_client():
    """Our node or nothing: the public one would hide that ours is missing."""
    return Web3(Web3.HTTPProvider(base_rpc_url()))


def _as_dict(v):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except Exception:
            return None
    return v if isinstance(v, dict) else None


def _replay(leaf_hex, siblings):
    cur = bytes.fromhex(leaf_hex)
    for st in siblings:
        sib = bytes.fromhex(st["hash"])
        cur = hashlib.sha256(sib + cur if st.get("position") == "left" else cur + sib).digest()
    return cur.hex()


WRONG_SENDER = object()


def _chain_root(w3, tx, prefix, senders):
    """Root carried by tx, None if unreadable, WRONG_SENDER if not ours."""
    try:
        t = w3.eth.get_transaction(tx)
        data = w3.to_text(t["input"])
    except Exception:
        return None
    sender = str(t.get("from") or "").lower()
    to = str(t.get("to") or "").lower()
    if sender not in senders or to != sender:
        return WRONG_SENDER
    return data[len(prefix):] if data.startswith(prefix) else None


async def audit_iprs(conn, w3):
    # A mismatch that is already marked integrity_mismatch is a recorded fact,
    # not news. Counting it as drift every week is how a weekly alert becomes
    # something people scroll past.
    out = {"kind": "IPR", "batches": 0, "records": 0, "new_root_mismatch": 0,
           "known_mismatch": 0, "leaf_drift": 0, "proof_broken": 0,
           "chain_unreadable": 0, "wrong_sender": 0, "batches_affected": []}
    txs = [r["anchor_tx"] for r in await conn.fetch(
        "SELECT DISTINCT anchor_tx FROM interaction_proof_records "
        "WHERE anchor_status='anchored' AND anchor_tx IS NOT NULL ORDER BY 1")]
    for tx in txs:
        rows = await conn.fetch(
            "SELECT id, agent_did, output_hash, produced_at, confidence, merkle_proof, integrity_status "
            "FROM interaction_proof_records WHERE anchor_tx=$1 ORDER BY created_at ASC", tx)
        recs = [dict(r) for r in rows]
        out["batches"] += 1
        out["records"] += len(recs)
        leaves = [compute_leaf(r["output_hash"], r["agent_did"],
                  r["produced_at"] if isinstance(r["produced_at"], str) else r["produced_at"].isoformat(),
                  r["confidence"]) for r in recs]
        root = merkle_root([bytes.fromhex(h) for h in leaves]).hex()
        chain = _chain_root(w3, tx, IPR_PREFIX, IPR_ANCHOR_SENDERS)
        if chain is WRONG_SENDER:
            out["wrong_sender"] += len(recs)
            out["batches_affected"].append({"tx": tx, "records": len(recs), "reason": "sender"})
            continue
        if chain is None:
            out["chain_unreadable"] += len(recs)
            continue
        # A batch already known to be broken is counted, not re-reported.
        known = sum(1 for r in recs if r["integrity_status"])
        if chain != root:
            unmarked = len(recs) - known
            out["known_mismatch"] += known
            out["new_root_mismatch"] += unmarked
            if unmarked:
                out["batches_affected"].append({"tx": tx, "records": len(recs), "unmarked": unmarked})
            continue
        for i, r in enumerate(recs):
            d = _as_dict(r["merkle_proof"]) or {}
            if d.get("leaf") and d["leaf"] != leaves[i]:
                out["leaf_drift"] += 1
            sib = d.get("siblings") or d.get("path")
            if not isinstance(sib, list) or _replay(leaves[i], sib) != root:
                out["proof_broken"] += 1
    return out


async def audit_credentials(conn, w3):
    out = {"kind": "VC", "batches": 0, "records": 0, "new_root_mismatch": 0,
           "known_mismatch": 0, "leaf_drift": 0, "proof_broken": 0, "chain_unreadable": 0,
           "wrong_sender": 0, "batches_affected": []}
    senders = vc_anchor_senders()
    txs = [r["tx_hash"] for r in await conn.fetch(
        "SELECT DISTINCT tx_hash FROM credential_anchors ORDER BY 1")]
    for tx in txs:
        rows = await conn.fetch(
            """SELECT c.id, c.subject_did, c.credential_type, c.issued_at, c.proof_value,
                      a.merkle_proof, a.merkle_root
                 FROM credential_anchors a JOIN credentials c ON c.id = a.credential_id
                WHERE a.tx_hash = $1 ORDER BY c.issued_at ASC""", tx)
        recs = [dict(r) for r in rows]
        out["batches"] += 1
        out["records"] += len(recs)
        chain = _chain_root(w3, tx, VC_PREFIX, senders)
        if chain is WRONG_SENDER:
            out["wrong_sender"] += len(recs)
            out["batches_affected"].append({"tx": tx, "records": len(recs), "reason": "sender"})
            continue
        if chain is None:
            out["chain_unreadable"] += len(recs)
            continue
        # The leaves as the rows stand now, in the order the batch was built
        # (anchor_credentials_batch: issued_at ASC). The stored leaf says what
        # the row was; only the recomputed one says whether it still is.
        leaves = _credential_leaves(recs)
        root = merkle_root([bytes.fromhex(h) for h in leaves]).hex()
        stored_root = recs[0]["merkle_root"] if recs else None
        if stored_root != chain or root != chain:
            # A changed row, a missing row or an extra row: the stored proofs
            # may all still replay, the batch no longer adds up to its root.
            drifted = sum(1 for i, r in enumerate(recs)
                          if (_as_dict(r["merkle_proof"]) or {}).get("leaf") != leaves[i])
            out["leaf_drift"] += drifted
            out["new_root_mismatch"] += len(recs) - drifted
            out["batches_affected"].append({"tx": tx, "records": len(recs)})
            continue
        for i, r in enumerate(recs):
            d = _as_dict(r["merkle_proof"]) or {}
            sib = d.get("path") or d.get("siblings")
            if d.get("leaf") != leaves[i]:
                out["leaf_drift"] += 1
            if not isinstance(sib, list) or _replay(leaves[i], sib) != chain:
                out["proof_broken"] += 1
    return out


def has_drift(r: dict) -> bool:
    return bool(r["new_root_mismatch"] or r["proof_broken"] or r.get("leaf_drift")
                or r["chain_unreadable"] or r.get("wrong_sender"))


def telegram(text, *, art: str):
    # Through app/notify.py since ops NOTIFY-2 (27.10.2026): gate, throttle and
    # the send log apply here too. Until then this posted to Telegram itself.
    if not notify.send_telegram(text, channel=notify.ALERTS, art=art):
        print(f"telegram: not sent ({notify.letzter_grund() or 'failed'})")


async def main(quiet):
    try:
        w3 = chain_client()
    except BaseRpcNotConfigured as exc:
        telegram(f"MolTrust — Anchor-Audit nicht gelaufen: {exc}", art="integritaet-abweichung")
        return 2
    conn = await asyncpg.connect(host="localhost", user="moltstack", database="moltstack")
    reports = [await audit_iprs(conn, w3), await audit_credentials(conn, w3)]
    await conn.close()

    drift = [r for r in reports if has_drift(r)]
    print(json.dumps(reports, indent=1))

    if drift:
        lines = ["MolTrust — Anchor-Audit: Abweichung", ""]
        for r in drift:
            lines.append(f"{r['kind']}: {r['records']} Datensaetze in {r['batches']} Batches")
            if r["new_root_mismatch"]:
                lines.append(f"  Wurzel != Kette : {r['new_root_mismatch']} (neu)")
            if r.get("leaf_drift"):
                lines.append(f"  Blatt gedriftet : {r['leaf_drift']}")
            if r["proof_broken"]:
                lines.append(f"  Proof kaputt    : {r['proof_broken']}")
            if r["chain_unreadable"]:
                lines.append(f"  Kette unlesbar  : {r['chain_unreadable']}")
            if r.get("wrong_sender"):
                lines.append(f"  fremder Absender: {r['wrong_sender']}")
            for b in r["batches_affected"][:5]:
                lines.append(f"  {b['tx'][:20]}… {b.get('unmarked', b['records'])} unmarkiert")
        lines.append("")
        lines.append("Ein gedriftetes Blatt heisst: ein Datensatz wurde nach seiner")
        lines.append("Verankerung geaendert. Der Proof kann dabei intakt bleiben.")
        telegram("\n".join(lines), art="integritaet-abweichung")
        return 1

    if not quiet:
        tot = sum(r["records"] for r in reports)
        known = sum(r["known_mismatch"] for r in reports)
        note = f", {known} bekannte Abweichungen unveraendert" if known else ""
        telegram(f"MolTrust — Anchor-Audit: {tot} Datensaetze gegen die Kette geprueft, "
                 f"keine neue Abweichung{note}.", art="pipeline-bericht")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--quiet", action="store_true", help="only report on drift")
    raise SystemExit(asyncio.run(main(ap.parse_args().quiet)))
