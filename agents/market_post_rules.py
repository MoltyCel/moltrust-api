"""What the daily market post of moltguard_v1 may not say (ops MOLTGUARD-POST-REGEL-1229).

Until 29.12.2026 a model wrote the post. It named a running market, offered
"Sybil activity" and "coordinated repositioning" as causes, told the reader what
to monitor and closed with a MolTrust product. Lars 29.12.2026, three rules:

  1. A post that names a running market says nothing about possible manipulation,
     collusion or wash trading, and mentions no trader or group of traders.
     Figures over several markets without a name, and texts about a method, may.
  2. No advice to people who trade: what to watch, check, buy or avoid.
  3. No MolTrust product in a post that describes a suspicion against a named
     third party.

A denial counts like the claim: "neither screams manipulation yet" puts the word
next to the market all the same. The market's own question is taken out before the
search, because a market may ask about fraud or name a trader.

One more for every post about a named market (ops TAGESPOST-SENSIBLE-MAERKTE-0101,
Lars 31.12.2026, for all markets since ops MARKET-POST-MINDESTGEHALT-0101, Lars 01.01.2027):

  4. No question to the readers, above all not what moved the price.

One for a market about war, attacks, deaths or a person's health
(agents/sensitive_markets.py):

  5. No hint that a cause is open, that the situation is unclear or that the data
     does not show who traded.

And one on the unit, for every post (ops FIX-TAGESPOST-VOLUMEN-DOLLAR-0101):

  6. No volume with a dollar sign. Polymarket counts volume in shares, and a share
     costs its price: on 01.01.2027 a market had 2,703,180 shares in 24 hours, for
     671,030 USDC. An amount of money is size times price of each trade, in USDC.

What this cannot see: a suspicion in words that are not listed here, and a named
third party that is neither a market, an address nor a handle. Lars reads for that.
"""
from __future__ import annotations

import re

REFUSED = "market_post_rule"

SUSPICION = re.compile(r"""\b(?:
    manipulat\w* | collu(?:de|des|ded|ding|sion|sive)\b | cartel\w* | coordinat\w* | concerted
  | wash[\s-]?trad\w* | sybils? | spoof\w* | rigged | rigging | insiders? | front[\s-]?run\w*
  | pump(?:[\s-]and[\s-]dump|ed|ing)? | fraud\w* | scam\w* | suspicious\w* | suspect\w* | suspicion
  | (?:fake|false|artificial|fabricated|phantom)\s+(?:\w+\s+)?(?:volume|liquidity|trades?|trading|demand|orders?)
  | artificially | inflat(?:e|es|ed|ing)\s+(?:\w+\s+)?(?:volume|liquidity|odds|prices?)
  | (?:multiple|several|many|\d+)\s+(?:wallets|accounts)
  | (?:one|single|same)\s+(?:actor|entity|operator|owner)
)\b""", re.I | re.X)

TRADERS = re.compile(r"""\b(?:
    traders? | wallets? | whales? | bettors? | speculators? | investors? | market[\s-]makers?
  | (?:hedge\s+)?funds? | (?:large|big|major)\s+(?:holders?|players?|accounts?|buyers?|sellers?)
  | buyers? | sellers? | (?:one|single|same)\s+(?:actor|entity|operator|account)
  | 0x[0-9a-f]{4,}
)\b""", re.I | re.X)

_ACT = (r"(?:watch|monitor|track|check|verify|review|investigate|scrutini[sz]e|examine|avoid|buy|sell|short"
        r"|hold|hedge|bet|exit|enter|wait|consider|follow|reduce|de-?risk|diversify|beware|look\s+out"
        r"|stay\s+(?:away|out|clear)|steer\s+clear|keep\s+an?\s+(?:close\s+)?eye|be\s+(?:careful|cautious|wary)"
        r"|take\s+profits?|treat|demand)")
ADVICE = re.compile(rf"""
    (?:^|(?<=[.!?:;\n]))[\s\W_]*                      # an order at the start of a sentence or a bullet
      (?:(?:please|always|never|now|do\s+not|don't|(?:\w+\s+)?traders?[,:]?)\s+)?{_ACT}\b(?!-)
  | \b(?:should|must|ought\s+to|needs?\s+to|have\s+to|has\s+to|want\s+to|better|time\s+to|wise\s+to
        |recommend(?:ed)?(?:\s+to)?|advise[ds]?(?:\s+\w+)?\s+to|flags?\s+to|signs?\s+to|signals?\s+to|things?\s+to
        |what\s+to|worth)\s+(?:not\s+|be\s+|also\s+)*(?:{_ACT}|watching|monitoring|tracking|checking|buying
        |selling|avoiding|holding|shorting|hedging|watched|monitored|checked|avoided|verified)\b
  | \bdeserves?\s+(?:\w+\s+)?(?:scrutiny|attention|caution|a\s+look)\b
  | \bred\s+flags?\b
""", re.I | re.X)

