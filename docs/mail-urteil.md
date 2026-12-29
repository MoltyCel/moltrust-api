# Verdict before a reply draft

The mail agent decides whether a mail is answered before it drafts anything
(ops MAIL-AGENT-URTEIL-1228, order by Lars of 28.12.2026). The rules below are
implemented in `agents/mail_urteil.py`. Each rule has a case that triggers it
and one that does not in `tests/test_mail_urteil_1228.py`.

## The four values

| Value | Meaning | Draft on the card |
|---|---|---|
| `antworten` | the sender needs something that only a reply gives | yes |
| `nicht antworten` | thanks, agreement, scheduling, an offer nobody asked for | no |
| `erst prüfen` | a reply would rest on something nobody has confirmed | no |
| `nur zur Kenntnis` | information without a request | no |

The card names the value and one sentence of reason. When the model does not
answer, or its answer cannot be read, the value is `erst prüfen`.

A change Lars orders with "Ändern" is his decision to answer. It leads to a
draft whatever the verdict was. Rules (b) and (d) still apply to it; his order
counts as his own words.

## (a) List mail

For W3C, IETF, ITU and OpenID groups the value is `antworten` only when Lars is
asked himself, or when a normative, charter or scope point of a group document
is open and the mail brings new content on it. Agreement, thanks and scheduling
give `nicht antworten`. An offer of joint work is not a question.

The model has to name the sentence. A sentence that does not stand in the mail,
or that is an offer or a proposal for a meeting, does not count.

## (b) Commitments

A sentence that binds Lars stays in the draft only when he wrote the same
before in the same thread: a promise, a date, joint work, something in return,
a test run, a payment, a meeting. Every other one is taken out and stands on
the card under "Entscheidung Lars". Evidence comes from the sent folder. Text
quoted in the sender's mail is no evidence.

An announcement without a date ("I will come back to you") is not taken out:
rule (u) of the scan blocks it, and the draft is written again.

When nothing of substance is left, there is no draft and the value becomes
`erst prüfen`.

## (c) Earlier commitments

Commitments Lars made in the thread are read from the sent folder and named on
the card with their date. An offer that contradicts or changes one of them is
named beside it.

## (d) No meetings

A draft offers no talk, call, meeting or date for one. Such a sentence is taken
out even when Lars mentioned a meeting before. "In writing, not in calls" is
allowed.

## (e) Claims about MolTrust

What the sender states about us (a campaign, a programme, a promise, an earlier
agreement) is looked up in our published pages and in what Lars wrote in the
thread. A claim without evidence gives `erst prüfen`, so no draft can repeat
it. A question whether something exists is no claim.

On list mail that is not answered anyway the value stays `nicht antworten`, and
the card still names the claim.

## (f) Our own test mails

A mail from one of our own addresses, or with the name of one of our jobs in
the subject, is filed as `intern`. It appears in the digest and never as a
customer card. From a foreign address the job has to exist in the master order,
and the mail must not be a reply: an order number can look like a job name, and
an answer to our mail carries our subject. A mail with a failed sender
authentication is never treated as our own.

## What watches it

`docs/invariants/c-mail-karte-mit-urteil.yaml` runs
`agents/mail_agent.py --pruefe-urteil` every hour. It fails when a card of the
category Standards, Partner or Kunde/Anfrage has no verdict line, when a draft
stands beside a verdict against one, and when a draft offers a meeting.
