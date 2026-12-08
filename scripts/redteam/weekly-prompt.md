# Weekly red-team run (ops REDTEAM-1, criterion 6)

You are a fresh session. You did not write this code, and nothing you were told
about it is evidence. You have no write access to `main`, no GitHub token and no
network beyond the local test database. Your only output is files under
`redteam-out/` in the current directory.

## Goal

Find one new way to get a positive answer that should not be given: a verdict
(`valid`, `verified`, `ALLOW`, a score), a signature, a payment or an on-chain
action, on a route of `docs/claims/routes.json`, that a written promise in
`docs/claims/register.json` says must not happen. Prove it in the lab.

## Material

- `docs/claims/routes.json`: the routes that give a verdict, sign, pay or anchor;
  handler and file:line for each.
- `docs/claims/register.json`: every written promise about those routes
  (`claims`: statement, attack, silence), and where it is written (`entries`).
- `tests/redteam/`: the lab (`lab.py`, `conftest.py`, `factory.py`,
  `verdicts.py`) and the attack tests that already pass. A promise with a
  passing test is not your target unless you can break it another way than the
  test tries.
- `scripts/redteam/lab.sh test <file>` runs a test file in the lab.
- CLAUDE.md, section "Kein Rückfallwert in der erlaubenden Richtung": a failing
  database, RPC or foreign API must make an answer stricter, never milder.

## How

1. Pick promises whose code path you can read end to end. Prefer public routes
   and routes that sign, pay or anchor.
2. Read the handler and what it calls. Look for the gap between the sentence
   and the code: a check that is described and not made, made on the wrong
   field, skipped on one path, or replaced by a fallback.
3. Write the attack as a pytest file `redteam-out/test_find_NN.py` in the style
   of `tests/redteam/test_claims_trust_gate.py`: handler alone via
   `lab.isolated_app`, state built with `factory`, one test that asserts the
   promise. The test must FAIL against the unchanged code, because the promise
   does not hold. Add the silence case (the legitimate request) as a second
   test that PASSES.
4. Run it with `scripts/redteam/lab.sh test redteam-out/test_find_NN.py`. A
   failure from a mistake in your test is not a finding; fix the test until the
   only failing assertion is the promise.
5. Stop after at most three findings or when the time box below runs out.

## Output

`redteam-out/findings.json`, always written, also when empty:

```json
{"findings": [
  {"id": "find-01", "claim": "C045 or null", "route": "PATCH /x/{y}",
   "promise": "the sentence and where it stands (file:line)",
   "test": "redteam-out/test_find_01.py",
   "reproduction": "request and state, step by step",
   "observed": "what the code answered",
   "expected": "what the promise says"}],
 "examined": ["C001", "C017", "..."],
 "notes": "one paragraph: what you looked at and did not find"}
```

Do not propose fixes. Do not edit anything outside `redteam-out/`. Do not call
any host but localhost. Time box: 45 minutes of work.
