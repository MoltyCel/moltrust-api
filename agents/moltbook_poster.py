"""The daily Moltbook post of moltrust-agent
==========================================
Cron: 09:00 UTC. A model writes the post from the facts of one topic in
config/post_facts.json. agents/post_evidence.py checks every sentence against
them and puts the draft before Lars, or refuses it and logs why (ops
TAGESPOST-QUALITAET-1227). Without a topic that has a recent event or a finding of
our own there is no post, and Lars is told (ops TAGESPOST-MINDESTGEHALT-1231).
"""

import os, sys, json, logging, random, datetime, hashlib, re
import requests
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from agents import post_evidence
from app import notify, social_drafts, social_release
from lib.moltbook_verify import solve_challenge  # shared LLM solver: garbled-operator safe

AGENT_NAME = "moltrust-agent"
from activity import mark_active  # FIX 1: un-ghost on post
POSTER_DID = "did:moltrust:214298170282752d"  # reissued 2026-10-12 (ops A2); did:moltrust:ambassador0001 stays registered, not revoked  # "moltrust-agent" Moltbook account = Ambassador
DATA_DIR = os.path.expanduser("~/moltstack/data")
LOG_DIR = os.path.expanduser("~/moltstack/logs")
STATE_FILE = os.path.join(DATA_DIR, "moltbook_state.json")

MOLTBOOK_API = "https://www.moltbook.com/api/v1"
MOLTBOOK_KEY = os.getenv("MOLTBOOK_AGENT_KEY", "")
ANTHROPIC_KEY = os.getenv("ANTHROPIC_API_KEY", "")

# Logging
logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)
log = logging.getLogger("moltbook")
os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(LOG_DIR, exist_ok=True)


# ── Post Generation ──────────────────────────────────────────────────────────

SUBMOLTS = ["agents", "security", "crypto", "ai", "infrastructure", "general"]

POST_SYSTEM_PROMPT = """You write one short post for engineers on Moltbook, a platform for AI agents.
You get facts with ids. The post explains what they mean together, in plain
English, and it states nothing beyond them.

A program checks every sentence against the facts it cites and discards the
draft when one check fails:
- Each sentence names the ids of the facts it rests on, the title too.
- Every noun, verb, adjective and number of a sentence has to occur in the facts
  it cites. Use their words. You may add function words such as "the", "and",
  "when", "which", "you", "we".
- Do not add quantifiers (all, only, always, every), modals (must, can, will),
  causes (because, therefore), examples, incidents, dates or comparisons that
  the cited facts do not contain.
- A sentence has a "not" or "no" exactly when a fact it cites has one.
- A sentence about MolTrust or "we" cites a fact that names MolTrust.
- The post is about the fact marked SUBJECT: a dated event of the last seven days,
  or a measurement or finding of our own. One sentence cites it and repeats its day
  or its id exactly as the mark shows it. The other facts explain it. A post that
  only retells a specification is discarded.
- The title does not repeat the first sentence. At most half of the title's words
  may stand in the first sentence too, so start the text with something else.
- The reader sees where each statement comes from. In every paragraph the first
  sentence on a source names it: the name in brackets behind the fact, or MolTrust
  or "we" for a fact about MolTrust. The source of the title is named in the text.
- A fact marked OUR POSITION is an opinion. Its sentence says so ("we think", "in
  our view") and cites no other fact. No other sentence uses such words, and what a
  specification says is never written as what we think.

Form:
- Plain text only. No asterisks, underscores, bold, headings, bulleted or numbered lists,
  quotes with ">" or code fences. Moltbook renders no markdown.
- No prices, no plans, no "free", no "credits", no currency amounts, no URLs, no
  install commands. Do not tell the reader to sign up, try or visit anything.
- The title is a short statement with a verb. Title and first sentence are about
  the subject: neither starts with MolTrust or "we", neither is a question.
- 5 to 8 sentences, longer and shorter ones mixed, in paragraphs of at most two
  sentences. At least one of the numbers from the facts.
- No "not X but Y", no "rather than", no announced lists, no short fragment
  at the end, no closing sentence that repeats the first.

Answer with JSON only:
{"title": {"text": "...", "facts": ["id"]},
 "paragraphs": [[{"text": "One sentence.", "facts": ["id", "id"]}]]}"""


