"""Register sources for the mandate check (ops MANDAT-CHECK-1209).

Zefix (Switzerland)
  Read through the JSON backend of the public web UI at www.zefix.ch, the same
  calls the browser makes, without credentials:
    POST /ZefixREST/api/v1/firm/search.json   UID -> ehraid
    GET  /ZefixREST/api/v1/firm/{ehraid}.json company, status, SHAB publications
  The credentialed ZefixPublicREST (www.zefix.admin.ch/ZefixPublicREST) answers
  401 without an account issued by the Federal Office of Justice and carries no
  person fields. OR Art. 936 and HRegV Art. 14 make the register data free to
  read; the Federal Office of Justice allows single queries and no bulk
  extraction. This module makes two requests per check and caches the record
  for CACHE_SECONDS.

  Persons and signature rights are not structured fields in any Swiss source;
  they exist only in the text of the SHAB publications ("Eingetragene Personen
  neu oder mutierend: ...", "Ausgeschiedene Personen und erloschene
  Unterschriften: ..."). parse_shab_persons reads the German wording. A
  publication list that does not reach back to the first entry (each
  publication cites its predecessor) is marked incomplete; a person missing
  from an incomplete history is then unresolved, not absent.

Handelsregister (Germany)
  handelsregister.de has no API. Its Nutzungsordnung allows single retrievals,
  forbids more than 60 searches or retrievals per hour and systematic
  retrieval. This endpoint does not scrape it: a German identifier is answered
  503 source_unavailable with that reason, and the call is counted, so the
  demand for the source is measurable before anyone decides how to obtain it.
"""
from __future__ import annotations

import datetime as dt
import html
import re
import time

import httpx

from app.mandate_check import RegisterPerson, RegisterRecord

ZEFIX_BASE = "https://www.zefix.ch/ZefixREST/api/v1"
TIMEOUT = 10.0
CACHE_SECONDS = 3600
USER_AGENT = "moltrust-mandate-check/1.0"


class SourceUnavailable(Exception):
    """The register could not be read. Carries a reason; never becomes a result."""

    def __init__(self, source: str, reason: str):
        super().__init__(f"{source}: {reason}")
        self.source, self.reason = source, reason


class NotFound(Exception):
    def __init__(self, source: str, company_id: str):
        super().__init__(f"{source}: {company_id} not found")
        self.source, self.company_id = source, company_id


# --- SHAB text -----------------------------------------------------------------

_HEADER_SPLIT = re.compile(r"\.\s+(?=[A-ZÄÖÜ][^.;:\[\]]{2,60}:)")
_PREV_PUB = re.compile(r"\(SHAB Nr\.\s*\d+\s+vom\s+(\d{2}\.\d{2}\.\d{4}),\s*Publ\.\s*([0-9A-Z-]+)\)")
_SIGNATURES = (
    (re.compile(r"kollektivunterschrift zu zweien|kollektivprokura zu zweien", re.IGNORECASE), "collective_2"),
    (re.compile(r"einzelunterschrift|einzelprokura", re.IGNORECASE), "single"),
    (re.compile(r"ohne zeichnungsberechtigung", re.IGNORECASE), "none"),
)
_SIG_TEXT = re.compile(r"(mit [A-Za-zäöü]+(?:unterschrift|prokura)(?: zu zweien)?|ohne Zeichnungsberechtigung)")
_NEW = "Eingetragene Personen neu oder mutierend"
_GONE = "Ausgeschiedene Personen und erloschene Unterschriften"


def clean_message(raw: str) -> str:
    """Strip the <FT> markup, unescape entities and undo the double UTF-8 encoding
    some Zefix messages carry ("ZÃ¼rich")."""
    s = raw or ""
    if "Ã" in s:
        try:
            s = s.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    s = re.sub(r"<[^>]+>", "", s)
    return html.unescape(s).strip()


def _sections(text: str) -> dict[str, str]:
    out = {}
    for part in _HEADER_SPLIT.split(text):
        head, sep, body = part.partition(":")
        if sep:
            out[head.strip()] = body.strip().rstrip(".")
    return out


def _signature(text: str) -> tuple[str, str]:
    m = _SIG_TEXT.search(text)
    for rx, mode in _SIGNATURES:
        if rx.search(text):
            return mode, (m.group(1) if m else rx.pattern)
    return "unknown", ""


def _entries(body: str):
    """Split a person section into (name, current text, previous text or None)."""
    depth, cur, parts = 0, "", []
    for ch in body:            # split on ';' outside [...]
        depth += ch == "["
        depth -= ch == "]"
        if ch == ";" and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    for p in parts:
        p = p.strip()
        if not p:
            continue
        prev = None
        m = re.search(r"\[bisher:\s*(.*?)\]", p)
        if m:
            prev, p = m.group(1), (p[:m.start()] + p[m.end():]).strip()
        bits = [b.strip() for b in p.split(",")]
        if len(bits) > 1 and not re.match(r"^(in|von|de|di|da)\s", bits[1]):
            name = f"{bits[1]} {bits[0]}"            # "Muster, Anna" -> "Anna Muster"
        else:
            name = bits[0]
        yield name, p, prev


