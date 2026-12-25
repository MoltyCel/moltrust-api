#!/usr/bin/env python3
"""Je Zweck ein Schlüssel, je Schlüssel die Leser, die in der Liste stehen.

Ops-Job S5. Die Liste ist `config/key_purposes.json`; sie nennt für jede
Schlüsselvariable die Dateien, die sie roh lesen dürfen, und für jeden Zweck
die Lesestelle, über die alle anderen gehen.

Geprüft wird viererlei:

1. **Kein neuer Leser.** Ein Rohzugriff aus einer Datei, die nicht in der Liste
   steht, ist ein Befund. So bleibt die Antwort auf „wer liest diesen
   Schlüssel" eine Aufzählung und keine Suche.
2. **Kein toter Eintrag.** Eine Datei, die in der Liste steht und nicht mehr
   liest, ist ebenfalls ein Befund — sonst wächst die Liste zu einer
   Erlaubnismenge, die niemand mehr prüft, und die nächste Umstellung sieht
   eine Kopplung, die es nicht mehr gibt.
3. **Die Lesestelle existiert.** Wer `app/chain_keys.py:ipr_anchor_signer`
   umbenennt, ohne die Liste nachzuziehen, lässt eine Dokumentation zurück, die
   auf eine Funktion zeigt, die es nicht gibt.
4. **An interval or a reason.** Each variable of a purpose is covered by
   `gesetzt_am` with `rotation_tage`, or `ohne_frist` says why none applies.
   Until 2026-12-25 a purpose without a date was skipped without a word.

Mit `--live` kommt die Messung gegen die laufende Umgebung dazu: ist die
Variable je Zweck gesetzt, und leitet der Kettenschlüssel die Adresse ab, die
die Liste nennt. Ausgegeben werden nur Namen und Adressen — ein Schlüsselwert
verlässt diese Datei nicht, auch nicht gekürzt.

`--live` also reports a purpose whose rotation is due: `gesetzt_am` plus
`rotation_tage`, from ROTATION_NOTICE_DAYS before that date on. It is not part
of the repo check, so a date that passes cannot turn an unrelated PR red.

`--moltguard-register <file>` does the same for the keys of MoltGuard. Their
register is config/key_purposes.json in MoltyCel/moltguard; the daily run reads
the deployed copy. A register that cannot be read is a finding.

    python3 scripts/key_purposes_check.py            # nur das Repo
    python3 scripts/key_purposes_check.py --live     # dazu die Umgebung

Exit 0 heißt sauber, 1 heißt Befund, 2 heißt die Prüfung selbst konnte nicht
laufen.
"""

from __future__ import annotations

import argparse
import calendar
import datetime
import json
import os
import re
import subprocess
import sys

CODE_SUFFIXES = (".py", ".js", ".ts", ".mjs", ".cjs", ".sh", ".bash")
# Prosa über einen Schlüssel ist kein Zugriff auf ihn. Diese Verzeichnisse
# halten Berichte, Prüfprotokolle und Spezifikationstexte; sie nennen die
# Variablennamen und lesen sie nicht.
SKIP_PREFIXES = ("docs/", "audits/", "reports/")
# A month: a rotation needs a hand on the server, and the check runs daily.
ROTATION_NOTICE_DAYS = 30
# How MoltGuard's register points to this one for a key both services read.
THIS_REGISTER = "MoltyCel/moltrust-api:config/key_purposes.json"


def tracked_files(root: str) -> list[str]:
    out = subprocess.run(["git", "-C", root, "ls-files"], capture_output=True,
                         text=True, check=True).stdout.splitlines()
    return [p for p in out
            if p.endswith(CODE_SUFFIXES) and not p.startswith(SKIP_PREFIXES)]


def read_patterns(var: str) -> re.Pattern:
    """Wie ein Programm eine Umgebungsvariable liest, nicht wie es sie nennt.

    `BASE_WRITE_KEY=` in einer .env-Vorlage ist eine Zuweisung, ein Satz in
    einem Kommentar ist Prosa; beides darf nicht als Leser zählen. Gesucht
    werden deshalb die Formen, mit denen Python, Node und die Shell lesen.
    """
    v = re.escape(var)
    return re.compile(
        r"(?:"
        rf"""os\.getenv\(\s*["']{v}["']"""
        rf"""|os\.environ\.get\(\s*["']{v}["']"""
        rf"""|os\.environ\[\s*["']{v}["']\s*\]"""
        rf"""|environ\.get\(\s*["']{v}["']"""
        rf"""|getenv\(\s*["']{v}["']"""
        rf"""|process\.env\.{v}\b"""
        rf"""|process\.env\[\s*["']{v}["']\s*\]"""
        rf"""|loadSecret\(\s*["']{v}["']"""
        rf"""|\$\{{{v}\}}"""
        rf"""|\${v}\b"""
        r")"
    )