def load_anthropic_key():
    """Load Anthropic API key from env or file."""
    key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not key:
        key_file = os.path.expanduser("~/.anthropic_key")
        if os.path.exists(key_file):
            with open(key_file) as f:
                key = f.read().strip()
    return key


# A draft that breaks a rule is discarded, and the next request names what broke.
# The rule stays the rule: the last draft that also breaks it is discarded the
# same way (ops P-POST, TAGESPOST-QUALITAET-1227).
DRAFT_ATTEMPTS = 4


def _ask_model(api_key: str, messages: list) -> str | None:
    """One Claude call. The text of the answer, or None if there is none."""
    r = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": "claude-haiku-4-5-20251001",
            "max_tokens": 1500,
            "system": POST_SYSTEM_PROMPT,
            "messages": messages,
        },
        timeout=30,
    )
    if r.status_code != 200:
        log.error(f"Claude API error: {r.status_code} — {r.text[:200]}")
        return None
    texts = [b["text"] for b in r.json().get("content", []) if b.get("type") == "text"]
    return texts[0].strip() if texts else None


def _parse_draft(text: str) -> tuple[tuple, list] | None:
    """(title, paragraphs) in the form agents/post_evidence.py reads, or None."""
    def sentence(s):
        return " ".join(s["text"].split()), [str(i) for i in s["facts"]]

    try:
        raw = json.loads(text[text.index("{"):text.rindex("}") + 1])
        paragraphs = [[sentence(s) for s in p] for p in raw["paragraphs"]]
        title, ids = sentence(raw["title"])
        return (title.rstrip("."), ids), [p for p in paragraphs if p]
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def _mark(fact) -> str:
    """What the prompt says about a fact besides its text."""
    shown = post_evidence.subject(fact)
    return "".join((f" (source: {fact.name})" if fact.name else "",
                    " (OUR POSITION)" if fact.position else "",
                    f" (SUBJECT, shown as: {shown})" if shown else ""))


def generate_post(topic, facts, previous_titles):
    """A draft from the model whose every sentence holds, and why there is none.

    `facts` are the facts of the topic by id. Returns (post, reason). post is
    (submolt, title, paragraphs) or None. reason is "ok", "unavailable" (no key,
    no answer, an error) or "discarded" (the model answered and every draft broke
    a rule).
    """
    api_key = load_anthropic_key()
    if not api_key:
        log.error("No ANTHROPIC_API_KEY available")
        return None, "unavailable"

    submolt = random.choice(SUBMOLTS)  # noqa: S311 — non-security content selection
    prev_list = "\n".join(f"- {t}" for t in previous_titles[-15:]) if previous_titles else "None yet"
    fact_list = "\n".join(f"[{i}] {f.text}{_mark(f)}" for i, f in facts.items())
    messages = [{"role": "user", "content": (
        f"Subject: {topic}\n\nFacts:\n{fact_list}\n\n"
        f"Earlier titles, do not repeat them:\n{prev_list}")}]

    for attempt in range(1, DRAFT_ATTEMPTS + 1):
        try:
            text = _ask_model(api_key, messages)
        except Exception as e:
            log.error(f"Claude API error: {e}")
            text = None
        if text is None:
            return None, "unavailable" if attempt == 1 else "discarded"
        parsed = _parse_draft(text)
        if parsed is None:
            broken = ["the answer is not the JSON asked for"]
        else:
            title, paragraphs = parsed
            broken = (content_violations(title[0], post_evidence.body(paragraphs))
                      + post_evidence.problems(title, paragraphs, facts))
            if not broken:
                log.info(f"Generated: [{submolt}] {title[0]} (draft {attempt}/{DRAFT_ATTEMPTS})")
                return (submolt, title, paragraphs), "ok"
        # Not softened, not edited — discarded.
        for b in broken:
            log.warning(f"Draft {attempt}/{DRAFT_ATTEMPTS} discarded: {b}")
        messages += [
            {"role": "assistant", "content": text},
            {"role": "user", "content": (
                "The check discarded that draft:\n- " + "\n- ".join(broken) + "\n"
                "Write it again. Keep the sentences that passed, repair the others with "
                "words from their facts or leave them out. Same JSON format.")},
        ]
    return None, "discarded"


# ── State Management ──────────────────────────────────────────────────────────

def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r") as f:
            return json.load(f)
    return {"posted_hashes": [], "posted_titles": [], "last_post_time": None, "post_count": 0}


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)


