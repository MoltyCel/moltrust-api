"""Je Zweck ein Schlüssel: die Liste stimmt, und die Ableitung ist weg.

Ops-Job S5. Zwei Dinge werden geprüft, und jedes mit beiden Proben — der
Befund löst aus, der Normalbetrieb schweigt.

1. `scripts/key_purposes_check.py` gegen diesen Baum: still, solange die
   Lesestellen die aus `config/key_purposes.json` sind, und laut bei einem
   neuen Leser, einem toten Eintrag und einem umbenannten Zugang.
2. Die beiden Challenge-HMACs hängen nicht mehr am Agent-Card-Schlüssel.
   Gegen `main` ist dieser Teil rot: dort ändert ein Tausch von
   MOLTRUST_REGISTRY_PRIVATE_KEY jede ausstehende Challenge mit.
"""

from __future__ import annotations

import datetime
import importlib.util
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

# Öffentlich bekannter Wegwerf-Schlüssel (Hardhat-Konto 0). Steht hier, damit
# der Test eine Adresse gegen eine Ableitung halten kann, ohne einen echten
# Schlüssel zu brauchen.
TEST_KEY = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"
TEST_ADDR = "0xf39Fd6e51aad88F6F4ce6aB8827279cffFb92266"


def _load_checker():
    path = os.path.join(ROOT, "scripts", "key_purposes_check.py")
    spec = importlib.util.spec_from_file_location("key_purposes_check", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["key_purposes_check"] = mod
    spec.loader.exec_module(mod)
    return mod


checker = _load_checker()


def _config() -> dict:
    with open(os.path.join(ROOT, "config", "key_purposes.json"), encoding="utf-8") as fh:
        return json.load(fh)


# ---------------------------------------------------------------------------
# 1 — die Liste gegen den Baum
# ---------------------------------------------------------------------------
def test_der_baum_haelt_die_liste_ein():
    """Schweigeprobe: der echte Baum erzeugt keinen Befund."""
    assert checker.findings(ROOT, _config()) == []


def test_the_register_names_the_one_moltguard_keeps():
    """MoltGuard's keys are listed in its own repository (ops FIX-ASVS-12)."""
    assert _config()["weitere_register"]["moltguard"].startswith(
        "MoltyCel/moltguard:config/key_purposes.json ")


def _tiny_repo(tmp_path, files: dict[str, str]):
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    return str(tmp_path)


MINI_CONFIG = {
    "zwecke": {
        "ipr-anker": {
            "beschreibung": "x",
            "variablen": ["BASE_WRITE_KEY"],
            "adresse": None,
            "zugang": "app/chain_keys.py:ipr_anchor_signer",
            "rotationsweg": "x",
            "ohne_frist": {"BASE_WRITE_KEY": "fixture"},
        }
    },
    "ausgelaufen": {"BASE_WALLET_KEY": "Zweitname, keine Leser mehr"},
    "leser": {"BASE_WRITE_KEY": {"app/chain_keys.py": "die Lesestelle"}},
}

# Die Proben setzen den Variablennamen erst zur Laufzeit ein. Stünde die
# Leseform hier wörtlich, wäre diese Testdatei selbst ein Leser und müsste in
# die Liste — eine Liste, die ihren eigenen Prüfer enthält, prüft weniger.
LESEND = 'import os\n\n\ndef ipr_anchor_signer():\n    return os.getenv("{var}", "")\n'
ACCESSOR_FILE = LESEND.format(var="BASE_WRITE_KEY")


def test_ein_neuer_leser_faellt_auf(tmp_path):
    root = _tiny_repo(tmp_path, {
        "app/chain_keys.py": ACCESSOR_FILE,
        "app/neu.py": LESEND.format(var="BASE_WRITE_KEY").replace("getenv", "environ.get"),
    })
    out = checker.findings(root, MINI_CONFIG)
    assert any("app/neu.py" in f and "neuer Leser" in f for f in out), out


def test_ein_wiederbelebter_zweitname_faellt_auf(tmp_path):
    """BASE_WALLET_KEY ist ausgelaufen: null Leser ist die Prüfung."""
    root = _tiny_repo(tmp_path, {
        "app/chain_keys.py": ACCESSOR_FILE,
        "scripts/alt.py": LESEND.format(var="BASE_WALLET_KEY"),
    })
    out = checker.findings(root, MINI_CONFIG)
    assert any("BASE_WALLET_KEY" in f and "scripts/alt.py" in f for f in out), out


def test_ein_toter_eintrag_faellt_auf(tmp_path):
    root = _tiny_repo(tmp_path, {
        "app/chain_keys.py": ACCESSOR_FILE,
        "scripts/liest_nicht.py": "# nur Prosa über BASE_WRITE_KEY\n",
    })
    config = json.loads(json.dumps(MINI_CONFIG))
    config["leser"]["BASE_WRITE_KEY"]["scripts/liest_nicht.py"] = "steht hier zu Unrecht"
    out = checker.findings(root, config)
    assert any("liest nicht mehr" in f for f in out), out


def test_ein_umbenannter_zugang_faellt_auf(tmp_path):
    root = _tiny_repo(tmp_path, {"app/chain_keys.py": ACCESSOR_FILE})
    config = json.loads(json.dumps(MINI_CONFIG))
    config["zwecke"]["ipr-anker"]["zugang"] = "app/chain_keys.py:anchor_key"
    out = checker.findings(root, config)
    assert any("keine Funktion anchor_key" in f for f in out), out


def test_eine_zuweisung_ist_kein_leser(tmp_path):
    """`BASE_WRITE_KEY=` in einer Vorlage liest nichts."""
    root = _tiny_repo(tmp_path, {
        "app/chain_keys.py": ACCESSOR_FILE,
        "deploy.sh": "#!/bin/sh\nBASE_WRITE_KEY=\nexport BASE_WRITE_KEY\n",
    })
    out = checker.findings(root, MINI_CONFIG)
    assert out == [], out


# ── rotation dates (ops FIX-ASVS-11) ─────────────────────────────────────────

def _rotating(**fields) -> dict:
    return {"zwecke": {"x": dict(fields)}}


@pytest.mark.parametrize("today,expected", [
    ("2026-12-16", []),                                      # set today
    ("2027-11-15", []),                                      # 31 days left: silent
    ("2027-11-16", ["x: rotation due on 2027-12-16"]),       # 30 days left
    ("2027-12-16", ["x: rotation due on 2027-12-16"]),
    ("2027-12-17", ["x: rotation overdue since 2027-12-16"]),
])
def test_a_rotation_is_reported_from_thirty_days_before(today, expected):
    config = _rotating(gesetzt_am="2026-12-16", rotation_tage=365)
    assert checker.rotation_findings(config, datetime.date.fromisoformat(today)) == expected


def _with_interval(tmp_path, **fields) -> list[str]:
    """What the repo check says about one purpose that has only `fields`."""
    root = _tiny_repo(tmp_path, {"app/chain_keys.py": ACCESSOR_FILE})
    config = json.loads(json.dumps(MINI_CONFIG))
    del config["zwecke"]["ipr-anker"]["ohne_frist"]
    config["zwecke"]["ipr-anker"].update(fields)
    return checker.findings(root, config)


def test_a_purpose_with_neither_date_nor_reason_is_a_finding(tmp_path):
    """Ops API-SCHLUESSELFRIST-1224: nine of ten purposes were silent this way."""
    out = _with_interval(tmp_path)
    assert len(out) == 1 and "ipr-anker: BASE_WRITE_KEY has neither" in out[0], out


@pytest.mark.parametrize("fields", [
    {"gesetzt_am": "2026-12-16"}, {"rotation_tage": 365},
    {"gesetzt_am": "soon", "rotation_tage": 365},
    {"gesetzt_am": "2026-12-16", "rotation_tage": None},
    {"gesetzt_am": "2026-12-16", "rotation_tage": 0},
    {"gesetzt_am": "2062-12-16", "rotation_tage": 365},      # a typo would silence it
    {"ohne_frist": {"BASE_WRITE_KEY": " "}},                 # no reason
    {"ohne_frist": "because"},                               # names no variable
    {"gesetzt_am": "2026-12-16", "rotation_tage": 365, "ohne_frist": {"BASE_WRITE_KEY": ""}},
    {"gesetzt_am": "2026-12-16", "rotation_tage": 365,
     "ohne_frist": {"GONE_KEY": "not a variable of this purpose"}},
])
def test_an_unusable_interval_is_a_finding(tmp_path, fields):
    out = _with_interval(tmp_path, **fields)
    assert len(out) == 1 and out[0].startswith("ipr-anker: "), out


@pytest.mark.parametrize("fields", [
    {"gesetzt_am": "2026-12-16", "rotation_tage": 365},
    {"ohne_frist": {"BASE_WRITE_KEY": "the reason"}},
])
def test_a_date_or_a_reason_is_enough(tmp_path, fields):
    assert _with_interval(tmp_path, **fields) == []


def test_a_reason_for_one_variable_does_not_cover_the_others(tmp_path):
    out = _with_interval(tmp_path, variablen=["BASE_WRITE_KEY", "OTHER_KEY"],
                         ohne_frist={"OTHER_KEY": "an identifier"})
    assert len(out) == 1 and "BASE_WRITE_KEY has neither" in out[0], out


@pytest.mark.parametrize("name", ["agent-card-jws", "vc-anker", "ipr-anker"])
def test_the_key_is_reported_thirty_days_before_its_date(name):
    """The date comes from the register, so this holds after a replacement."""
    config = _config()
    purpose = config["zwecke"][name]
    due = (datetime.date.fromisoformat(purpose["gesetzt_am"])
           + datetime.timedelta(days=purpose["rotation_tage"]))
    line = f"{name}: rotation due on {due}"
    assert line in checker.rotation_findings(config, due - datetime.timedelta(days=30))
    assert line not in checker.rotation_findings(config, due - datetime.timedelta(days=31))


def test_the_internal_quota_token_has_a_reader_and_a_rotation_date():
    purpose = _config()["zwecke"]["internal-quota-token"]
    assert purpose["variablen"] == ["MOLTRUST_INTERNAL_QUOTA_TOKEN"]
    assert purpose["rotation_tage"] <= 365
    datetime.date.fromisoformat(purpose["gesetzt_am"])


# ── MoltGuard's register (ops MG-SCHLUESSELFRIST-1223) ───────────────────────

API_REGISTER = "MoltyCel/moltrust-api:config/key_purposes.json"


def _moltguard(rotation: dict, *variables: str) -> dict:
    return {"purposes": {"x": {"variables": {v: {} for v in variables or ("JWT_SECRET",)},
                               "rotation": rotation}}}


def _moltguard_findings(register: dict, today: str) -> list[str]:
    return checker.moltguard_rotation_findings(
        register, _config(), datetime.date.fromisoformat(today))


@pytest.mark.parametrize("today,expected", [
    ("2026-12-24", []),
    ("2027-02-07", []),                                      # 31 days left: silent
    ("2027-02-08", ["moltguard x: JWT_SECRET: rotation due on 2027-03-10"]),
    ("2027-03-10", ["moltguard x: JWT_SECRET: rotation due on 2027-03-10"]),
    ("2027-03-11", ["moltguard x: JWT_SECRET: rotation overdue since 2027-03-10"]),
])
def test_a_moltguard_rotation_is_reported_from_thirty_days_before(today, expected):
    register = _moltguard({"months": 12, "set_on": {"JWT_SECRET": "2026-03-10"}})
    assert _moltguard_findings(register, today) == expected


def test_each_moltguard_key_has_its_own_date():
    register = _moltguard({"months": 12, "set_on": {"A_KEY": "2026-01-10", "B_KEY": "2026-12-01"}},
                          "A_KEY", "B_KEY")
    assert _moltguard_findings(register, "2026-12-24") == [
        "moltguard x: A_KEY: rotation due on 2027-01-10"]


@pytest.mark.parametrize("set_on,months,due", [
    ("2026-01-31", 1, "2026-02-28"),
    ("2026-11-30", 3, "2027-02-28"),
    ("2028-02-29", 12, "2029-02-28"),
    ("2026-12-16", 12, "2027-12-16"),
])
def test_months_are_calendar_months(set_on, months, due):
    assert checker.add_months(datetime.date.fromisoformat(set_on), months).isoformat() == due


@pytest.mark.parametrize("rotation", [
    {"months": 12},                                                  # no date at all
    {"set_on": {"JWT_SECRET": "2026-03-10"}},                        # no interval
    {"months": 0, "set_on": {"JWT_SECRET": "2026-03-10"}},
    {"months": 12, "set_on": {"JWT_SECRET": "soon"}},
    {"months": 12, "set_on": {"JWT_SECRET": "2062-03-10"}},          # a typo would silence it
    {"months": 12, "set_on": {"OTHER_KEY": "2026-12-01"}},           # date of another key
    {"months": 12, "undated": {"JWT_SECRET": ""}},                   # no reason
    {"register": "MoltyCel/elsewhere:keys.json"},
    {"register": API_REGISTER},                                      # not listed there
])
def test_a_moltguard_key_without_a_usable_date_is_a_finding(rotation):
    assert len(_moltguard_findings(_moltguard(rotation), "2026-12-24")) == 1


@pytest.mark.parametrize("rotation,variable", [
    ({"months": 12, "undated": {"KMS_KEY_ID": "an identifier"}}, "KMS_KEY_ID"),
    ({"register": API_REGISTER}, "MOLTRUST_INTERNAL_QUOTA_TOKEN"),
])
def test_a_moltguard_key_dated_elsewhere_or_with_a_reason_is_silent(rotation, variable):
    assert _moltguard_findings(_moltguard(rotation, variable), "2099-01-01") == []


@pytest.mark.parametrize("content", [None, "{", "[]", "{}", '{"purposes": {}}'])
def test_an_unreadable_moltguard_register_is_a_finding(tmp_path, content):
    path = tmp_path / "key_purposes.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    out = checker.moltguard_register_findings(str(path), _config(), datetime.date(2026, 12, 24))
    assert len(out) == 1 and str(path) in out[0], out


def test_the_command_reports_a_due_moltguard_key(tmp_path):
    """The whole way: file, option, output line, exit code."""
    path = tmp_path / "key_purposes.json"
    path.write_text(json.dumps(_moltguard({"months": 12, "set_on": {"JWT_SECRET": "2020-01-01"}})),
                    encoding="utf-8")
    p = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "key_purposes_check.py"),
                        "--moltguard-register", str(path)], capture_output=True, text=True)
    assert "moltguard x: JWT_SECRET: rotation overdue since 2021-01-01" in p.stdout, p.stdout + p.stderr
    assert p.returncode == 1