def readers_in_tree(root: str, variables: list[str]) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {v: set() for v in variables}
    patterns = {v: read_patterns(v) for v in variables}
    for rel in tracked_files(root):
        try:
            text = open(os.path.join(root, rel), encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        for var, pat in patterns.items():
            if pat.search(text):
                found[var].add(rel)
    return found


def accessor_findings(root: str, config: dict) -> list[str]:
    out = []
    for name, purpose in config["zwecke"].items():
        where = purpose.get("zugang") or ""
        if ":" not in where:
            out.append(f"{name}: Zugang ohne Datei:Funktion ({where!r})")
            continue
        path, func = where.rsplit(":", 1)
        full = os.path.join(root, path)
        if not os.path.exists(full):
            out.append(f"{name}: Zugang {path} gibt es nicht")
            continue
        text = open(full, encoding="utf-8", errors="replace").read()
        if not re.search(rf"^\s*(?:async )?def {re.escape(func)}\s*\(", text, re.M):
            out.append(f"{name}: {path} hat keine Funktion {func}")
    return out


def findings(root: str, config: dict) -> list[str]:
    allowed: dict[str, dict[str, str]] = {v: dict(files) for v, files
                                          in config["leser"].items()}
    for var in config.get("ausgelaufen", {}):
        allowed.setdefault(var, {})
    found = readers_in_tree(root, sorted(allowed))

    out = []
    for var in sorted(allowed):
        new = found[var] - set(allowed[var])
        for path in sorted(new):
            out.append(f"{var}: neuer Leser {path} steht nicht in config/key_purposes.json")
        stale = set(allowed[var]) - found[var]
        for path in sorted(stale):
            out.append(f"{var}: {path} steht in der Liste und liest nicht mehr")
    out.extend(accessor_findings(root, config))
    out.extend(interval_findings(config, datetime.date.today()))
    return out


def _due_date(purpose: dict) -> datetime.date | None:
    """`gesetzt_am` plus `rotation_tage`, None when the two give no date."""
    try:
        days = int(purpose["rotation_tage"])
        if days < 1:
            return None
        return (datetime.date.fromisoformat(purpose["gesetzt_am"])
                + datetime.timedelta(days=days))
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def interval_findings(config: dict, today: datetime.date) -> list[str]:
    """Variables with neither a usable rotation date nor a reason.

    Says nothing about a date that has passed: that is `rotation_findings`, in
    the daily run only. A finding here comes from the register, not from the
    calendar, so it can stand in the check of every pull request.
    """
    out = []
    for name, purpose in config["zwecke"].items():
        reasons = purpose.get("ohne_frist", {})
        if not isinstance(reasons, dict):
            out.append(f"{name}: ohne_frist must give a reason per variable")
            continue
        for var in sorted(set(reasons) - set(purpose["variablen"])):
            out.append(f"{name}: ohne_frist names {var}, which is not a variable of this purpose")
        dated = "gesetzt_am" in purpose or "rotation_tage" in purpose
        if dated:
            if _due_date(purpose) is None:
                out.append(f"{name}: gesetzt_am and rotation_tage give no date")
            elif datetime.date.fromisoformat(purpose["gesetzt_am"]) > today:
                out.append(f"{name}: gesetzt_am {purpose['gesetzt_am']} is in the future")
        for var in purpose["variablen"]:
            if str(reasons.get(var) or "").strip():
                continue
            if var in reasons:
                out.append(f"{name}: the reason for {var} in ohne_frist is empty")
            elif not dated:
                out.append(f"{name}: {var} has neither gesetzt_am with rotation_tage "
                           "nor a reason in ohne_frist")
    return out


def _due_findings(name: str, due: datetime.date, today: datetime.date) -> list[str]:
    left = (due - today).days
    if left < 0:
        return [f"{name}: rotation overdue since {due}"]
    if left <= ROTATION_NOTICE_DAYS:
        return [f"{name}: rotation due on {due}"]
    return []


def rotation_findings(config: dict, today: datetime.date) -> list[str]:
    """Purposes whose rotation is due within ROTATION_NOTICE_DAYS or overdue.

    A purpose without a usable date is a finding of `interval_findings`, which
    runs before this one.
    """
    out = []
    for name, purpose in config["zwecke"].items():
        due = _due_date(purpose)
        if due is not None:
            out.extend(_due_findings(name, due, today))
    return out


def add_months(day: datetime.date, months: int) -> datetime.date:
    """The same day `months` later, or the last day of a shorter month."""
    year, month0 = divmod(day.year * 12 + day.month - 1 + months, 12)
    last = calendar.monthrange(year, month0 + 1)[1]
    return datetime.date(year, month0 + 1, min(day.day, last))


def moltguard_rotation_findings(register: dict, config: dict,
                                today: datetime.date) -> list[str]:
    """The same for MoltGuard's register, per key.

    A purpose has `rotation.months` and a date per variable in
    `rotation.set_on`; `rotation.undated` gives the reason for a variable
    without one. A purpose whose rotation is set in this repository names
    THIS_REGISTER instead, and its variables have to be listed here.
    """
    listed_here = {v for purpose in config["zwecke"].values() for v in purpose["variablen"]}
    out = []
    for purpose_name, purpose in register["purposes"].items():
        rotation = purpose["rotation"]
        for var in purpose["variables"]:
            name = f"moltguard {purpose_name}: {var}"
            if "register" in rotation:
                if rotation["register"] != THIS_REGISTER or var not in listed_here:
                    out.append(f"{name}: the register it points to does not list it")
                continue
            if rotation.get("undated", {}).get(var):
                continue
            try:
                set_on = datetime.date.fromisoformat(rotation["set_on"][var])
                months = int(rotation["months"])
            except (KeyError, TypeError, ValueError):
                out.append(f"{name}: no readable date and interval")
                continue
            if set_on > today or months < 1:
                out.append(f"{name}: set on {set_on} for {months} months is not usable")
                continue
            out.extend(_due_findings(name, add_months(set_on, months), today))
    return out


def moltguard_register_findings(path: str, config: dict, today: datetime.date) -> list[str]:
    try:
        with open(path, encoding="utf-8") as fh:
            register = json.load(fh)
        if not register["purposes"]:
            raise ValueError("no purposes")
        return moltguard_rotation_findings(register, config, today)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return [f"moltguard register {path} is not readable ({type(exc).__name__})"]


def _kms_finding(name: str, purpose: dict, addr: str) -> list[str]:
    """A managed signer (`"signierer": "kms"`): GetPublicKey via the accessor."""
    if any(not os.environ.get(v, "").strip() for v in purpose["variablen"]):
        return []  # already reported as unset above
    root = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    if root not in sys.path:
        sys.path.insert(0, root)
    path, func = purpose["zugang"].rsplit(":", 1)
    try:
        import importlib
        accessor = getattr(importlib.import_module(path[:-3].replace("/", ".")), func)
        got = accessor().address
    except Exception as exc:
        return [f"{name}: {func} failed ({type(exc).__name__})"]
    if got.lower() != addr.lower():
        return [f"{name}: KMS key derives {got}, the list says {addr}"]
    print(f"ok {name}: kms -> {got}")
    return []


def live_findings(config: dict) -> list[str]:
    """Die Umgebung, in der der Dienst läuft, gegen die Liste. Keine Werte."""
    out = []
    for name, purpose in config["zwecke"].items():
        for var in purpose["variablen"]:
            if not os.environ.get(var, "").strip():
                out.append(f"{name}: {var} ist in dieser Umgebung nicht gesetzt")
    expected = {}
    for name, purpose in config["zwecke"].items():
        addr = purpose.get("adresse") or ""
        if not addr.startswith("0x"):
            continue
        if purpose.get("signierer") == "kms":
            # No key in the environment to derive from: ask the accessor, which
            # derives the address from the KMS public key. Read-only, signs nothing.
            out.extend(_kms_finding(name, purpose, addr))
            continue
        expected[name] = (purpose["variablen"][0], addr)
    if not expected:
        return out
    try:
        from eth_account import Account
    except ImportError:
        out.append("eth_account fehlt, die Adressprobe konnte nicht laufen")
        return out
    for name, (var, addr) in sorted(expected.items()):
        value = os.environ.get(var, "").strip()
        if not value:
            continue
        try:
            got = Account.from_key(value).address
        except Exception:
            out.append(f"{name}: {var} ist kein brauchbarer Schlüssel")
            continue
        if got.lower() != addr.lower():
            out.append(f"{name}: {var} leitet {got} ab, die Liste nennt {addr}")
        else:
            print(f"ok {name}: {var} -> {got}")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.path.abspath(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")))
    ap.add_argument("--live", action="store_true",
                    help="dazu die Umgebung dieses Prozesses prüfen")
    ap.add_argument("--moltguard-register", metavar="FILE",
                    help="also report due rotations from MoltGuard's register")
    args = ap.parse_args()

    path = os.path.join(args.root, "config", "key_purposes.json")
    try:
        config = json.load(open(path, encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"config/key_purposes.json: {exc}", file=sys.stderr)
        return 2

    problems = findings(args.root, config)
    if args.live:
        problems += live_findings(config)
        problems += rotation_findings(config, datetime.date.today())
    if args.moltguard_register:
        problems += moltguard_register_findings(
            args.moltguard_register, config, datetime.date.today())

    for p in problems:
        print(p)
    zwecke = len(config["zwecke"])
    leser = sum(len(f) for f in config["leser"].values())
    print(f"{zwecke} Zwecke, {leser} erlaubte Lesestellen, {len(problems)} Befunde")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
