#!/usr/bin/env python3
"""What a visitor types into a form stays off Telegram (ops FIX-FORMULAR-KOPIEN-1223).

Until 24.12.2026 a reseller application reached Telegram twice: in the notice of
POST /reseller/apply, and through the mail agent, which reads the mail copy. The
texts also stayed in files on the server that no retention job reaches.

Read from the source with the AST, nothing is imported:

  notice    in a file under app/ that takes a form (FORMS), no call to a
            Telegram sender carries the form object or one of its fields; the
            notice is built from the row id
  mails     every file under app/ that mails a submission to ourselves (it sets
            Reply-To) uses a subject the mail agent knows as a form mail
            (FORMULAR_MAILS in agents/mail_agent.py). A new form, or a changed
            subject, is found here before its first mail is

Read from the state files of the server, entries from SINCE on:

  store     no proposal of the mail agent for a form mail without the mark
            "formular", under which subject and address are left out
  register  no decision point of kind reseller-antrag beyond the fixed notice

A state file that does not exist yet has no entries. One that cannot be parsed
is exit 2.

Prints one line per finding and the count last, which is what
scripts/selftest.py reads. Exit 0 when the count is 0, 1 otherwise, 2 when a
source or a state file cannot be read.
"""
from __future__ import annotations

import ast
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SINCE = "2026-12-28T00:00:00"
AGENT = "agents/mail_agent.py"
# file -> the parameter that holds the submitted form
FORMS = {"app/reseller.py": "body", "app/contact.py": "payload"}
SENDER = re.compile(r"(?:^|_)(?:telegram|telegram_message|notice|befunde)$")
OWN = "info@moltrust.ch"
NOTICE = re.compile(r"Neuer Reseller-Antrag [0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\. "
                    r"Lesen und beantworten im Postfach \S+; fehlt die Mail, steht der Antrag "
                    r"in der Tabelle reseller_applications\.")
FUNC = (ast.FunctionDef, ast.AsyncFunctionDef)


class Unreadable(Exception):
    pass


def tree(root: Path, rel: str) -> ast.Module:
    try:
        return ast.parse((root / rel).read_text(encoding="utf-8"))
    except (OSError, SyntaxError) as e:
        raise Unreadable(f"{rel}: {type(e).__name__}") from None


def last_name(node: ast.AST) -> str:
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


def names(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def notice_findings(root: Path) -> list[str]:
    """Telegram senders called with the form, directly or through asyncio.to_thread."""
    out = []
    for rel, form in FORMS.items():
        for func in (n for n in ast.walk(tree(root, rel)) if isinstance(n, FUNC)):
            # The form and every variable assigned from it, except the row id,
            # which comes back from the INSERT that was given the form.
            tainted = {form}
            for _ in range(2):
                for n in ast.walk(func):
                    if isinstance(n, ast.Assign) and names(n.value) & tainted:
                        tainted |= {t.id for t in n.targets if isinstance(t, ast.Name)}
            tainted.discard("app_id")
            for call in (n for n in ast.walk(func) if isinstance(n, ast.Call)):
                called = [last_name(call.func)] + [last_name(a) for a in call.args]
                if any(SENDER.search(c) for c in called if c) and names(call) & tainted:
                    out.append(f"{rel}:{call.lineno}: a Telegram sender is given the form")
    return sorted(set(out))   # a call inside asyncio.to_thread is met twice


def known_subjects(root: Path) -> list[str]:
    for n in ast.walk(tree(root, AGENT)):
        ziel = n.target if isinstance(n, ast.AnnAssign) else n.targets[0] if isinstance(n, ast.Assign) else None
        if ziel is not None and last_name(ziel) == "FORMULAR_MAILS" and n.value is not None:
            return [start for start, _name in ast.literal_eval(n.value)]
    raise Unreadable(f"{AGENT}: FORMULAR_MAILS not found")


def header_values(t: ast.Module, header: str) -> list[tuple[int, ast.AST]]:
    """(line, value) of every `msg["<header>"] = value`."""
    return [(n.lineno, n.value) for n in ast.walk(t) if isinstance(n, ast.Assign)
            for ziel in n.targets
            if isinstance(ziel, ast.Subscript) and isinstance(ziel.slice, ast.Constant)
            and ziel.slice.value == header]


def fixed_start(value: ast.AST) -> str:
    """The constant text a subject starts with; "" when it starts with a variable."""
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return value.value
    if isinstance(value, ast.JoinedStr):
        return fixed_start(value.values[0]) if value.values else ""
    if isinstance(value, ast.Call) and value.args:      # str(Header(f"...", "utf-8"))
        return fixed_start(value.args[0])
    return ""


def mail_findings(root: Path) -> list[str]:
    known = known_subjects(root)
    out, seen = [], set()
    for path in sorted((root / "app").rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if '"Reply-To"' not in path.read_text(encoding="utf-8"):
            continue
        t = tree(root, rel)
        if not header_values(t, "Reply-To"):
            continue
        seen.add(rel)
        for line, value in header_values(t, "Subject"):
            start = fixed_start(value)
            if not any(start.startswith(k) for k in known):
                out.append(f"{rel}:{line}: subject {start[:40]!r} is not in FORMULAR_MAILS")
    for rel in sorted(set(FORMS) - seen):
        out.append(f"{rel}: no mail with a Reply-To found, the check looks in the wrong place")
    return out


def store_findings(path: str, known: list[str]) -> list[str]:
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as e:
        raise Unreadable(f"{path}: {type(e).__name__}") from None
    # The id only: the subject is what must not get out.
    return [f"mail agent proposal {str(vid)[:12]}: form mail stored with its subject"
            for vid, v in d.items()
            if v.get("absender") == OWN and not v.get("formular")
            and str(v.get("erstellt_at") or "") >= SINCE
            and any(str(v.get("betreff") or "").startswith(k) for k in known)]


def register_findings(paths: list[str]) -> list[str]:
    out = []
    for path in paths:
        try:
            with open(path, encoding="utf-8") as fh:
                rows = [json.loads(line) for line in fh if line.strip()]
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as e:
            raise Unreadable(f"{path}: {type(e).__name__}") from None
        for i, e in enumerate(rows, 1):
            if e.get("art") != "reseller-antrag" or str(e.get("ts") or "") < SINCE:
                continue
            if not all(NOTICE.fullmatch(str(e.get(k) or "").strip()) for k in ("punkt", "volltext")):
                out.append(f"{os.path.basename(path)} line {i}: more than the fixed notice")
    return out


def main() -> int:
    from app import entscheidungen, paths
    try:
        found = (notice_findings(ROOT) + mail_findings(ROOT)
                 + store_findings(paths.data("mail_agent", "vorschlaege.json"), known_subjects(ROOT))
                 + register_findings([entscheidungen.pfad(), entscheidungen.register_pfad()]))
    except Unreadable as e:
        print(f"not readable: {e}")
        return 2
    for f in found:
        print(f)
    print(len(found))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
