"""No daily post reaches Lars without evidence (ops TAGESPOST-QUALITAET-1227).

On 27.12.2026 both daily posts put a draft before Lars that did not hold. One
told an incident about our own audit records that never happened that way, the
other called a z-score of 21 "21x volume". Both texts came from a model that
was given a topic and no sources.

A draft is now a title and paragraphs of sentences, and every sentence names the
facts it rests on. `offer()` is the only way from a daily post to
`social_drafts.offer()`. It refuses the draft unless

  * every sentence cites facts, and each of them passes its own check now:
    the code is there, the route or the answer is live, the quote stands in the
    source, the market still reads the same;
  * the sentence says no more than its facts: each number and each content word
    occurs in them, and it carries a negation exactly when they do;
  * a sentence about MolTrust cites a fact about MolTrust, which needs both a
    place in the code and a live answer;
  * agents/voice_gate.py passes it (the mechanical part of ops/sprachregeln.md).

What this cannot see: a sentence that rearranges the words of a true fact into a
false one. Lars gets the facts and their sources below the draft for that.

The facts of the MolTrust post stand in config/post_facts.json, those of the
market post are built from the reading in agents/moltguard.py.
"""
from __future__ import annotations

import ast
import functools
import html
import json
import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import requests

from agents import voice_gate
from app import social_drafts

log = logging.getLogger("post_evidence")

REPO = Path(__file__).resolve().parents[1]
REGISTER = REPO / "config" / "post_facts.json"
API = "https://api.moltrust.ch"
REFUSED = "evidence_missing"
UNDELIVERED = "draft_not_delivered"


class Fact(NamedTuple):
    text: str
    source: str
    check: Callable[[], str | None]   # why it does not hold right now, or None
    ours: bool = False                # a statement about MolTrust


Sentence = tuple[str, list[str]]      # the text and the ids of its facts


# ── checking a fact ──

@functools.lru_cache(maxsize=None)
def _page(url: str) -> str:
    r = requests.get(url, timeout=30, headers={"User-Agent": "moltrust-agent/1.0"})
    if r.status_code != 200:
        raise requests.RequestException(f"HTTP {r.status_code}")
    return r.text


def _plain(text: str) -> str:
    text = re.sub(r"(?s)<(script|style)[^>]*>.*?</\1>", " ", text)
    if "<html" in text.lower():
        text = html.unescape(re.sub(r"<[^>]+>", "", text))
    return re.sub(r"\s+", " ", text)


def code_problem(path: str, symbol: str, value=None) -> str | None:
    """None when `symbol` stands at module level of `path`, with `value` if one is given.

    For a dict `value` names the entries that have to be there.
    """
    try:
        tree = ast.parse((REPO / path).read_text(encoding="utf-8"))
    except (OSError, SyntaxError) as e:
        return f"{path} not readable ({type(e).__name__})"
    for node in tree.body:
        targets = getattr(node, "targets", [getattr(node, "target", None)])
        names = [getattr(node, "name", None)] + [getattr(t, "id", None) for t in targets]
        if symbol not in names:
            continue
        if value is None:
            return None
        try:
            found = ast.literal_eval(node.value)
        except (AttributeError, ValueError):
            return f"{path}:{symbol} is not a constant"
        same = (all(found.get(k) == v for k, v in value.items())
                if isinstance(value, dict) and isinstance(found, dict) else found == value)
        return None if same else f"{path}:{symbol} has another value"
    return f"{path} has no {symbol}"


def _register_problem(raw: dict) -> str | None:
    if not any(raw.get(k) for k in ("code", "quote")):
        return "names no source"
    if raw.get("ours") and not (raw.get("code") and (raw.get("route") or raw.get("live"))):
        return "a statement about MolTrust needs its code and a live answer"
    if raw.get("code"):
        problem = code_problem(**raw["code"])
        if problem:
            return problem
    try:
        if raw.get("route"):
            method, path = raw["route"].split()
            if method.lower() not in json.loads(_page(f"{API}/openapi.json"))["paths"].get(path, {}):
                return f"{raw['route']} is not live"
        if raw.get("live") and raw["live"]["contains"] not in _page(API + raw["live"]["path"]):
            return f"{raw['live']['path']} does not answer {raw['live']['contains']!r}"
        if raw.get("quote") and _plain(raw["quote"]["text"]) not in _plain(_page(raw["quote"]["url"])):
            return f"the quote is not at {raw['quote']['url']}"
    except (requests.RequestException, ValueError, KeyError) as e:
        return f"source not readable ({type(e).__name__}: {str(e)[:80]})"
    return None


def _source(raw: dict) -> str:
    code = raw.get("code")
    parts = [f"{code['path']}:{code['symbol']}" if code else "", raw.get("route") or "",
             f"GET {raw['live']['path']}" if raw.get("live") else "",
             raw["quote"]["url"] if raw.get("quote") else ""]
    return ", ".join(p for p in parts if p)


def register() -> tuple[dict[str, Fact], dict[str, list[str]]]:
    """The facts of the MolTrust post by id, and the topics with their fact ids."""
    raw = json.loads(REGISTER.read_text(encoding="utf-8"))
    facts = {k: Fact(v["text"], _source(v), functools.partial(_register_problem, v),
                     bool(v.get("ours"))) for k, v in raw["facts"].items()}
    return facts, raw["topics"]


