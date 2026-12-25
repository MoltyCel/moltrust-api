"""Render a selftest JSON as a GitHub job summary. Formatting only.

Its own file because the alternative is a heredoc inside a YAML block scalar,
and that is how the workflow stopped parsing the first time.

    ops/supervise_summary.py <file>         the table for the job summary
    ops/supervise_summary.py --red <file>   the names of the red checks, one line
    ops/supervise_summary.py --light <file> the light the answer states, or "none"

The job summary is readable in the browser only, neither the API nor
`gh run view --log` returns it. --red puts the names into the log and into the
annotation of the failed step (ops SUPERVISE-ROT-1223). Names only: the detail
text stays in the summary.
"""
import json
import sys

LAMP = {"green": "✅", "yellow": "⚠️", "red": "❌"}
RANK = {"red": 0, "yellow": 1, "green": 2}


def red(path: str) -> int:
    try:
        findings = json.load(open(path)).get("findings") or []
        names = sorted(str(f["check"]) for f in findings if f.get("light") == "red")
    except Exception:
        names = []
    print(", ".join(names) or "no check named in the answer")
    return 0


def light(path: str) -> int:
    try:
        said = str(json.load(open(path)).get("light"))
    except Exception:
        said = ""
    print(said if said in LAMP else "none")
    return 0


def main() -> int:
    if sys.argv[1] == "--red":
        return red(sys.argv[2])
    if sys.argv[1] == "--light":
        return light(sys.argv[2])
    try:
        doc = json.load(open(sys.argv[1]))
    except Exception as e:
        print(f"Antwort nicht lesbar: {type(e).__name__}: {e}")
        print("\nDas ist selbst ein Befund — der Server hat etwas geschickt, "
              "das kein Selbsttest-JSON ist.")
        return 0
    findings = doc.get("findings") or []
    counts = {k: sum(1 for f in findings if f.get("light") == k)
              for k in ("green", "yellow", "red")}
    print(f"Stand {doc.get('at')} · Gesamt **{doc.get('light')}** · "
          f"{counts['green']} grün, {counts['yellow']} gelb, {counts['red']} rot\n")
    if not findings:
        print("Keine Prüfpunkte im Ergebnis — der Lauf hat nichts geprüft, "
              "und das ist nicht dasselbe wie grün.")
        return 0
    print("| | Prüfpunkt | Befund | Korrektur |")
    print("|---|---|---|---|")
    for f in sorted(findings, key=lambda f: (RANK.get(f.get("light"), 9),
                                             f.get("check", ""))):
        fix = f.get("fix") or "—"
        detail = str(f.get("detail", "")).replace("|", "\\|")
        print(f"| {LAMP.get(f.get('light'), '?')} | `{f.get('check')}` | "
              f"{detail} | {fix} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
