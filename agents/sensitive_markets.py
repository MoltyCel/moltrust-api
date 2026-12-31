"""Which markets are about war, attacks, deaths or a person's health (ops TAGESPOST-SENSIBLE-MAERKTE-0101).

On 31.12.2026 the daily post on "Will the U.S. invade Iran before 2027?" asked the
readers what had moved the price, and said that the data leaves it open. Lars
dropped the draft. Next to military action, deaths, attacks or somebody's illness
such a sentence invites rumours, so these markets get a post of their own kind:
no question about the cause, no hint that it is open, and only with a dated public
report (agents/event_report.py, agents/market_post_rules.py).

A market belongs to the group when the words of its question say so, or one of its
Polymarket tags. One of the two is enough. Measured on 31.12.2026: the tags alone
miss the invasion of Cuba (1107878) and of Taiwan (1633611), the words alone miss
"Strait of Hormuz traffic returns to normal". The tags are a list of whole names,
because `multi-strikes` stands on every Bitcoin market with several prices.

What this cannot see: a market of the group whose question uses none of the words
and that has none of the tags.
"""
from __future__ import annotations

import re

FORCE, DEATH, HEALTH = "force", "death", "health"

# Taken out before the search: the same words in sport, trade, film and games.
_OTHER_SENSE = re.compile(r"""
    \b(?:strike\s+(?:price|rate|zone)s? | strikeouts? | (?:on|rail|labou?r|teachers'?|writers'?|actors'?|pilots'?
        |workers'?|port|general|union|hunger)\s+strikes? | strikes?\s+(?:a\s+)?deals?
      | (?:trade|tariff|price|bidding|culture|console|streaming)\s+wars? | star\s+wars | infinity\s+war | god\s+of\s+war
      | war\s+(?:chest|room|machine) | cold\s+war
      | (?:total|most|player|map|team)\s+kills? | kills?\s+(?:over|under|handicap|spread) | kill\s+bill
      | death\s+(?:stranding|cross|valley|note) | (?:red|evil|walking|grateful|left\s+4)\s+dead | dead\s+(?:heat|space|cat|island)
      | shooting\s+(?:guards?|percentage|stars?) | (?:three|3)[\s-]?point\s+shooting
      | (?:51%|sybil|cyber|hacker|phishing|ddos|flash\s+loan)[\s-]*attacks? | attack\s+on\s+titan
      | nuclear\s+(?:power|energy|plants?|reactors?|fusion) | photo\s*bomb\w* | bombshells?
      | market\s+capture | carbon\s+capture\w*
    )\b
  | \bDie\s+(?:Hard|Linke)\b
""", re.I | re.X)

WORDS = {
    FORCE: re.compile(r"""\b(?:
        invad\w* | invasions? | wars? | warfare | milit(?:ary|arily|ia|ias) | air\s?strikes? | strikes? | struck
      | (?<!heart\ )attack(?:s|ed|ing|ers?)? | bomb(?:s|ed|ing|ings|er|ers)? | missiles? | drones? | shell(?:ed|ing)
      | blockad\w* | cease-?fires? | truces? | troops? | hostilit\w* | airspace\s+(?:closed|closure)
      | (?:ground|military)\s+offensives? | nuclear | captur\w* | occup(?:y|ies|ied|ation) | annex\w* | mobili[sz]ation
      | terror\w* | assassinat\w* | hostages? | kidnap\w* | abduct\w* | sabotag\w* | massacres? | genocide
      | shoot(?:s|ings?)? | shot\s+(?:dead|down) | gunm[ae]n | stabb\w* | explosions? | hijack\w* | insurgen\w* | coups?
    )\b""", re.I | re.X),
    DEATH: re.compile(r"""\b(?:
        die[sd]? | dying | deaths? | dead | kill(?:s|ed|ing|ings)? | murder\w* | casualt\w* | fatalit\w*
      | suicides? | funerals? | pass(?:es|ed)?\s+away | alive | death\s+toll | execut(?:ed|ions?)
    )\b""", re.I | re.X),
    HEALTH: re.compile(r"""\b(?:
        hospital\w* | diagnos\w* | cancer | tumou?r | coma | dementia | alzheimer\w* | parkinson\w* | strokes?
      | heart\s+attack | surger(?:y|ies) | illness\w* | terminally\s+ill | incapacitat\w* | pregnan\w* | injur\w*
      | (?:\w+'s|his|her|their)\s+health | health\s+(?:issues?|problems?|scare|condition|emergency|crisis)
      | medical\s+(?:emergency|condition|leave) | tests?\s+positive | life\s+support | overdos\w*
    )\b""", re.I | re.X),
}

# The slugs found on such markets among the 500 busiest events of 31.12.2026.
TAGS = {
    "military": FORCE, "military-action": FORCE, "military-strikes": FORCE,
    "diplomacy-ceasefire": FORCE, "ukraine-map": FORCE, "mexico-cartel-war": FORCE,
}


def by_words(text: str) -> frozenset[str]:
    """What the words of a question or of a headline are about."""
    text = _OTHER_SENSE.sub(" ", text.replace("’", "'"))
    return frozenset(kind for kind, words in WORDS.items() if words.search(text))


def by_tags(tags: list[dict]) -> frozenset[str]:
    """The same from the answer of GET /markets/{id}/tags."""
    return frozenset(TAGS[t["slug"]] for t in tags if t["slug"] in TAGS)
