# The card of one mail: verdict, wording, bullet points

The mail agent writes no replies. For a mail that may need one it sends Lars a
card (ops MAIL-AGENT-KARTE-1230, order by Lars of 30.12.2026; the verdict came
with MAIL-AGENT-URTEIL-1228). A reply text is written in the chat when Lars
asks for one.

The verdict is implemented in `agents/mail_urteil.py`, the card and the guard
in `agents/mail_karte.py`. Each rule has a case that triggers it and one that
does not in `tests/test_mail_urteil_1228.py` and `tests/test_mail_karte_1230.py`;
nine rebuilt mails run through the whole agent in
`tests/test_mail_neun_faelle_1230.py`.

## What stands on the card, in this order

1. Sender, mailbox and UID; subject, priority and category.
2. The verdict with one sentence of reason.
3. The result of the thread check.
4. The mail word for word. A long one runs on in further messages. After 20
   messages the card says how many characters are missing and where they are.
5. What follows from the verdict: bullet points and decisions, or checks.

The buttons stand under the last message: "an Chat", "Ändern", "Verwerfen",
"Später", "Falsch eingeordnet". No card can be sent as a reply.

The content of our own web forms is not shown; it stays in the mailbox
(FIX-FORMULAR-KOPIEN-1223). The wording of a mail is stored while its card is
open, at most 30 days.

## The four values

| Value | Meaning | On the card |
|---|---|---|
| `antworten` | the sender needs something that only a reply gives | three to five bullet points, and apart from them what Lars decides |
| `nicht antworten` | thanks, agreement, scheduling, an offer nobody asked for | the reason |
| `erst prüfen` | a reply would rest on something nobody has confirmed | what is checked, where, and who does it |
| `nur zur Kenntnis` | information without a request | the reason |

When the model does not answer, or its answer cannot be read, the value is
`erst prüfen`.

A change Lars orders with "Ändern" is his decision to answer. It leads to new
bullet points whatever the verdict was. What he orders counts as his own word;
a point that adds a figure or another kind of commitment does not.

## (a) List mail

For W3C, IETF, ITU and OpenID groups the value is `antworten` only when Lars is
asked himself, or when a normative, charter or scope point of a group document
is open and the mail brings new content on it. Agreement, thanks and scheduling
give `nicht antworten`. An offer of joint work is not a question.

The model has to name the sentence. A sentence that does not stand in the mail,
or that is an offer or a proposal for a meeting, does not count.

## (b) Bullet points and their guard

Bullet points are German and say what a reply contains. None of them commits
Lars to anything new: joint work, a date, a talk, an amount, a fix, a credit by
name, a deadline. Such a point is taken out and stands under "Du entscheidest".
A refusal ("kein Gespräch anbieten") commits nobody and stays.

None of them asks the sender for something we produce or look up ourselves:
compiler output, ids, records of our registry, our own pages. Such a point
stands under "Nicht fragen, selbst nachsehen". Any other question needs a
reason why only the sender knows the answer.

When fewer than three points are left, the model is asked once more with the
findings. When that falls short as well, the card shows no points and the value
becomes `erst prüfen`.

## (c) Earlier commitments

Commitments Lars made in the thread are read from the sent folder and named on
the card with their date. An offer that contradicts or changes one of them is
named beside it.

## (d) No meetings

No bullet point proposes a talk, call, meeting or date for one. "In writing,
not in calls" is allowed.

## (e) Claims about MolTrust

What the sender states about us (a campaign, a programme, a promise, an earlier
agreement) is looked up in our published pages and in what Lars wrote in the
thread. A claim without evidence gives `erst prüfen` and stands on the card
marked "unbelegt". A question whether something exists is no claim.

On list mail that is not answered anyway the value stays `nicht antworten`.

## (f) Our own test mails

A mail from one of our own addresses, or with the name of one of our jobs in
the subject, is filed as `intern`. It appears in the digest and never as a
customer card. From a foreign address the job has to exist in the master order,
and the mail must not be a reply: an order number can look like a job name, and
an answer to our mail carries our subject. A mail with a failed sender
authentication is never treated as our own.

## (g) Checks, and what the sender says about himself

`erst prüfen` names what is checked, where it can be read or reproduced, and
who does it: the mail agent (reading only), a worker through a job, or the
chat. What the sender says about himself (role, employer, mandate) counts as
unproven until then and is marked "unbelegt".

## (h) Reports and their acknowledgement

A report of a security flaw or of a defect in our software, documentation or
examples is always `erst prüfen`, and a worker reproduces it first.

The card of such a report may carry the one finished text there is: the
acknowledgement of receipt from `config/mail_eingangsbestaetigung.json`. It
thanks for the report and says that it arrived and when. It says nothing about a fix, a severity,
an amount, a credit or a date. Lars releases the wording once; the file then
names his comment and the hash of the texts (released on 30.12.2026). After any
later change to a text the card shows no text and says why. Nothing sends it.

## What watches it

`docs/invariants/c-mail-karte-mit-urteil.yaml` runs
`agents/mail_agent.py --pruefe-urteil` every hour: it renders each open card,
reads it back, and runs the guard over the stored points and over its own
probes. `docs/invariants/c-mail-vorlagen-kommen-an.yaml` reports when no card
reaches Lars or when the guard leaves no point standing for a week.