def test_the_daily_invariant_reads_the_moltguard_register():
    path = os.path.join(ROOT, "docs", "invariants", "c-schluessel-nach-zweck.yaml")
    text = open(path, encoding="utf-8").read()
    assert "tempo: daily" in text
    assert ("key_purposes_check.py --live "
            "--moltguard-register /home/moltstack/moltguard/config/key_purposes.json") in text


# ---------------------------------------------------------------------------
# 2 — die Challenge-HMACs stehen für sich
# ---------------------------------------------------------------------------
CHALLENGE_MODULES = [
    ("app.keyless_register", "POP_CHALLENGE_SECRET"),
    ("app.enforcement.subject_binding", "AAE_CHALLENGE_SECRET"),
]


@pytest.mark.parametrize("module_name,var", CHALLENGE_MODULES)
def test_der_eigene_wert_wird_benutzt(module_name, var, monkeypatch):
    mod = importlib.import_module(module_name)
    monkeypatch.setenv(var, "s5-eigener-wert")
    eins = mod._secret()
    assert isinstance(eins, bytes) and len(eins) == 32
    assert mod._secret() == eins
    monkeypatch.setenv(var, "s5-anderer-wert")
    assert mod._secret() != eins, "ein Tausch des Werts muss wirken"


@pytest.mark.parametrize("module_name,var", CHALLENGE_MODULES)
def test_in_produktion_ohne_eigenen_wert_bricht_es_ab(module_name, var, monkeypatch):
    """Auslöseprobe. Auf main leitet dieser Fall still vom Kartenschlüssel ab."""
    mod = importlib.import_module(module_name)
    monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("MOLTRUST_ENV", "production")
    monkeypatch.setenv("MOLTRUST_REGISTRY_PRIVATE_KEY", "a" * 64)
    with pytest.raises(RuntimeError, match=var):
        mod._secret()


