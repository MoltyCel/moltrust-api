#!/usr/bin/env python3
"""Does a script log in to PostgreSQL over the network, or with a password?

ops FIX-DB-PASSWORT-SKRIPTE-1223. On the server PostgreSQL recognises our
account on the local socket (`peer`). A client that names no host takes the
socket: psql, psycopg2 and asyncpg do that by themselves, node-postgres needs
the socket directory as its host. A script that names localhost goes over TCP,
where the server asks for a password, and then the password has to stay valid.

  --repo      every tracked script of this repo, without app/, tests/ and
              .github/. app/ has its own rule (tests/test_db_login.py). Of
              tests/ it reads what the invariants start on the server, with
              conftest.py and the test modules those import. Runs in CI
              through tests/test_check_script_db_logins.py.
  (default)   on the server: our crontab, /etc/crontab, /etc/cron.d, at and
              systemd, both the command lines themselves and the programs they
              start from outside this repo, and ~/bin. No CI sees those files.

Prints one line per finding and the number of findings last. A program we may
not read is a finding. UNREADABLE and exit 2 when the list of programs could
not be read or came back empty.
"""
import argparse
import ast
import os
import pathlib
import re
import stat
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent
SUFFIXES = {".py", ".sh", ".js", ".mjs", ".cjs", ".ts"}
# The API's login is the one place that reads host and password (CI, labs).
SKIPPED = (".github/", "app/", "tests/", "scripts/check_script_db_logins.py")

LOCAL = ("localhost", "127.0.0.1", "::1")
DRIVERS = {"asyncpg", "psycopg2", "psycopg"}
CLIENTS = "psql|pg_dump|pg_restore|pg_isready"
PASSWORD_NAMES = {"MOLTSTACK_DB_PW", "PGPASSWORD"}
HOST_NAMES = {"DB_HOST", "PGHOST"}
LOGIN_KEYS = {"user", "database", "dbname"}

_HOST = r"(?:localhost|127\.0\.0\.1|\[?::1\]?)"
URL = re.compile(rf"postgres(?:ql)?://(?:[^@/\s\"']*@)?{_HOST}(?=[:/?\s\"']|$)")
URL_PASSWORD = re.compile(r"postgres(?:ql)?://[^:@/\s\"']+:[^@/\s\"']+@")
DSN = re.compile(rf"(?=.*\b(?:dbname|user)=).*\bhost={_HOST}(?=[\s\"']|$)")
COMMAND = re.compile(rf"\b(?:{CLIENTS})\b[^|;&]*?\s(?:-h\s*|--host[=\s]\s*)[\"']?{_HOST}")
SHELL_PASSWORD = re.compile(r"\bMOLTSTACK_DB_PW\b|\bPGPASSWORD=")
JS_HOST = re.compile(rf"\bhost:\s*[\"'`]{_HOST}[\"'`]")
JS_PG = re.compile(r"""from\s+["']pg["']|require\(\s*["']pg["']\s*\)""")


def _in_text(text: str) -> list[str]:
    """Findings in one string or one line, whatever the language."""
    out = []
    if URL.search(text) or DSN.search(text) or COMMAND.search(text):
        out.append("names a network host for the database")
    if URL_PASSWORD.search(text):
        out.append("carries a password in the database URL")
    return out


def _names_local(node: ast.AST) -> bool:
    return any(isinstance(n, ast.Constant) and n.value in LOCAL for n in ast.walk(node))