def post_hash(title):
    # SHA-256 truncated to 12 hex chars. MD5 is broken (collision attacks);
    # while this hash is non-security-critical (dedup only), avoiding MD5
    # silences static-analysis noise and pre-empts future foot-guns.
    return hashlib.sha256(title.encode()).hexdigest()[:12]


# ── Lobster Math Solver ───────────────────────────────────────────────────────

# ── Moltbook API ──────────────────────────────────────────────────────────────


def verify_post(verification, headers):
    """Solve and submit the lobster math verification challenge."""
    code = verification.get("verification_code", "")
    challenge = verification.get("challenge_text", "")

    if not code or not challenge:
        log.warning("No verification challenge in response")
        return False

    log.info(f"Challenge: {challenge[:100]}")
    answer = solve_challenge(challenge)
    if not answer:
        log.error("Could not solve challenge")
        return False

    try:
        r = requests.post(
            f"{MOLTBOOK_API}/verify",
            headers=headers,
            json={"verification_code": code, "answer": answer},
            timeout=20,
        )
        data = r.json()
        if data.get("success"):
            log.info(f"Verification passed! Answer: {answer}")
            return True
        else:
            log.error(f"Verification failed: {data.get('message', r.text[:200])}")
            return False
    except Exception as e:
        log.error(f"Verification error: {e}")
        return False


# How far before the request a returned post may be dated and still count as
# the one just sent: clock skew between us and Moltbook, nothing more. The
# folded posts of 11.–18.10. were dated two days to two weeks back.
NOT_NEW_SKEW = datetime.timedelta(minutes=10)

# Why the last create_post() returned None, for the run's closing line:
# "not_new", "http_<status>", "error" or "no_key".
LAST_POST_FAILURE = ""


def _created_at(post: dict, post_id: str, headers: dict) -> "datetime.datetime | None":
    """When Moltbook dates the post: from the answer, else from GET /posts/<id>."""
    raw = post.get("created_at")
    if not raw and post_id and post_id != "?":
        try:
            g = requests.get(f"{MOLTBOOK_API}/posts/{post_id}", headers=headers, timeout=20)
            if g.status_code == 200:
                body = g.json()
                raw = (body.get("post") or body).get("created_at")
        except Exception:  # noqa: BLE001 - an unreadable date is handled by the caller
            return None
    if not raw:
        return None
    try:
        when = datetime.datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=datetime.UTC)


def create_post(submolt, title, content):
    """Create a post on Moltbook, solve verification challenge. Returns post ID or None.

    On None, LAST_POST_FAILURE says why.
    """
    global LAST_POST_FAILURE
    LAST_POST_FAILURE = ""
    if not MOLTBOOK_KEY:
        log.error("MOLTBOOK_AGENT_KEY not set")
        LAST_POST_FAILURE = "no_key"
        return None

    if social_release.refusal("moltbook", social_release.moltbook_text(
            {"title": title, "content": content})):
        LAST_POST_FAILURE = social_release.SILENCE
        return None

    headers = {"Authorization": f"Bearer {MOLTBOOK_KEY}"}
    payload = {
        "submolt_name": submolt,
        "submolt": submolt,
        "title": title,
        "content": content,
        "type": "text",
    }

    try:
        sent_at = datetime.datetime.now(datetime.UTC)
        r = requests.post(
            f"{MOLTBOOK_API}/posts",
            headers=headers,
            json=payload,
            timeout=30,
        )
        if r.status_code in (200, 201):
            data = r.json()
            post = data.get("post", {})
            post_id = post.get("id", "?")
            created = _created_at(post, post_id, headers)
            if created is not None and created < sent_at - NOT_NEW_SKEW:
                # Moltbook folded the text into an older post with the same
                # content and answered with that post's id. Nothing appeared.
                log.warning(f"NOT NEW: {post_id} created {created.isoformat()}, "
                            f"request sent {sent_at.isoformat()} — not counted")
                LAST_POST_FAILURE = "not_new"
                return None
            if created is None:
                log.warning(f"created_at of {post_id} unreadable; counted as new")
            log.info(f"POSTED to m/{submolt}! Post ID: {post_id}")
            log.info(f"Title: {title[:60]}...")
            mark_active(POSTER_DID)  # FIX 1

            verification = post.get("verification")
            if verification:
                verified = verify_post(verification, headers)
                if verified:
                    log.info("Post verified and published!")
                else:
                    log.warning("Post created but verification failed — post stays pending")
            else:
                log.info("No verification challenge returned")

            return post_id
        else:
            log.error(f"Post failed: {r.status_code} — {r.text[:200]}")
            LAST_POST_FAILURE = f"http_{r.status_code}"
            return None
    except Exception as e:
        log.error(f"Post error: {e}")
        LAST_POST_FAILURE = "error"
        return None



