"""scripts/check_identifier_canonical.py: the repo passes, a new identifier key
or validator with more than one spelling does not (ops KLASSEN-SWEEP-1219, K5)."""
import os
import subprocess
import sys
import textwrap

import yaml

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import check_identifier_canonical as c  # noqa: E402


def _schema(sql, path="migrations/2099-01-01_new.sql"):
    s = c.Schema()
    s.add_file(path, textwrap.dedent(sql))
    return s


def _keys_without_rule(sql, registry=None, root=ROOT):
    """Findings of the schema rule for one SQL text and an optional registry."""
    s = _schema(sql)
    registered, reg_findings = c.check_registry(root, registry or {}, s)
    out = list(reg_findings)
    for table, col, where, kind in s.keys:
        if not c.is_identifier_column(col) or not s.text_typed(table, col):
            continue
        if (table, col) in s.checks or (table, col) in s.lower_unique or (table, col) in registered:
            continue
        out.append(f"{table}.{col}")
    return out


def _py(src, path="app/new_route.py"):
    return c.check_python_source(path, textwrap.dedent(src))


# ------------------------------------------------------------------ the repo

def test_the_repo_passes():
    assert c.check_tree(ROOT) == []


def test_the_script_exits_zero_on_the_repo():
    r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "check_identifier_canonical.py")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.strip().splitlines()[-1] == "0"


def test_the_deposit_fix_is_the_first_registered_example():
    with open(os.path.join(ROOT, c.REGISTRY), encoding="utf-8") as fh:
        reg = yaml.safe_load(fh)
    first = reg["columns"][0]
    assert first["columns"] == ["usdc_deposits.tx_hash"]
    assert {"file": "app/usdc.py", "function": "canonical_tx_hash"} in first["canonical"]["canonicalisers"]
    # And the schema carries the CHECK of 19.12.2026 on its own.
    assert ("usdc_deposits", "tx_hash") in c.read_schema(ROOT).checks


def test_the_pending_items_are_the_only_ones():
    with open(os.path.join(ROOT, c.REGISTRY), encoding="utf-8") as fh:
        reg = yaml.safe_load(fh)
    pending = sorted(col for e in reg["columns"] if "pending" in e for col in e["columns"])
    assert pending == [
        "did_bridges.external_did",
        "leak_canary_holds.counterparty_did",
        "leak_canary_holds.issuer_did",
        "payment_events.tx_hash",
    ]


def test_the_listed_python_exceptions_are_the_only_ones():
    assert {p for p, _ in c.EXCEPTIONS} == {"app/usage.py"}


# ------------------------------------------------------------- schema rule

def test_a_unique_hash_without_a_rule_is_found():
    assert _keys_without_rule("""
        CREATE TABLE IF NOT EXISTS t (
            id BIGSERIAL PRIMARY KEY,
            tx_hash TEXT UNIQUE NOT NULL
        );
    """) == ["t.tx_hash"]


def test_a_composite_key_and_an_alter_table_key_are_found():
    found = _keys_without_rule("""
        CREATE TABLE t (
            day date NOT NULL,
            operator_did text NOT NULL,
            UNIQUE (day, operator_did)
        );
        CREATE TABLE u (wallet varchar(42) NOT NULL);
        DO $$ BEGIN
          EXECUTE 'ALTER TABLE ONLY public.u
          ADD CONSTRAINT u_pkey PRIMARY KEY (wallet)';
        END $$;
    """)
    assert sorted(found) == ["t.operator_did", "u.wallet"]


def test_a_plain_unique_index_is_found():
    assert _keys_without_rule("""
        CREATE TABLE t (nonce text);
        CREATE UNIQUE INDEX IF NOT EXISTS t_nonce ON public.t USING btree (nonce);
    """) == ["t.nonce"]


def test_a_check_that_admits_upper_case_does_not_count():
    assert _keys_without_rule("""
        CREATE TABLE t (
            tx_hash text UNIQUE CHECK (tx_hash ~ '^0x[0-9a-fA-F]{64}$')
        );
    """) == ["t.tx_hash"]


def test_a_negated_match_in_a_select_is_no_check():
    """The deposit migration also says `tx_hash !~ ...` in its guard query."""
    assert _keys_without_rule("""
        CREATE TABLE t (tx_hash text UNIQUE);
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM t WHERE tx_hash !~ '^0x[0-9a-f]{64}$') THEN
            RAISE EXCEPTION 'x';
          END IF;
        END $$;
    """) == ["t.tx_hash"]


def test_a_commented_out_check_does_not_count():
    assert _keys_without_rule("""
        CREATE TABLE t (tx_hash text UNIQUE);
        -- ALTER TABLE t ADD CONSTRAINT t_canon CHECK (tx_hash ~ '^0x[0-9a-f]{64}$');
    """) == ["t.tx_hash"]


def test_compliant_forms_pass():
    assert _keys_without_rule("""
        CREATE TABLE a (vc_hash char(64) NOT NULL UNIQUE CHECK (vc_hash ~ '^[0-9a-f]{64}$'));
        CREATE TABLE b (tx_hash text);
        CREATE UNIQUE INDEX IF NOT EXISTS b_tx ON b (lower(tx_hash)) WHERE tx_hash IS NOT NULL;
        CREATE TABLE c (tx_hash TEXT UNIQUE NOT NULL);
        DO $$ BEGIN
          ALTER TABLE c ADD CONSTRAINT c_canon CHECK (tx_hash ~ '^0x[0-9a-f]{64}$');
        END $$;
        CREATE TABLE d (nonce_hash bytea PRIMARY KEY);
        CREATE TABLE e (id uuid PRIMARY KEY, proof_value text UNIQUE);
    """) == []