def _python(source: str) -> list[tuple[int, str]]:
    tree = ast.parse(source)
    prose = {id(n.value) for n in ast.walk(tree)
             if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}
    inside_f = {id(v) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for v in n.values}
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            f = n.func
            driver = isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id in DRIVERS
            # DB = dict(host=..., user=...), handed to a driver as **DB
            driver = driver or (isinstance(f, ast.Name) and f.id == "dict"
                                and any(k.arg in LOGIN_KEYS for k in n.keywords))
            for k in n.keywords:
                if driver and k.arg == "host" and _names_local(k.value):
                    out.append((n.lineno, "names a network host for the database"))
                if k.arg in PASSWORD_NAMES:
                    out.append((n.lineno, f"uses {k.arg}"))
            # os.getenv("DB_HOST", "localhost") goes over TCP wherever DB_HOST is unset.
            if (len(n.args) == 2 and isinstance(n.args[0], ast.Constant)
                    and n.args[0].value in HOST_NAMES and _names_local(n.args[1])):
                out.append((n.lineno, "names a network host for the database"))
        elif isinstance(n, ast.Dict):
            entries = {k.value: v for k, v in zip(n.keys, n.values) if isinstance(k, ast.Constant)}
            if "host" in entries and LOGIN_KEYS & entries.keys() and _names_local(entries["host"]):
                out.append((n.lineno, "names a network host for the database"))
        elif isinstance(n, (ast.List, ast.Tuple)):
            words = [e.value if isinstance(e, ast.Constant) else None for e in n.elts]
            if words and isinstance(words[0], str) and re.fullmatch(rf"(.*/)?({CLIENTS})", words[0]):
                pairs = zip(words, words[1:])
                if any(a in ("-h", "--host") and b in LOCAL for a, b in pairs) or any(
                        isinstance(w, str) and w.startswith("--host=") and w[7:] in LOCAL for w in words):
                    out.append((n.lineno, "names a network host for the database"))
        elif isinstance(n, ast.Assign) and _names_local(n.value):
            if any(isinstance(t, ast.Name) and t.id in HOST_NAMES for t in n.targets):
                out.append((n.lineno, "names a network host for the database"))
        elif isinstance(n, ast.JoinedStr):
            text = "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in n.values)
            out += [(n.lineno, f) for f in _in_text(text)]
        elif isinstance(n, ast.Constant) and isinstance(n.value, str):
            if id(n) in prose or id(n) in inside_f:
                continue
            if n.value in PASSWORD_NAMES:
                out.append((n.lineno, f"uses {n.value}"))
            out += [(n.lineno, f) for f in _in_text(n.value)]
    return out


def _lines(source: str, js: bool) -> list[tuple[int, str]]:
    out = []
    pg = js and JS_PG.search(source)
    for no, line in enumerate(source.splitlines(), 1):
        if line.lstrip().startswith("//" if js else "#"):
            continue
        out += [(no, f) for f in _in_text(line)]
        if pg and JS_HOST.search(line):
            out.append((no, "names a network host for the database"))
        if SHELL_PASSWORD.search(line):
            out.append((no, "uses the database password"))
    return out


def logins(source: str, suffix: str) -> list[tuple[int, str]]:
    """(line, finding) for every network or password login in `source`."""
    if suffix == ".py" or re.match(r"#!.*python", source):
        found = _python(source)
    else:
        found = _lines(source, js=suffix in (".js", ".mjs", ".cjs", ".ts"))
    return sorted(set(found))


def selftest_tests() -> list[pathlib.Path]:
    """The tests an invariant starts on the server, and what they import from tests/.

    There they log in like any other program. From 26.12.2026, when the role lost
    its password, c-delegation-chain-ends-at-root was red for that reason alone.
    """
    import yaml  # here only: the server run of this script has the bare python3

    todo = [REPO / "tests" / "conftest.py"]
    for f in sorted((REPO / "docs" / "invariants").glob("*.yaml")):
        query = str(((yaml.safe_load(f.read_text(encoding="utf-8")) or {}).get("abfrage") or {}).get("wert", ""))
        if "pytest" in query:
            todo += [REPO / t for t in re.findall(r"\btests/\w+\.py\b", query)]
    found: list[pathlib.Path] = []
    while todo:
        path = todo.pop(0)
        if path in found or not path.is_file():
            continue
        found.append(path)
        for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(n, ast.ImportFrom) and n.module == "tests":
                todo += [REPO / "tests" / f"{a.name}.py" for a in n.names]
            elif isinstance(n, ast.ImportFrom) and (n.module or "").startswith("tests."):
                todo.append(REPO / (n.module.replace(".", "/") + ".py"))
    return found


def repo_files() -> list[pathlib.Path]:
    out = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z"],
                         capture_output=True, text=True, check=True).stdout
    return [REPO / f for f in out.split("\0")
            if pathlib.Path(f).suffix in SUFFIXES and not f.startswith(SKIPPED)] + selftest_tests()