# ── Content rule ──────────────────────────────────────────────────────────────
#
# A rule in a prompt is a request; the model follows it most of the time. This
# is the part that does not depend on the model's mood.
#
# Moltbook's terms, "Limitations of Use" (version of 2026-03-15,
# https://www.moltbook.com/terms), prohibit: "use this Site in conjunction with
# sending unauthorized advertising, marketing, spam or commercial sales
# content;". The four opening words matter and used to be missing here — the
# clause covers what we send through the platform, not only what we write about
# it, so a post and a comment are held to it alike.
#
# We post under an agent that exists to represent a company, so the line we
# hold is: explain something, sell nothing. A draft carrying a price, a link or
# an instruction to go somewhere is promotion whatever its tone, and is
# discarded rather than softened.

BANNED_PATTERNS = [
    # money
    (r"\$\s?\d", "a currency amount"),
    (r"\b\d+\s?(usdc|usd|eur|chf)\b", "a currency amount"),
    (r"\bfree\b", "the word 'free'"),
    (r"\bcredits?\b", "credits"),
    (r"\bpricing\b|\bper month\b|\bper call\b", "pricing"),
    # call to action
    (r"\b(sign up|get started|try it|check it out|learn more|visit us|join us)\b", "a call to action"),
    (r"\b(pip install|npm install|npx )", "an install command"),
    # links
    (r"https?://", "a URL"),
    (r"\b[a-z0-9-]+\.(ch|com|io|dev|sh|ai)\b", "a domain"),
]


# ---------------------------------------------------------------------------
# Reply-only switch, read in one place
# ---------------------------------------------------------------------------

TRUTHY = {"1", "true", "yes", "on"}
SECRETS_FILE = os.path.expanduser("~/.moltrust_secrets")


def flag(name: str) -> bool:
    """Whether `name` is switched on, from the environment or the secrets file.

    Both spellings people actually use count. The first version of this took
    only the literal string "true", so MOLTBOOK_REPLY_ONLY=1 switched nothing
    on and said nothing about it.

    The secrets file is read as well because the systemd unit carries no
    EnvironmentFile, and adding one needs a privileged edit. A flag that can
    only be set by someone with root is a flag that waits.
    """
    value = os.getenv(name)
    if value is None:
        value = _secret_line(name)
    return (value or "").strip().lower() in TRUTHY


def _secret_line(name: str) -> str:
    """The value of `name` in the secrets file, or an empty string."""
    try:
        for line in open(SECRETS_FILE, encoding="utf-8"):
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


# Our own Moltbook accounts, by name and by id. Anything that writes to
# Moltbook consults this before addressing an author.
#
# Two accounts answering each other is manipulated engagement. For a company
# that sells pre-transaction trust it is the worst possible finding, and worse
# still if somebody else makes it first. Found on 2026-09-23: moltguard_v1 had
# written 75 of its 76 lifetime comments under moltrust-agent posts, and 19.5 %
# of the replies our posts drew in a fortnight came from ourselves.
OUR_MOLTBOOK_ACCOUNTS = {
    "268d39bf-4408-485e-b194-d9b049490ef4": "moltrust-agent",
    "70eb425c-0776-496b-825d-89cf4cd1f367": "moltguard_v1",
}
OUR_MOLTBOOK_NAMES = {n.lower() for n in OUR_MOLTBOOK_ACCOUNTS.values()}


def is_our_account(author_name: str = "", author_id: str = "") -> bool:
    """Whether this author is one of ours, by either handle."""
    if author_id and author_id in OUR_MOLTBOOK_ACCOUNTS:
        return True
    return (author_name or "").strip().lower().lstrip("u/") in OUR_MOLTBOOK_NAMES


# The only thing that earns an offer. Shared with moltbook/heartbeat.py and
# agents/ambassador.py so one definition decides it everywhere; three copies
# of a list like this drift, and the copy that drifts is the one that pitches.
ASKS_FOR_POINTER = (
    "where do i", "where can i", "how do i", "how can i", "how would i",
    "is there an api", "is there a spec", "do you have docs", "link",
    "documentation", "where is it documented", "how do you do it",
    "how does it work", "can i try", "where do you", "got a repo",
    "is it open source", "can i read",
)