# ── a sentence against its facts ──

NUMBER_WORDS = {w: str(i) for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split())}
NEGATION = re.compile(r"\b(?:no|not|never|none|nothing|nobody|neither|nor|without|cannot)\b|n't\b", re.I)
# Words that claim nothing by themselves. Quantifiers (all, only, every), modals
# (must, will, can) and causes (because, therefore) are missing on purpose: a
# sentence may use them only when its facts do.
NEUTRAL = frozenset("""
a an the this that these those it its itself he she they them their there here
i we us our ours you your yours
and or but so if then than as when while where whether which who whom whose what how
of in on at to from for with by into onto over about between after before during per
is are was were be been being am do does did done has have had having
also too such same other another own
""".split())
# "US" is a country, "us" is not.
OURS = re.compile(r"\b(?:(?i:moltrust|moltguard|molcheck|moltproof)|[Ww]e|us|[Oo]urs?)\b")
_TOKEN = re.compile(r"[^\W\d_]+(?:'[a-z]+)?|\d+(?:[.,:]\d+)*")


def _stem(word: str) -> str:
    word = NUMBER_WORDS.get(word, word)
    if word[0].isdigit():
        return word
    word = word.split("'")[0]
    for ending, new in (("ies", "y"), ("ied", "y"), ("ing", ""), ("ed", ""), ("es", ""), ("s", "")):
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            word = word[:-len(ending)] + new
            break
    word = word.removesuffix("e")
    return word[:-1] if len(word) > 3 and word[-1] == word[-2] else word


def _content(text: str) -> dict[str, str]:
    """Stem -> word, for every word that says something and every number."""
    text = NEGATION.sub(" ", voice_gate.normalise(text)).lower()
    return {_stem(t): t for t in _TOKEN.findall(text) if t not in NEUTRAL}


def _sentence_problems(text: str, ids: list[str], facts: dict[str, Fact]) -> list[str]:
    shown = f"“{text[:90]}”"
    if not ids:
        return [f"{shown} names no fact"]
    unknown = [i for i in ids if i not in facts]
    if unknown:
        return [f"{shown} names facts that do not exist: {', '.join(unknown)}"]
    cited = [facts[i] for i in ids]
    carried = {s for f in cited for s in _content(f.text)}
    out = []
    loose = [word for stem, word in _content(text).items() if stem not in carried]
    if loose:
        out.append(f"{shown} says more than its facts: {', '.join(loose)}")
    if bool(NEGATION.search(text)) != any(NEGATION.search(f.text) for f in cited):
        out.append(f"{shown} and its facts differ in a negation")
    if OURS.search(text) and not any(f.ours for f in cited):
        out.append(f"{shown} speaks about MolTrust without a fact about MolTrust")
    return out


def problems(title: Sentence, paragraphs: list[list[Sentence]], facts: dict[str, Fact],
             refresh: bool = True) -> list[str]:
    """Every reason why this draft may not go to Lars. Empty when it may."""
    sentences = [title] + [s for p in paragraphs for s in p]
    if len(sentences) < 2:
        return ["the draft has no text"]
    out = [p for text, ids in sentences for p in _sentence_problems(text, ids, facts)]
    cited = {i: facts[i] for _, ids in sentences for i in ids if i in facts}
    for i, fact in cited.items():
        reason = fact.check()
        if reason:
            out.append(f"fact {i} does not hold: {reason}")
    # The scan ends a sentence at every full stop, "U.S." included.
    text = re.sub(r"\b([A-Z])\.([A-Z])\.", r"\1\2", "\n\n".join([title[0], body(paragraphs)]))
    try:
        scan = voice_gate.scan([text], mode="article",
                               source_text="\n".join(f.text for f in cited.values()) or "none",
                               refresh=refresh)
    except (RuntimeError, ValueError) as e:
        return out + [f"voice_gate did not run: {e}"]
    return out + [f"voice_gate: {v}" for v in scan["violations"]]


def body(paragraphs: list[list[Sentence]]) -> str:
    return "\n\n".join(" ".join(text for text, _ in p) for p in paragraphs)


def offer(source: str, title: Sentence, paragraphs: list[list[Sentence]], facts: dict[str, Fact], *,
          account: str, submolt: str, headline: str) -> tuple[str | None, str]:
    """Put the draft before Lars if it holds. (number, "ok") or (None, the reason)."""
    found = problems(title, paragraphs, facts)
    if found:
        for p in found:
            log.error(f"draft refused: {p}")
        return None, REFUSED
    cited = dict.fromkeys(i for _, ids in [title] + [s for p in paragraphs for s in p] for i in ids)
    sources = dict.fromkeys(facts[i].source for i in cited)
    draft_id = social_drafts.offer(
        source, ["moltbook"], [body(paragraphs)], title=title[0],
        target={"account": account, "submolt": submolt}, headline=headline,
        context="Belege, eben geprüft:\n" + "\n".join(f"- {s}" for s in sources))
    return draft_id, "ok" if draft_id else UNDELIVERED