def test_a_registry_entry_makes_a_key_compliant_and_is_verified():
    sql = "CREATE TABLE usdc_deposits (tx_hash TEXT UNIQUE NOT NULL);"
    good = {"columns": [{
        "columns": ["usdc_deposits.tx_hash"], "reason": "r",
        "canonical": {"canonicalisers": [{"file": "app/usdc.py", "function": "canonical_tx_hash"}],
                      "writers": ["app/usdc.py"]}}]}
    assert _keys_without_rule(sql, good) == []

    missing_fn = {"columns": [{
        "columns": ["usdc_deposits.tx_hash"], "reason": "r",
        "canonical": {"canonicalisers": [{"file": "app/usdc.py", "function": "no_such_function"}],
                      "writers": ["app/usdc.py"]}}]}
    found = _keys_without_rule(sql, missing_fn)
    assert len(found) == 1 and "no_such_function" in found[0], found

    no_reason = {"columns": [{
        "columns": ["usdc_deposits.tx_hash"], "reason": "",
        "canonical": {"canonicalisers": [{"file": "app/usdc.py", "function": "canonical_tx_hash"}],
                      "writers": ["app/usdc.py"]}}]}
    found = _keys_without_rule(sql, no_reason)
    assert any("reason" in f for f in found) and "usdc_deposits.tx_hash" in found, found


def test_a_writer_that_names_no_table_is_found():
    sql = "CREATE TABLE usdc_deposits (tx_hash TEXT UNIQUE NOT NULL);"
    reg = {"columns": [{
        "columns": ["usdc_deposits.tx_hash"], "reason": "r",
        "canonical": {"canonicalisers": [{"file": "app/usdc.py", "function": "canonical_tx_hash"}],
                      "writers": ["app/did_patterns.py"]}}]}
    found = _keys_without_rule(sql, reg)
    assert len(found) == 1 and "app/did_patterns.py" in found[0], found


def test_outside_is_refused_when_this_repo_writes_the_table():
    sql = "CREATE TABLE usdc_deposits (tx_hash TEXT UNIQUE NOT NULL);"
    reg = {"columns": [{"columns": ["usdc_deposits.tx_hash"], "reason": "r",
                        "outside": {"repo": "moltguard", "file": "src/x.ts"}}]}
    found = _keys_without_rule(sql, reg)
    assert len(found) == 1 and "app/usdc.py" in found[0], found


def test_pending_needs_the_neutral_wording():
    sql = "CREATE TABLE t (tx_hash TEXT UNIQUE);"
    reg = {"columns": [{"columns": ["t.tx_hash"], "reason": "r", "pending": "later"}]}
    found = _keys_without_rule(sql, reg)
    assert len(found) == 1 and "pending must read" in found[0], found
    reg["columns"][0]["pending"] = c.PENDING_REASON
    assert _keys_without_rule(sql, reg) == []


def test_column_names_are_matched_by_token_not_substring():
    assert c.is_identifier_column("external_did")
    assert c.is_identifier_column("tx_hash")
    assert c.is_identifier_column("wallet")
    assert not c.is_identifier_column("candidate")
    assert not c.is_identifier_column("spiffe_uri")
    assert not c.is_identifier_column("paid_at")


# ------------------------------------------------------------- Python rule

def test_re_match_with_a_did_pattern_ending_in_dollar_is_found():
    found = _py("""
        import re
        def ok(v):
            return re.match(r"^did:moltrust:[a-f0-9]{16}$", v)
    """)
    assert len(found) == 1 and "re.match" in found[0], found


def test_compiled_address_and_spiffe_patterns_ending_in_dollar_are_found():
    found = _py("""
        import re
        ADDR = re.compile(r"^0x[0-9a-fA-F]{40}$")
        SPIFFE = re.compile(r"^spiffe://[a-z0-9.-]+$")
        REG = re.compile(rf"^eip155:{1}:(0x[0-9a-fA-F]{{40}})$")
    """)
    assert len(found) == 3, found


def test_fullmatch_backslash_z_and_other_patterns_pass():
    assert _py(r'''
        import re
        # re.match(r"^did:moltrust:[a-f0-9]{16}$", v) in a comment is no call
        NOTE = 're.match(r"^did:moltrust:[a-f0-9]{16}$", v)'
        A = re.compile(r"^did:moltrust:[a-f0-9]{16}\Z")
        B = re.compile(r"0x[0-9a-fA-F]{40}")
        C = re.compile(r"^[a-z0-9]{1,32}$")
        D = re.compile(r"^0x[0-9a-f]{40}\$")
        def f(v):
            return re.fullmatch(r"^did:moltrust:[a-f0-9]{16}$", v)
    ''') == []


def test_the_usage_templates_are_the_listed_exception():
    src = 'import re\nP = re.compile(r"^0x[0-9a-f]{40}$", re.I)\n'
    assert c.check_python_source("app/usage.py", src) == []
    assert len(c.check_python_source("app/other.py", src)) == 1
