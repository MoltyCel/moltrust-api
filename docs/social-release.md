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
