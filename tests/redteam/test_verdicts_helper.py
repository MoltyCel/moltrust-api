"""The positive-answer detector itself: it fires on yes and stays silent on no.
A detector without its silence probe is a guessed threshold (CLAUDE.md,
"Eine Schwelle braucht eine Schweigeprobe")."""
from tests.redteam.verdicts import positive_signals


def test_fires_on_each_form_of_yes():
    assert positive_signals({"valid": True})
    assert positive_signals({"decision": "ALLOW"})
    assert positive_signals({"a": {"trust_score": 42.0}})
    assert positive_signals({"items": [{"verified": True}]})


def test_silent_on_no_and_on_absence():
    assert positive_signals({"valid": False, "decision": "DENY", "trust_score": None}) == []
    assert positive_signals({"score": 0, "verified": "true"}) == []   # a string is not a verdict
    assert positive_signals({"detail": "database unavailable"}) == []
