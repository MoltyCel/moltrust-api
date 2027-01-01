# Social posts wait for Lars

Decision Lars, 26.12.2026 (ops SOCIAL-FREIGABE-1226): „kein automatisches Posten
ohne meine Zustimmung“. No program and no session publishes a post, a reply or an
article in a social channel without his release of that very text. This ends the
standing permission of 08.10.2026 for the digest, the syndication, the weekly
proof and the Ambassador.

## The way of a post

1. A program drafts a text and calls `social_drafts.offer()`. The draft is filed
   in `data/social_drafts/<number>.json`, with its image beside it.
2. Lars gets it on Telegram: channel, full text, image, and a line to copy:
   `BEITRAG-3F9A0C71DE FREI`. With `WEG` instead of `FREI` the draft is dropped.
3. `agents/reply_radar.py --consume` runs every five minutes, reads his answer
   and calls `social_drafts.run()`, which posts the draft and reports the link.
4. Without an answer the draft is void after seven days. A decided or void draft
   is deleted after 60 days.

LinkedIn drafts, Moltbook replies from `agents/moltbook_drafts.py` and X replies
keep their buttons. A button carries a mark of the text above it, so a button
under an old version posts nothing.

## What a daily post needs before Lars sees it

`agents/moltbook_poster.py` and `agents/moltguard.py` go through
`post_evidence.offer()` (ops TAGESPOST-QUALITAET-1227). Each sentence names the
facts it rests on. The draft is refused, and the log says why, when

- a sentence has a number, a content word or a negation its facts do not have,
- a sentence about MolTrust cites no fact about MolTrust,
- a fact does not hold right now: the code or the live route is missing, the quote
  is not at its source, the market reads differently on a second look,
- `agents/voice_gate.py` finds something,
- it has no subject: no sentence rests on an event of the last seven days whose day
  the text names, or on a measurement or finding of our own whose id it names,
- more than half of the words of the title stand in the first sentence,
- a paragraph uses a source without naming it, or a position of our own is not
  written as one or stands next to somebody else's source.

The last three came with ops TAGESPOST-MINDESTGEHALT-1231 (Lars 31.12.2026). Lars
reads behind each source which sentences rest on it.

The facts of the MolTrust post stand in `config/post_facts.json`. A new one about
MolTrust needs its place in the code and a live route or answer, one with a `quote`
needs the `name` of its source in its text. Three kinds of entry need more:

- an event: `"event": {"date": "2026-12-30", "quote": "…"}` next to `quote`. The
  event quote contains the date and stands on the same page, the text says
  "30 December 2026",
- a finding: `"finding": {"id": "…", "path": "docs/…", "says": "…"}` with
  `"ours": true`. The file in this repo contains the id and the words in `says`,
- a position: `"position": "who decided it, when and where"` with `"ours": true`, no
  other source, and a text that says "we think" or "our view".

A topic gets its turn only when it has an event of the last seven days or a finding
that no draft has used yet. Without one there is no post that day: the log says
`reason no_subject`, Lars gets a message (`tagespost-ohne-gegenstand`), and the
watchdog does not count the day as an outage. For the market post the reading alone
is no subject (Lars 01.01.2027, ops MARKET-POST-MINDESTGEHALT-0101). It needs one of two:

- a report of the last seven days on the topic, found by `agents/event_report.py`. The
  headline names every name of the question and more than two thirds of its words,
- a value from a second source: for a question on the price of a coin the spot price
  at Coinbase (`agents/spot_price.py`).

With neither there is no post that day, also not about another market: the log says
`reason no_report_on_the_event`, and Lars gets a message (`tagespost-ohne-bericht`).
The market post
is written by the program from one answer of the Gamma API. Lars gets the sources
above the text. A day without a draft is normal: `Run done: no post, reason
evidence_missing`. `scripts/check_post_evidence.py` watches this (invariant
`c-daily-post-needs-evidence`, hourly).

The market post of moltguard_v1 also keeps four rules (ops
MOLTGUARD-POST-REGEL-1229, `agents/market_post_rules.py`). A draft that breaks one
is refused with `reason market_post_rule`, and the program tries the next market:

1. Next to a named running market there is no word about manipulation, collusion or
   wash trading, not even a denial, and no mention of its traders. The post does not
   say either that our scan flagged the market. Figures over several markets without
   a name, and texts about a method, may use these words.
2. No advice to people who trade: what to watch, check, buy or avoid.
3. No MolTrust product in a post with a suspicion against a named third party.
4. No question to the readers, above all not what moved the price (for every market
   since 01.01.2027).

A market about war, attacks, deaths or a person's health gets a post of its own
kind (Lars 31.12.2026, ops TAGESPOST-SENSIBLE-MAERKTE-0101). It belongs to the group
when its question uses one of the words or it has one of the Polymarket tags in
`agents/sensitive_markets.py`. For these markets one more rule holds, and only a
report counts:

5. No hint that a cause is open, that the situation is unclear or that the data does
   not show who traded.

The headline names every party and the same kind of event. The post cites publisher,
date and headline. A market whose tags cannot be read is skipped.

The rules read words. A suspicion in other words, or a third party named only by its
plain name, passes them.

A sentence that rearranges the words of a true fact into a false one passes the
check. That is what Lars reads for.

## What stops a post

The number is a digest of channels, texts, title, target, image and time. It is
computed again right before the post. Nothing goes out when

- there is no answer, or it does not read exactly like the line above,
- the answer names another draft, or the draft was changed after Lars saw it,
- the answer did not come from Lars in his chat, or came after seven days,
- the draft file or the image cannot be read,
- a run died while sending. It is reported and never repeated.

Below that, every function that writes to a channel asks
`social_release.refusal(channel, text)` before its request. It answers yes only
inside `social_release.released()`, for that channel and that text.
`scripts/check_social_release.py` finds a writer that does not ask, and a program
that opens a release for itself (invariant `c-social-post-needs-release`, hourly).

## Adding a writer

Draft with `social_drafts.offer()`, add a publisher to `social_drafts.PUBLISHERS`
if the channel is new, and ask `refusal()` in the function that sends. Upvotes on
Moltbook publish no text and are not covered. dev.to and GitHub Discussions have
no publisher: `scripts/devto_publish.sh --draft` uploads unpublished.

## What „gepostet“ means on Moltbook

Moltbook gives a new post an id and hides it until a challenge is answered.
`app/social_drafts.py` therefore reads the post without a key
(`lib/moltbook_visible.py`) and reports it as posted only when its
`verification_status` is `verified` and it is neither deleted nor marked as
spam. Otherwise Lars reads why, with the link, and there is no second attempt.