PRODUCT = re.compile(r"\b(?:moltrust|moltguard|molcheck|moltproof|trustscout|sybil\s+shield)\w*", re.I)

ASKS = re.compile(r"""
    \? | \b(?:if\s+(?:you|anyone|anybody|somebody|someone)\s+(?:know|have|has|knows)
      | (?:please|kindly)\s+(?:post|share|tell|reply|comment|send|add)
      | (?:tell|let)\s+(?:me|us)
      | (?:post|share|drop|reply|comment)\s+(?:(?:it|them|your\s+\w+)\s+)?(?:here|below)
      | (?:your|any)\s+(?:views?|take|thoughts|theory|theories|explanations?|ideas?)
      | what\s+(?:has\s+|have\s+)?(?:moved|caused|drove|driven|triggered|explains)
      | (?:does|can|did)\s+(?:anyone|anybody|somebody|someone))\b
""", re.I | re.X)

OPEN_CAUSE = re.compile(r"""\b(?:
    unclear | unexplained | unknown | unresolved | uncertain\w* | mysterious\w* | puzzl\w* | speculat\w* | rumou?r\w*
  | (?:not|never|cannot|(?:does|do|did|is|are|was|were|has|have|can)n't)\s+(?:\w+\s+){0,2}
      (?:known|clear|confirmed|explain\w*|show\w*|name\w*|say|tell|reveal\w*|identif\w*|account)
  | (?:no|without)\s+(?:\w+\s+){0,2}(?:explanations?|reasons?|causes?|sources?|triggers?|catalysts?|news)
  | nobody\s+knows | remains?\s+(?:open|to\s+be\s+seen) | (?:cause|reason|question)\s+(?:is\s+|stays\s+)?open
  | explains?\s+(?:only\s+)?(?:\d|part|some) | moved\s+the\s+rest
)\b""", re.I | re.X)

# Within one sentence; a point between digits does not end it.
_SAME = r"(?:[^.!?\n]|\.(?=\d))*?"
SHARES_AS_MONEY = re.compile(rf"""
    \b(?:volume|traded|averaged|changed\s+hands|turnover){_SAME}\$\s?\d[\d,.]*
  | \$\s?\d[\d,.]*[KMB]?\b{_SAME}\b(?:volume|traded|changed\s+hands|shares)\b
""", re.I | re.X)

# A running market named in the text itself, for a caller that says there is none.
_NAMED_MARKET = re.compile(r"""
    polymarket\.com/(?:markets?|event)/[\w-]+
  | \bmarkets?\s+["“][^"”]+["”] | ["“][^"”]+["”]\s+markets?\b
  | ["“][^"”]+\?["”]
""", re.I | re.X)
_NAMED_PARTY = re.compile(r"\b0x[0-9a-f]{4,}|(?<![\w@])@\w{2,}", re.I)


def problems(title: str, body: str, market: str | None, sensitive: bool = False) -> list[str]:
    """Every rule the post breaks. `market` is the question of the market it is
    about, None for a post about several markets or about a method. `sensitive`
    adds the rule for a market of agents/sensitive_markets.py."""
    text = f"{title}\n\n{body}"
    named_market = bool(market) or bool(_NAMED_MARKET.search(text))
    named_party = named_market or bool(_NAMED_PARTY.search(text))
    if market:
        text = text.replace(market, " ")
    suspicion, traders = SUSPICION.search(text), TRADERS.search(text)
    advice, product = ADVICE.search(text), PRODUCT.search(text)
    out = []
    if named_market and suspicion:
        out.append(f"rule 1: a named market next to “{suspicion[0]}”")
    if named_market and traders:
        out.append(f"rule 1: a named market and its traders, “{traders[0]}”")
    if advice:
        out.append(f"rule 2: advice to people who trade, “{' '.join(advice[0].split())}”")
    if named_party and suspicion and product:
        out.append(f"rule 3: “{product[0]}” in a post with a suspicion against a named party, “{suspicion[0]}”")
    money = SHARES_AS_MONEY.search(text)
    if money:
        out.append(f"rule 6: a volume in shares with a dollar sign, “{' '.join(money[0].split())}”")
    asks = ASKS.search(text) if market else None
    if asks:
        out.append(f"rule 4: a question to the readers, “{asks[0]}”")
    if sensitive:
        open_cause = OPEN_CAUSE.search(text)
        if open_cause:
            out.append(f"rule 5: an open cause next to a sensitive market, “{open_cause[0]}”")
    return out
