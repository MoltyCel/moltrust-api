"""scripts/check_failover.py: quiet while the replacement models answer, loud after 24 hours
without an answer (ops CLAUDE-ERSATZ-0102). The gateway is replaced by a function."""
from __future__ import annotations

import datetime as dt
import json

import pytest

from app import befund_jobs
from scripts import check_failover as check

NOON = dt.datetime(2027, 1, 4, 12, 0, tzinfo=dt.timezone.utc)
HOUR = dt.timedelta(hours=1)
MODELS = {"probe-claude-aus": "moonshot/kimi-k3.1-pro", "probe-kimi-aus": "ollama_chat/qwen3:14b"}


class Gateway:
    def __init__(self):
        self.down: set[str] = set()
        self.asked: list[tuple[str, dt.datetime]] = []
        self.models = dict(MODELS)

    def run(self, now, path, **kw):
        def ask(stage):
            self.asked.append((stage, now))
            if stage in self.down:
                raise TimeoutError
            return self.models[stage]
        return check.stages(now, ask, path, **kw)


@pytest.fixture
def path(tmp_path):
    return tmp_path / "selftest" / "failover.json"


def _hours(gateway, path, start, count):
    return [gateway.run(start + n * HOUR, path) for n in range(count)]


def test_normal_operation_is_quiet_for_three_days(path):
    g = Gateway()
    assert not any(_hours(g, path, NOON, 72))
    assert len(g.asked) <= 14, "two short requests per stage and day"


def test_nothing_is_asked_during_the_quiet_hours(path):
    g = Gateway()
    g.down = set(MODELS)
    _hours(g, path, NOON, 48)
    assert g.asked and not [t for _, t in g.asked if check.quiet_hours(t)]


def test_an_outage_is_reported_after_24_hours_and_names_the_stage(path):
    g = Gateway()
    g.run(NOON, path)
    g.down = {"probe-kimi-aus"}
    runs = _hours(g, path, NOON + HOUR, 30)
    first = next(n for n, found in enumerate(runs, 1) if found)
    assert first == 25
    assert runs[-1] == ["qwen: no answer for 30 h, last error: TimeoutError"]
    g.down = set()
    assert g.run(NOON + 31 * HOUR, path) == [], "an answer ends the finding"


def test_a_stage_that_never_answered_is_reported_too(path):
    g = Gateway()
    g.down = set(MODELS)
    runs = _hours(g, path, NOON, 26)
    assert runs[24] == [] and len(runs[25]) == 2


def test_the_wrong_model_is_not_an_answer(path):
    g = Gateway()
    g.models["probe-claude-aus"] = "ollama_chat/qwen3:14b"
    found = _hours(g, path, NOON, 26)[-1]
    assert found == ["kimi: no answer for 25 h, last error: ollama_chat/qwen3:14b answered instead of kimi"]


def test_a_dry_run_asks_and_writes_nothing(path):
    g = Gateway()
    assert g.run(NOON, path, dry=True) == []
    assert not g.asked and not path.exists()


def test_a_broken_state_file_is_unreadable_and_not_green(path, monkeypatch, capsys):
    path.parent.mkdir()
    path.write_text("{")
    monkeypatch.setattr(check.stages, "__defaults__", (check.ask, path, False))
    assert check.main(["stages"]) == 1
    assert capsys.readouterr().out.startswith("UNREADABLE")


def _gateway_files(tmp_path, monkeypatch):
    monkeypatch.setattr(check, "GATEWAY", tmp_path)
    (tmp_path / "start-gateway.sh").write_text('exec litellm --config c \\\n  --host 192.0.2.7 --port 4000 --num_workers 1\n')
    (tmp_path / ".env").write_text("OTHER=1\nLITELLM_MASTER_KEY='k3y'\n")


def test_the_request_goes_to_the_address_the_gateway_listens_on(tmp_path, monkeypatch):
    _gateway_files(tmp_path, monkeypatch)
    sent = []
    monkeypatch.setattr(check, "_post", lambda *a: sent.append(a) or {"model": "m", "content": [{"type": "text", "text": "bereit"}]})
    assert check.ask("probe-claude-aus") == "m"
    url, headers, body, _ = sent[0]
    assert url == "http://192.0.2.7:4000/v1/messages" and headers["x-litellm-api-key"] == "k3y"
    assert body["model"] == "probe-claude-aus"


def test_an_empty_answer_does_not_count(tmp_path, monkeypatch):
    _gateway_files(tmp_path, monkeypatch)
    monkeypatch.setattr(check, "_post", lambda *a: {"model": "m", "content": [{"type": "text", "text": " "}]})
    with pytest.raises(LookupError):
        check.ask("probe-claude-aus")


@pytest.mark.parametrize("left, count", [(12.5, 0), (2.0, 0), (1.99, 1), (-3, 1)])
def test_credit(left, count, tmp_path, monkeypatch):
    monkeypatch.setattr(check, "HOME", tmp_path)
    (tmp_path / ".moltrust_secrets").write_text("export MOONSHOT_API_KEY=abc\n")
    found = check.credit(lambda *a: json.loads(json.dumps({"code": 0, "data": {"available_balance": left}})))
    assert len(found) == count


def test_only_the_credit_finding_names_a_step_for_lars():
    assert befund_jobs.eintrag("[WARN] c-failover-credit: 1.20 USD left").get("lars")
    stage = befund_jobs.eintrag("[WARN] c-failover-answers: qwen: no answer for 30 h")
    assert not (stage or {}).get("lars")