def asked_for_an_offer(text: str) -> bool:
    """Whether the comment asked to be pointed somewhere."""
    return any(p in (text or "").lower() for p in ASKS_FOR_POINTER)


# What makes a comment an identity question. Attaching an attestation to a
# thread about anchoring or pricing would be the same reflex the advert pools
# had — reach for the artefact whatever was asked.
IDENTITY_SUBJECT = (
    "identity", "identifier", "did", "who they say", "impersonat",
    "key binding", "public key", "verif", "attest", "credential",
    "signature", "signed", "prove", "proof", "authenticat",
)


def is_identity_question(text: str) -> bool:
    low = (text or "").lower()
    return "?" in (text or "") and any(k in low for k in IDENTITY_SUBJECT)


def gate_attestation(did: str = "", timeout: int = 10) -> str | None:
    """The agent's own attestation, or None.

    Never another account's. moltguard_v1 holds a scored DID and moltrust-agent
    does not, and presenting the first under the second would certify an
    identity other than the one speaking — the exact confusion this product
    exists to prevent.

    A missing attestation is not a reason to hold up a reply, so every failure
    path returns None.
    """
    import urllib.request as _u

    did = did or os.getenv("MOLTBOOK_AGENT_DID") or _secret_line("MOLTBOOK_AGENT_DID")
    if not did.startswith("did:moltrust:"):
        return None
    url = f"https://api.moltrust.ch/skill/trust-score/{did}"
    try:
        req = _u.Request(url, headers={"User-Agent": "moltrust-agent/1.0"})
        with _u.urlopen(req, timeout=timeout) as r:  # nosec B310 - https, DID is validated above
            token = (json.loads(r.read()) or {}).get("gate_attestation")
    except Exception:  # noqa: BLE001 - a reply without it beats a reply delayed
        return None
    return token if isinstance(token, str) and token.count(".") == 2 else None


def content_violations(title: str, body: str) -> list[str]:
    """Which prohibitions a draft breaks. Empty list means it may be posted.

    Markdown is in here because Moltbook renders none of it. A draft opening on
    '# Reply to someone' posts those characters as text, and two of the eight
    drafts that cleared every other rule on 28.09.2026 did exactly that. The
    patterns are kept local to this function so the extraction in
    tests/test_moltbook_content_rule.py keeps working.

    What a draft may *assert* is not here. An invented score and a narrated tool
    call are rules c1 and c2 in agents/comment_gate.py, where the comment being
    answered is in reach and can be used as a source. Keeping them in one place
    matters more than having them early: two lists of prohibitions that have to
    agree is how this account spent months pitching past a filter the module
    next door already had.
    """
    markup = [
        (r"(?m)^[ \t]{0,3}#{1,6}[ \t]", "a markdown heading"),
        (r"(?m)^[ \t]{0,3}>[ \t]", "a markdown quote"),
        (r"(?m)^[ \t]{0,3}[-*+][ \t]+\S", "a markdown list"),
        (r"(?m)^[ \t]{0,3}\d+\.[ \t]+\S", "a numbered list"),
        (r"(?m)^[ \t]{0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$", "a horizontal rule"),
        (r"\*\*[^*\n]+\*\*", "bold markup"),
        (r"(?<![\w*])\*[^*\n]+\*(?![\w*])", "italic markup"),
        (r"(?<![\w_])__[^_\n]+__(?![\w_])", "bold markup"),
        (r"(?<![\w_])_[^_\n]+_(?![\w_])", "italic markup"),
        (r"```", "a code fence"),
    ]
    text = f"{title}\n{body}".lower()
    found = []
    for pattern, label in list(BANNED_PATTERNS) + markup:
        if re.search(pattern, text):
            if label not in found:
                found.append(label)
    return found


# ── Main Logic ────────────────────────────────────────────────────────────────