def parse_shab_persons(pubs: list[dict]) -> tuple[list[RegisterPerson], bool]:
    """Persons from SHAB publications, oldest first. Returns (persons, complete).

    entered      date since which the current signature mode is published; when
                 the oldest publication read already names it as "bisher", the
                 real date is earlier and entered_ref says "on or before".
    complete     False when the oldest publication cites a predecessor that is
                 not in the list, i.e. the history does not reach the first entry.
    """
    pubs = sorted(pubs, key=lambda p: p.get("shabDate") or "")
    ids = {str(p.get("shabId")) for p in pubs}
    complete = True
    if pubs:
        m = _PREV_PUB.search(clean_message(pubs[0].get("message", "")))
        if m and m.group(2) not in ids:
            complete = False
    people: dict[str, RegisterPerson] = {}
    for p in pubs:
        date = dt.date.fromisoformat(p["shabDate"])
        ref = f"SHAB {date.strftime('%d.%m.%Y')}, Publ. {p.get('shabId')}"
        text = clean_message(p.get("message", ""))
        secs = _sections(text)
        for name, cur, _prev in _entries(secs.get(_GONE, "")):
            person = people.get(name) or RegisterPerson(name=name, signature="unknown", signature_text="")
            person.removed, person.removed_ref = date, ref
            people[name] = person
        for name, cur, prev in _entries(secs.get(_NEW, "")):
            mode, wording = _signature(cur)
            old = people.get(name)
            prev_mode = _signature(prev)[0] if prev is not None else None
            same_as_before = prev_mode == mode or (old is not None and old.signature == mode and not old.removed)
            func = re.sub(r"\s+", " ", ", ".join(
                b for b in cur.split(",")[2:] if b.strip() and not _SIG_TEXT.search(b)
                and "Stammanteil" not in b and "Staatsangehörig" not in b and not b.strip().startswith(("in ", "von ")))).strip()
            if old and same_as_before and old.entered:
                entered, entered_ref = old.entered, old.entered_ref
            elif prev_mode == mode:
                entered, entered_ref = date, f"on or before {ref}"
            else:
                entered, entered_ref = date, ref
            people[name] = RegisterPerson(
                name=name, signature=mode, signature_text=wording, function=func,
                entered=entered, entered_ref=entered_ref,
                last_change=date, last_change_ref=ref)
    return list(people.values()), complete


# --- Zefix --------------------------------------------------------------------

_STATUS = {"EXISTIEREND": "active", "GELOESCHT": "deleted", "AUFGELOEST": "in_liquidation"}
_cache: dict[str, tuple[float, RegisterRecord]] = {}


def _now() -> str:
    return dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


async def fetch_zefix(uid: str, client: httpx.AsyncClient | None = None) -> RegisterRecord:
    hit = _cache.get(uid)
    if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1]
    own = client is None
    client = client or httpx.AsyncClient(timeout=TIMEOUT, headers={"User-Agent": USER_AGENT})
    try:
        r = await client.post(f"{ZEFIX_BASE}/firm/search.json",
                              json={"name": uid, "languageKey": "de", "maxEntries": 30, "offset": 0})
        if r.status_code == 404:
            raise NotFound("zefix", uid)
        if r.status_code != 200:
            raise SourceUnavailable("zefix", f"search HTTP {r.status_code}")
        hits = [f for f in (r.json().get("list") or []) if f.get("uidFormatted") == uid]
        if not hits:
            raise NotFound("zefix", uid)
        if len(hits) > 1:
            raise SourceUnavailable("zefix", f"{len(hits)} register entries carry this UID")
        url = f"{ZEFIX_BASE}/firm/{int(hits[0]['ehraid'])}.json"
        r = await client.get(url)
        if r.status_code != 200:
            raise SourceUnavailable("zefix", f"firm HTTP {r.status_code}")
        firm = r.json()
    except httpx.HTTPError as e:
        raise SourceUnavailable("zefix", e.__class__.__name__) from None
    except ValueError:
        raise SourceUnavailable("zefix", "response is not JSON") from None
    finally:
        if own:
            await client.aclose()
    if firm.get("uidFormatted") != uid:
        raise SourceUnavailable("zefix", "firm document names a different UID")
    persons, complete = parse_shab_persons(firm.get("shabPub") or [])
    status = _STATUS.get(firm.get("status"), "unknown")
    since = firm.get("deleteDate") if status == "deleted" else None
    rec = RegisterRecord(
        source="zefix", company_id=uid, name=firm.get("name") or "", status=status,
        status_since=dt.date.fromisoformat(since[:10]) if since else None,
        status_ref=f"Zefix status {firm.get('status')}" + (f", deleted {since[:10]}" if since else ""),
        url=url, retrieved_at=_now(), persons=persons, persons_complete=complete,
        history_from=min((p["shabDate"] for p in firm.get("shabPub") or []), default=None))
    _cache[uid] = (time.monotonic(), rec)
    return rec


async def fetch(source: str, company_id: str) -> RegisterRecord:
    if source == "zefix":
        return await fetch_zefix(company_id)
    if source == "handelsregister":
        raise SourceUnavailable(
            "handelsregister",
            "handelsregister.de offers no API; its Nutzungsordnung limits retrieval to "
            "60 per hour and forbids systematic retrieval, so this endpoint does not read it")
    raise SourceUnavailable(source, "unknown source")