@pytest.mark.parametrize("module_name,var", CHALLENGE_MODULES)
def test_der_kartenschluessel_bewegt_die_challenge_nicht_mehr(module_name, var, monkeypatch):
    """Der Kern von S5: ein Tausch des Signaturschlüssels lässt sie kalt."""
    mod = importlib.import_module(module_name)
    monkeypatch.setenv(var, "s5-eigener-wert")
    monkeypatch.setenv("MOLTRUST_REGISTRY_PRIVATE_KEY", "a" * 64)
    vorher = mod._secret()
    monkeypatch.setenv("MOLTRUST_REGISTRY_PRIVATE_KEY", "b" * 64)
    assert mod._secret() == vorher


@pytest.mark.parametrize("module_name,var", CHALLENGE_MODULES)
def test_ausserhalb_der_produktion_laeuft_es_ohne_wert(module_name, var, monkeypatch):
    """Schweigeprobe: Tests und ein Dev-Lauf brauchen keinen gesetzten Wert."""
    mod = importlib.import_module(module_name)
    monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv("MOLTRUST_ENV", raising=False)
    eins = mod._secret()
    assert isinstance(eins, bytes) and len(eins) == 32
    assert mod._secret() == eins, "innerhalb eines Prozesses muss er stabil sein"


def test_die_beiden_nonce_raeume_bleiben_getrennt(monkeypatch):
    """Beide Variablen auf denselben Wert, und es bleiben zwei Nonce-Räume."""
    pop = importlib.import_module("app.keyless_register")
    aae = importlib.import_module("app.enforcement.subject_binding")
    monkeypatch.setenv("POP_CHALLENGE_SECRET", "derselbe-wert")
    monkeypatch.setenv("AAE_CHALLENGE_SECRET", "derselbe-wert")
    assert pop._secret() != aae._secret()


