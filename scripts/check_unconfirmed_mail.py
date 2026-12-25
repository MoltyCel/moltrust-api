#!/usr/bin/env python3
"""An unconfirmed mail address blocks nobody and gets no mail except the link
(ops FIX-SIGNUP-MAIL-1224, FIX-REGISTER-RENNEN-1225).

POST /auth/signup stores the address a caller names and does not check it. Until
25.12.2026 it also refused a second key for the same address, so a stranger who
named it first kept its holder out, and the quota notice went to whatever address
was stored.

Read from app/ with the AST:

  lookup  no SQL statement selects rows of api_keys or accounts by a mail address
  mail    every function that sends mail asks is_confirmed, or is listed in SENDERS
          with the reason why its recipient needs no confirmation
  domain  every function that takes the mail domain of a key (_email_domain) asks
          is_confirmed; until 25.12.2026 two registrations under made-up addresses
          of a company used up its daily limit on POST /identity/register

_mail_confirmed of app/main.py asks is_confirmed for the account of a key and
counts as asking, as long as it does.

An entry of SENDERS that no function needs any more is a problem too.

Not seen: a condition put together from pieces at run time, and a mail sent by a
helper that is not in SEND.

Last line is UNCONFIRMED MAIL HAS NO EFFECT, or the number of problems. Exit 0, 1,
and 2 when a source cannot be read, or signup or the senders are not found.
"""
from __future__ import annotations

import ast
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
FUNC = (ast.FunctionDef, ast.AsyncFunctionDef)
SIGNUP = ("app/main.py", "signup_for_api_key")
SEND = {"deliver_mail", "aiosmtplib.send", "send_welcome_email"}
ASK = {"is_confirmed", "_mail_confirmed"}

SENDERS = {
    ("app/subscriptions.py", "deliver_mail"): "the sender itself, its callers are checked",
    ("app/evidence_quota.py", "deliver_mail"): "the sender itself, its callers are checked",
    ("app/subscriptions.py", "request_confirmation"): "sends the confirmation link",
    ("app/subscriptions.py", "on_trial_will_end"):
        "a trial starts only after is_confirmed for this account and address (checkout)",
    ("app/reviewer_access.py", "request_reviewer_access"):
        "sends a one-time code to a listed catalog domain, the code is the confirmation",
    ("app/main.py", "send_welcome_email"): "the sender itself, its callers are checked",
    ("app/contact.py", "send_contact_notification"): "goes to our own mailbox",
    ("app/reseller.py", "_send_application_mail"): "goes to our own mailbox",
}

_TABLE = re.compile(r"\b(?:FROM|JOIN|UPDATE)\s+(?:ONLY\s+)?(?:public\.)?\"?(?:api_keys|accounts)\b", re.I)
_WHERE = re.compile(r"\b(?:WHERE|ON)\b(.*)", re.I | re.S)
# A mail column compared with a value. "email IS NULL" names no address.
_BY_MAIL = re.compile(
    r"\bemail(?:_normalized)?\"?\s*\)?\s*(?:=|<>|!=|~|\bIN\b|\bI?LIKE\b|\bIS\s+NOT\s+DISTINCT\s+FROM\b)"
    r"|(?:=|\bLIKE\b)\s*(?:lower\()?(?:\w+\.)?email(?:_normalized)?\b", re.I)


def _text(node: ast.AST):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(_text(v) if isinstance(v, ast.Constant) else "{}" for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _text(node.left), _text(node.right)
        if left is not None or right is not None:
            return (left or "{}") + (right or "{}")
    return None


def selects_by_mail(sql: str) -> bool:
    where = _WHERE.search(sql)
    return bool(_TABLE.search(sql) and where and _BY_MAIL.search(where.group(1)))


def _called(node: ast.Call) -> str:
    f = node.func
    if isinstance(f, ast.Attribute):
        owner = f.value.id if isinstance(f.value, ast.Name) else ""
        return "aiosmtplib.send" if (owner, f.attr) == ("aiosmtplib", "send") else f.attr
    return getattr(f, "id", "")


def _texts(node: ast.AST):
    """(line, text) of every string, a concatenation as one."""
    text = _text(node)
    if text is not None:
        yield node.lineno, text
        return
    for child in ast.iter_child_nodes(node):
        yield from _texts(child)


def check_source(rel: str, source: str, senders=None) -> tuple:
    """(problems, senders seen as (file, function))."""
    senders = SENDERS if senders is None else senders
    tree, problems, seen = ast.parse(source), [], set()
    for line, text in _texts(tree):
        if selects_by_mail(text):
            problems.append(f"{rel}:{line}: selects a key or an account by a mail address")
    for f in ast.walk(tree):
        if not isinstance(f, FUNC):
            continue
        calls = {_called(n) for n in ast.walk(f) if isinstance(n, ast.Call)}
        if f.name == "_mail_confirmed" and "is_confirmed" not in calls:
            problems.append(f"{rel}:{f.lineno}: _mail_confirmed does not ask is_confirmed")
        if "_email_domain" in calls and not calls & ASK:
            problems.append(f"{rel}:{f.lineno}: {f.name} takes a mail domain and does not ask is_confirmed")
        if not calls & SEND:
            continue
        seen.add((rel, f.name))
        if not calls & ASK and (rel, f.name) not in senders:
            problems.append(f"{rel}:{f.lineno}: {f.name} sends mail and does not ask is_confirmed")
    return problems, seen


def check_tree(root: pathlib.Path) -> tuple:
    problems, seen, functions = [], set(), set()
    for path in sorted((root / "app").rglob("*.py")):
        source, rel = path.read_text(encoding="utf-8"), path.relative_to(root).as_posix()
        if "email" in source or "mail" in source:
            found, here = check_source(rel, source)
            problems += found
            seen |= here
            if rel == SIGNUP[0]:
                functions = {n.name for n in ast.parse(source).body if isinstance(n, FUNC)}
    problems += [f"SENDERS: {rel} {name} sends no mail any more, remove the entry"
                 for rel, name in sorted(set(SENDERS) - seen)]
    return problems, seen, SIGNUP[1] in functions


def main() -> int:
    try:
        problems, seen, signup = check_tree(ROOT)
    except (OSError, SyntaxError, UnicodeDecodeError) as exc:
        print(f"UNREADABLE: {type(exc).__name__}: {exc}")
        return 2
    if not seen or not signup:
        print(f"UNREADABLE: {'no mail sender' if not seen else SIGNUP[1]} found in app/")
        return 2
    for p in problems:
        print(f"  {p}")
    print(f"functions in app/ that send mail: {len(seen)}")
    print(len(problems) if problems else "UNCONFIRMED MAIL HAS NO EFFECT")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