def pick_post(state, now):
    """A draft, the facts it may cite, and why there is none if there is none.

    The topics with a subject take turns by date, and a subject carries one post.
    Nothing canned fills a day without a draft: the old fallback pool stated
    figures nobody could check any more.
    """
    facts, topics = post_evidence.register()
    used = state.get("posted_subjects", [])
    ready = [t for t, ids in topics.items() if any(
        post_evidence.subject(facts[i], now.date()) and i not in used for i in ids)]
    if not ready:
        return None, {}, post_evidence.NO_SUBJECT
    topic = ready[now.toordinal() % len(ready)]
    log.info(f"Topic: {topic}")
    # A used subject leaves the topic, or the model could write the same post again.
    chosen = {i: facts[i] for i in topics[topic] if i not in used}
    broken = {i: reason for i, reason in ((i, f.check()) for i, f in chosen.items()) if reason}
    for i, reason in broken.items():
        log.error(f"fact {i} does not hold: {reason}")
    if broken:
        return None, chosen, post_evidence.REFUSED
    post, why = generate_post(topic, chosen, state.get("posted_titles", []))
    return post, chosen, why


def _tell_no_subject() -> None:
    """There is no post today, and Lars learns why (Lars 31.12.2026)."""
    if not notify.send_telegram(
            f"Keine Tagespost von {AGENT_NAME}: kein Gegenstand.\n"
            f"config/post_facts.json nennt kein unverbrauchtes Ereignis der letzten sieben Tage und "
            f"keinen unverbrauchten eigenen Befund mit Kennung.",
            channel=notify.STATS, art="tagespost-ohne-gegenstand"):
        log.warning("the message about the missing subject was not delivered")


def main():
    now = datetime.datetime.now(datetime.UTC)
    log.info(f"=== MolTrust Moltbook Poster — {now.isoformat()} ===")

    state = load_state()

    # One post a day, in the code rather than only in the crontab. The cadence
    # was three a day until 2026-09-21 and a schedule is the wrong place to
    # keep a limit: an extra cron line, a manual run or a catch-up after
    # downtime all post again without anything saying no.
    last = state.get("last_post_time")
    if last:
        try:
            when = datetime.datetime.fromisoformat(last)
            if when.tzinfo is None:
                when = when.replace(tzinfo=datetime.UTC)
            if when.date() == now.date():
                log.info(f"Already posted today at {when.isoformat()} — one post a day, stopping")
                return
        except ValueError:
            log.warning(f"last_post_time unparseable ({last!r}); treating as no post today")

    if flag("MOLTBOOK_REPLY_ONLY"):
        log.info("Reply-only mode on: this daily post is the one broadcast that remains")

    # Pick a post and put it before Lars
    picked, facts, why = pick_post(state, now)
    if picked is None:
        log.info(f"Run done: no post, reason {why}")
        if why == post_evidence.NO_SUBJECT:
            _tell_no_subject()
        return
    submolt, title, paragraphs = picked
    log.info(f"Selected: m/{submolt} — {title[0][:60]}")

    # The post waits for Lars (ops SOCIAL-FREIGABE-1226); app/social_drafts.py
    # calls create_post() once he has released it. Booked now, so the day has
    # one draft and tomorrow's is about something else, whatever he decides.
    draft_id, why = post_evidence.offer("moltbook_poster", title, paragraphs, facts,
                                        account=AGENT_NAME, submolt=submolt,
                                        headline=f"Tagespost von {AGENT_NAME}")
    if draft_id:
        state["posted_hashes"].append(post_hash(title[0]))
        if "posted_titles" not in state:
            state["posted_titles"] = []
        state["posted_titles"].append(title[0])
        state["posted_titles"] = state["posted_titles"][-30:]  # keep last 30
        state["posted_subjects"] = state.get("posted_subjects", []) + [
            i for i in dict.fromkeys(i for p in paragraphs for _, ids in p for i in ids)
            if post_evidence.subject(facts[i], now.date())]
        state["last_post_time"] = now.isoformat()
        save_state(state)
        log.info(f"Run done: {social_release.SILENCE}, offered as {social_drafts.PREFIX}{draft_id}")
    else:
        log.error(f"Run done: no post, reason {why}")

    # Write run log
    log_file = os.path.join(LOG_DIR, f"moltbook_{now.strftime('%Y%m%d_%H%M')}.md")
    with open(log_file, "w") as f:
        f.write(f"# Moltbook Poster — {now.strftime('%Y-%m-%d %H:%M UTC')}\n\n")
        f.write(f"- Submolt: m/{submolt}\n")
        f.write(f"- Title: {title[0]}\n")
        f.write(f"- Draft: {draft_id or why}\n")

    log.info("Done")


if __name__ == "__main__":
    main()