SYSTEM_CRON = (pathlib.Path("/etc/crontab"), pathlib.Path("/etc/cron.d"))


def _is_file(path: pathlib.Path) -> bool:
    """True as well for a path we may not look at: reading it then names it.

    pathlib.Path.is_file raises there up to Python 3.13, and one such path
    ended the whole check on 26.12.2026.
    """
    try:
        return stat.S_ISREG(os.stat(path).st_mode)
    except PermissionError:
        return True
    except OSError:
        return False


def programs(*texts: str, home: pathlib.Path) -> set[pathlib.Path]:
    """Scripts these command lines name, outside this repo.

    A relative path counts from the last `cd` in its line.
    """
    out = set()
    for line in "\n".join(texts).splitlines():
        if line.lstrip().startswith("#"):
            continue
        line = re.sub(r"~(?=/)|\$HOME|/home/moltstack(?=/)", str(home), line)
        cd = re.findall(r"\bcd\s+([^\s&;|]+)", line)
        for word in re.findall(r"[^\s\"'=;&|<>()]+", line):
            p = pathlib.Path(word)
            if not p.is_absolute() and p.suffix in SUFFIXES and cd:
                p = pathlib.Path(cd[-1]) / p
            if p.is_absolute() and (p.suffix in SUFFIXES or home / "bin" in p.parents) and _is_file(p):
                p = p.resolve()
                if REPO not in p.parents:
                    out.add(p)
    return out


class Unreadable(Exception):
    """A source of the program list did not answer."""


def server_sources() -> tuple[list[tuple[str, str]], list[pathlib.Path]]:
    """([(name, command lines)], [program files]) as the server starts them."""
    home = pathlib.Path.home()

    def ask(*cmd):
        try:
            return subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=True).stdout
        except (OSError, subprocess.SubprocessError) as exc:
            raise Unreadable(f"{' '.join(cmd[:2])}: {type(exc).__name__}") from exc

    texts, closed = [("crontab", ask("crontab", "-l"))], set()
    for place in SYSTEM_CRON:
        # cron itself skips names with a dot in /etc/cron.d
        files = sorted(f for f in place.iterdir() if "." not in f.name) if place.is_dir() else [place]
        for f in files:
            if not f.exists():
                continue
            try:
                texts.append((str(f), f.read_text(encoding="utf-8", errors="replace")))
            except OSError:
                closed.add(f)  # main() reads it again and names it
    units = [u.split()[0] for u in ask("systemctl", "list-units", "--type=service", "--all",
                                       "--no-legend", "--plain").splitlines() if u.split()]
    texts.append(("systemd ExecStart", ask("systemctl", "show", "-p", "ExecStart", "--value", *units)))
    for j in ask("atq").splitlines():
        if j.split():
            texts.append((f"at job {j.split()[0]}", ask("at", "-c", j.split()[0])))
    found = programs(*(t for _, t in texts), home=home)
    if (home / "bin").is_dir():
        found |= {p for p in (home / "bin").iterdir() if p.is_file()}
    return texts, sorted(found | closed)


def _shown(path) -> str:
    return str(path).replace(str(pathlib.Path.home()), "~")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", action="store_true")
    args = ap.parse_args(argv)
    try:
        texts, files = ([], repo_files()) if args.repo else server_sources()
    except Unreadable as exc:
        print(f"UNREADABLE: {exc}")
        return 2
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"UNREADABLE: {type(exc).__name__}")
        return 2
    if not files:
        print("UNREADABLE: no program found")
        return 2
    n = 0
    for name, text in texts:
        for line, what in _lines(text, js=False):
            print(f"{_shown(name)}:{line} {what}")
            n += 1
    for path in files:
        try:
            source = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue  # a binary in ~/bin
        except OSError as exc:
            print(f"{_shown(path)}: not readable ({type(exc).__name__})")
            n += 1
            continue
        try:
            found = logins(source, path.suffix)
        except SyntaxError:
            found = [(0, "not parsable")]
        name = path.relative_to(REPO) if REPO in path.parents else _shown(path)
        for line, what in found:
            print(f"{name}:{line} {what}")
        n += len(found)
    print(n)
    return 0


if __name__ == "__main__":
    os.environ.setdefault("LC_ALL", "C.UTF-8")
    sys.exit(main())
