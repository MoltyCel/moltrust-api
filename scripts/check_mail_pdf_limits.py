#!/usr/bin/env python3
"""The mail agent reads a PDF within limits (ops SEC-BERICHT-1227).

Hands made-up PDFs to agents/mail_agent.py, as a mail would:

  1. an ordinary one gives its text, and the reader is not loaded into the
     agent's own process,
  2. one with a character table of 20 million entries (GHSA-vxwm-8m4v-3m2w)
     ends within the time limit, and its reader stays under the memory limit,
  3. one above the size limit gives no text,
  4. the memory limit holds: with 32 MiB even the ordinary one is refused.

The lines name the findings, the last line is their number. Exit 0 without
findings, 1 with.
"""
from __future__ import annotations

import os
import resource
import sys
import time
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agents import mail_agent, pdf_text  # noqa: E402

WORDS = "Hello from a PDF"


def pdf(words: str = WORDS, table: bytes = b"", padding: int = 0) -> bytes:
    """A one-page PDF. `table` becomes the font's /ToUnicode stream, compressed."""
    content = f"BT /F1 12 Tf 72 720 Td ({words}) Tj ET".encode("latin-1")
    font = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica" + (
        b" /ToUnicode 6 0 R >>" if table else b" >>")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R"
        b" /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content),
        font,
    ]
    if table:
        packed = zlib.compress(table, 9)
        objects.append(b"<< /Length %d /Filter /FlateDecode >>\nstream\n%s\nendstream" % (len(packed), packed))
    out = b"%PDF-1.4\n"
    if padding:
        out += b"%" + b"x" * padding + b"\n"
    offsets = []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (n, body)
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, start)


def hungry_pdf() -> bytes:
    return pdf(table=b"1 beginbfchar\n" + b"1 " * 20_000_000 + b"\nendbfchar\n")


def peak_of_children() -> int:
    """Peak memory of the largest child so far, in bytes (Linux counts KiB)."""
    peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024


def findings() -> list[str]:
    found = []
    if WORDS not in mail_agent._pdf_text(pdf()):
        found.append("an ordinary PDF gives no text")
    if "pypdf" in sys.modules:
        found.append("the reader runs in the process of the mail agent")
    started = time.monotonic()
    mail_agent._pdf_text(hungry_pdf())
    took = time.monotonic() - started
    if took > pdf_text.MAX_WALL + 5:
        found.append(f"the hungry PDF took {took:.0f} s")
    if peak_of_children() > pdf_text.MAX_MEMORY:
        found.append(f"the hungry PDF used {peak_of_children() // pdf_text.MIB} MiB")
    if mail_agent._pdf_text(pdf(padding=pdf_text.MAX_BYTES)):
        found.append("a PDF above the size limit was read")
    try:
        pdf_text.text(pdf(), memory=32 * pdf_text.MIB)
        found.append("the memory limit does not hold")
    except pdf_text.NotRead:
        pass
    return found


def main() -> int:
    found = findings()
    for line in found:
        print(line)
    print(len(found))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
