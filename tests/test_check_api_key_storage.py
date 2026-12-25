"""Both probes for scripts/check_api_key_storage.py (invariant c-api-key-storage-one-path)."""
import pytest

from scripts.check_api_key_storage import REPO, findings, main, scan


def _found(source: str) -> list[str]:
    return findings(source, "app/x.py")


def test_silent_on_the_repo():
    found, seen = scan(REPO)
    assert found == [] and seen > 20


@pytest.mark.parametrize("source", [
    'conn.fetchval("SELECT owner_did FROM api_keys WHERE key = ANY($1::text[])", lookup_forms(k))',
    'conn.fetchval("SELECT owner_did FROM api_keys k " "WHERE k.key = ANY($1::text[]) AND active", s.lookup_forms(k))',
    'conn.execute("UPDATE api_keys SET payer_ref = $1 WHERE key = ANY($2::text[])", ref, lookup_forms(k))',
    'conn.execute("INSERT INTO api_keys (key, owner_did) VALUES ($1, $2)", stored_form(k), did)',
    'conn.execute("INSERT INTO api_keys (owner_did, key) VALUES ($1, $2)", did, s.stored_form(k))',
    # No key involved: other columns, and other columns with "key" in their name.
    'conn.fetchval("SELECT 1 FROM api_keys WHERE owner_did = $1 AND signup_method = $2", did, m)',
    'conn.fetchval("SELECT 1 FROM api_keys k JOIN agents a ON a.did = k.owner_did WHERE a.public_key = $1", p)',
    'conn.fetchval("SELECT v FROM settings WHERE key = $1", name)',
])
def test_silent_on_the_right_form(source):
    assert _found(source) == []


@pytest.mark.parametrize("source, says", [
    ('conn.fetchval("SELECT owner_did FROM api_keys WHERE key = $1", k)', "directly"),
    ('conn.fetchval("SELECT 1 FROM api_keys k WHERE k.key = $1", lookup_forms(k))', "directly"),
    ('cur.execute("SELECT 1 FROM api_keys WHERE key = %s", (k,))', "directly"),
    ('conn.fetchval(f"SELECT 1 FROM api_keys WHERE key = {k}")', "directly"),
    ('conn.fetchval("SELECT 1 FROM api_keys WHERE key IN ($1, $2)", a, b)', "directly"),
    ('conn.fetchval("SELECT 1 FROM api_keys WHERE key = ANY($1::text[])", [k])', "not lookup_forms"),
    ('conn.execute("UPDATE api_keys SET payer_ref = $1 WHERE key = ANY($2::text[])", lookup_forms(k), k)',
     "$2 is compared"),
    ('conn.execute("INSERT INTO api_keys (key, email) VALUES ($1, $2)", k, mail)', "INSERT"),
    ('conn.execute("INSERT INTO api_keys (email, key) VALUES ($1, $2)", stored_form(mail), k)', "INSERT"),
    ('conn.execute("INSERT INTO api_keys (key) VALUES (gen_random_uuid())")', "INSERT"),
    ('conn.execute("UPDATE api_keys SET active = true, key = $1 WHERE owner_did = $2", stored_form(k), d)', "SET key"),
    ('conn.fetch("SELECT key FROM api_keys")', "reads key back"),
    ('conn.fetch("SELECT owner_did, k.key FROM api_keys k")', "reads key back"),
    # The statement is a name in the call, so its parameters are not readable.
    ('Q = "SELECT 1 FROM api_keys WHERE key = ANY($1::text[])"\nconn.fetchval(Q, k)', "not lookup_forms"),
])
def test_fires_on_the_old_form(source, says):
    out = _found(source)
    assert out and any(says in line for line in out), out


def test_the_startup_read_is_allowed_in_one_place_only():
    source = 'conn.fetch("SELECT key FROM api_keys WHERE active = TRUE")'
    assert findings(source, "app/main.py") == []
    assert findings(source, "app/other.py") != []


def test_count_is_the_last_line_and_an_empty_directory_is_a_finding(tmp_path, capsys):
    assert main(["x", str(tmp_path)]) == 1
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "x.py").write_text('c.fetchval("SELECT 1 FROM api_keys WHERE key = $1", k)\n')
    capsys.readouterr()
    assert main(["x", str(tmp_path)]) == 1
    out = capsys.readouterr().out.strip().splitlines()
    assert out[-1] == "1" and "app/x.py:1" in out[0]