# ---------------------------------------------------------------------------
# 3 — die Zugänge selbst
# ---------------------------------------------------------------------------
def test_jeder_zugang_leitet_die_adresse_aus_dem_schluessel_ab(monkeypatch):
    from app import chain_keys
    # registry_write_signer is a KMS signer since S5: tests/test_registry_kms_signer.py.
    for name in ("vc_anchor_signer", "ipr_anchor_signer", "reputation_feedback_signer"):
        monkeypatch.setenv("BASE_ANCHOR_KEY", TEST_KEY)
        monkeypatch.setenv("BASE_WRITE_KEY", TEST_KEY)
        monkeypatch.delenv("BASE_ANCHOR_ADDR", raising=False)
        key, addr = getattr(chain_keys, name)()
        assert addr == TEST_ADDR, name
        assert key == TEST_KEY, name


def test_ein_fehlender_schluessel_nennt_seine_variable(monkeypatch):
    from app import chain_keys
    monkeypatch.delenv("BASE_WRITE_KEY", raising=False)
    with pytest.raises(chain_keys.ChainKeyNotConfigured, match="BASE_WRITE_KEY"):
        chain_keys.ipr_anchor_signer()


def test_eine_deklarierte_adresse_die_nicht_passt_haelt_den_anker_auf(monkeypatch):
    """Auslöseprobe für den Fall 0x9068 aus docs/WALLET_STATE.md."""
    from app import chain_keys
    monkeypatch.setenv("BASE_ANCHOR_KEY", TEST_KEY)
    monkeypatch.setenv("BASE_ANCHOR_ADDR", "0x9068E25d8EA247a24Abf9Ff42BfA084931B3bA91")
    with pytest.raises(chain_keys.ChainKeyNotConfigured, match="BASE_ANCHOR_ADDR"):
        chain_keys.vc_anchor_signer()


def test_kein_zweck_liest_den_schluessel_eines_anderen():
    """Ein Rückfall quer zu den Zwecken ist genau die Kopplung, die S5 löst."""
    text = open(os.path.join(ROOT, "app", "chain_keys.py"), encoding="utf-8").read()
    assert 'os.getenv("%s"' % "BASE_KEY" not in text
    assert "BASE_ADDR" not in text.split('"""', 2)[-1], \
        "die Sendeadresse kommt aus dem Schlüssel, nicht aus der Zahlungsvariable"
