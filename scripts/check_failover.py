#!/usr/bin/env python3
"""The replacement models answer when Claude does not (ops CLAUDE-ERSATZ-0102).

    check_failover.py stages   each stage of the chain answered within the last 24 hours
    check_failover.py credit   the external replacement still has credit

`stages` asks the gateway on this host through two rehearsal groups. In them the gateway
refuses Claude (stage 1), or Claude and the first replacement (stage 2), for that one call;
everybody else keeps Claude. A stage is asked again 12 hours after its last answer, then
hourly until it answers. So a normal day costs two short requests per stage.

The local model runs on a shared machine whose owner has it between 00:30 and 06:00
(Europe/Berlin). Nothing is asked from 00:00 to 06:00.

The lines name the findings, the last line is their number. UNREADABLE means the check
could not measure. With SELFTEST_DRY_RUN=1 nothing is asked and nothing is written.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import re
import sys
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

HOME = pathlib.Path(os.path.expanduser("~"))
GATEWAY = HOME / "llm-gateway"
STATE = HOME / "selftest" / "failover.json"
BALANCE = "https://api.moonshot.ai/v1/users/me/balance"  # platform.kimi.ai/docs/api/balance
STAGES = {"probe-claude-aus": "kimi", "probe-kimi-aus": "qwen"}
ASK_AFTER = dt.timedelta(hours=12)
LIMIT = dt.timedelta(hours=24)
MIN_CREDIT_USD = 2.0
FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def _time(text: str) -> dt.datetime:
    return dt.datetime.strptime(text, FORMAT).replace(tzinfo=dt.timezone.utc)


def quiet_hours(now: dt.datetime) -> bool:
    return now.astimezone(ZoneInfo("Europe/Berlin")).hour < 6


def _secret(path: pathlib.Path, name: str) -> str:
    found = re.search(rf"^(?:export )?{name}=(.+)$", path.read_text(encoding="utf-8"), re.M)
    if not found:
        raise LookupError(f"{name} is not set")
    return found.group(1).strip().strip("\"'")


def _post(url: str, headers: dict, body: dict | None, timeout: int) -> dict:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data, {"User-Agent": "MolTrust-Selftest/1.0", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # nosec B310 - gateway on this host, or BALANCE
        return json.load(r)


def ask(stage: str) -> str:
    """The name of the model that answered."""
    start = (GATEWAY / "start-gateway.sh").read_text(encoding="utf-8")
    where = re.search(r"--host (\S+)\s+--port (\d+)", start)
    if not where:
        raise LookupError("no address in start-gateway.sh")
    answer = _post(f"http://{where[1]}:{where[2]}/v1/messages",
                   {"content-type": "application/json", "anthropic-version": "2023-06-01",
                    "x-litellm-api-key": _secret(GATEWAY / ".env", "LITELLM_MASTER_KEY")},
                   {"model": stage, "max_tokens": 2000,
                    "messages": [{"role": "user", "content": "Antworte nur mit dem Wort bereit."}]}, 240)
    if not any(part.get("text", "").strip() for part in answer.get("content") or []):
        raise LookupError("answer without text")
    return str(answer.get("model"))


def stages(now: dt.datetime, asker=ask, path: pathlib.Path = STATE, dry: bool = False) -> list[str]:
    state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    for stage, wanted in STAGES.items():
        # The clock of a stage that never answered starts with the first run.
        seen = state.setdefault(stage, {"ok": None, "since": now.strftime(FORMAT), "error": None})
        if dry or quiet_hours(now) or (seen["ok"] and now - _time(seen["ok"]) < ASK_AFTER):
            continue
        try:
            model = asker(stage)
            if wanted in model:
                seen.update(ok=now.strftime(FORMAT), model=model, error=None)
            else:
                seen["error"] = f"{model} answered instead of {wanted}"
        except urllib.error.HTTPError as exc:
            seen["error"] = f"HTTP {exc.code}"
        except (OSError, LookupError, ValueError) as exc:
            seen["error"] = type(exc).__name__ + (f": {exc}" if isinstance(exc, LookupError) else "")
    if not dry:
        path.parent.mkdir(parents=True, exist_ok=True)
        new = path.with_suffix(".new")
        new.write_text(json.dumps(state, indent=1), encoding="utf-8")
        new.replace(path)
    found = []
    for stage, wanted in STAGES.items():
        seen = state[stage]
        last = _time(seen["ok"] or seen["since"])
        if now - last > LIMIT:
            hours = int((now - last).total_seconds() // 3600)
            found.append(f"{wanted}: no answer for {hours} h, last error: {seen['error'] or 'none recorded'}")
    return found


def credit(asker=_post) -> list[str]:
    key = _secret(HOME / ".moltrust_secrets", "MOONSHOT_API_KEY")
    left = float(asker(BALANCE, {"Authorization": f"Bearer {key}"}, None, 30)["data"]["available_balance"])
    return [f"{left:.2f} USD left, below {MIN_CREDIT_USD:.2f}"] if left < MIN_CREDIT_USD else []


def main(argv: list[str]) -> int:
    try:
        if argv == ["stages"]:
            found = stages(dt.datetime.now(dt.timezone.utc), dry=os.environ.get("SELFTEST_DRY_RUN") == "1")
        elif argv == ["credit"]:
            found = credit()
        else:
            print(__doc__)
            return 2
    except (OSError, LookupError, ValueError, TypeError) as exc:
        print(f"UNREADABLE {type(exc).__name__}")
        return 1
    for line in found:
        print(line)
    print(len(found))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
