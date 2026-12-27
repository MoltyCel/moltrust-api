"""The mail agent reads PDF attachments of strangers within limits (ops SEC-BERICHT-1227)."""
import email.message
import subprocess
import sys

import pytest

from agents import mail_agent, pdf_text
from scripts import check_mail_pdf_limits as check

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="macOS has no RLIMIT_AS")


def test_an_ordinary_attachment_reaches_the_mail_text():
    # Silence: normal operation, through the same function a fetched mail takes.
    msg = email.message.EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = "a@example.org", "info@moltrust.ch", "offer"
    msg.set_content("see attachment")
    msg.add_attachment(check.pdf(), maintype="application", subtype="pdf", filename="offer.pdf")
    mail = mail_agent.zerlegen(msg.as_bytes(), mail_agent.KONTEN[0], "INBOX", 1)
    assert check.WORDS in mail.text and "[Anhang offer.pdf, PDF-Text]" in mail.text


def test_an_attachment_above_the_size_limit_is_not_opened():
    assert mail_agent._pdf_text(check.pdf(padding=pdf_text.MAX_BYTES)) == ""
    assert check.WORDS in mail_agent._pdf_text(check.pdf(padding=pdf_text.MAX_BYTES // 2))


def test_the_reader_stays_out_of_the_agents_process():
    code = ("import sys; from agents import mail_agent; from scripts import check_mail_pdf_limits as c; "
            "assert c.WORDS in mail_agent._pdf_text(c.pdf()); print('pypdf' in sys.modules)")
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert p.stdout.strip().endswith("False"), p.stdout + p.stderr


def test_the_memory_limit_is_the_kernels():
    with pytest.raises(pdf_text.NotRead):
        pdf_text.text(check.pdf(), memory=32 * pdf_text.MIB)


def test_a_reader_that_does_not_come_back_is_killed():
    with pytest.raises(pdf_text.NotRead, match="no answer after"):
        pdf_text.text(check.hungry_pdf(), wall=0.01)


def test_a_broken_file_names_the_error_and_nothing_from_the_file():
    with pytest.raises(pdf_text.NotRead) as e:
        pdf_text.text(b"%PDF-1.4 secret words")
    assert "secret" not in str(e.value) and "exit 1" in str(e.value)


def test_the_text_that_comes_back_is_capped(monkeypatch):
    # The child reads its own constants, so the cap is checked at its real value.
    long = check.pdf(words="a" * (pdf_text.MAX_CHARS + 500))
    assert len(pdf_text.text(long)) == pdf_text.MAX_CHARS


def test_the_invariant_is_silent_on_this_code():
    p = subprocess.run([sys.executable, "scripts/check_mail_pdf_limits.py"],
                       capture_output=True, text=True, timeout=120)
    assert p.returncode == 0 and p.stdout.strip() == "0", p.stdout + p.stderr


def test_the_invariant_names_a_reader_without_limits(monkeypatch):
    # Trigger: the function as it was until 27.12.2026, without size limit.
    monkeypatch.setattr(mail_agent, "_pdf_text", lambda data: check.WORDS)
    assert "a PDF above the size limit was read" in check.findings()
