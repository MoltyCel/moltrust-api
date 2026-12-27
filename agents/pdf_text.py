"""Text of a PDF from an incoming mail, read in a process of its own with limits.

The mail agent opens the PDF attachments of strangers. A small file can make the
reader use gigabytes or run for minutes (GHSA-vxwm-8m4v-3m2w is one way, the
next one is not known yet), and the agent shares its host with the API. So the
file is read by a child process that the kernel stops:

- larger than MAX_BYTES: not opened,
- MAX_MEMORY of address space and MAX_CPU seconds, set by the child before it
  loads the reader,
- MAX_WALL seconds until the parent kills the child,
- at most MAX_PAGES pages and MAX_CHARS characters come back.

The child gets an empty environment, none of the agent's credentials. What it
prints on stderr is one word; nothing from the document reaches the log.

    python3 -I agents/pdf_text.py < file.pdf     # the child
"""
from __future__ import annotations

import subprocess
import sys

MIB = 1024 * 1024
MAX_BYTES = 20 * MIB
MAX_MEMORY = 512 * MIB
MAX_CPU = 20
MAX_WALL = 30
MAX_PAGES = 20
MAX_CHARS = 1_000_000


class NotRead(Exception):
    """The PDF gave no text; the message says why, without its content."""


def text(data: bytes, *, memory: int = MAX_MEMORY, wall: float = MAX_WALL) -> str:
    """The text of the first pages. Raises NotRead when a limit or the file stops it."""
    if len(data) > MAX_BYTES:
        raise NotRead(f"{len(data)} bytes, more than {MAX_BYTES}")
    try:
        p = subprocess.run(  # nosec B603 - our own interpreter and file, the PDF goes in on stdin
            [sys.executable, "-I", __file__, str(memory)],
            input=data, capture_output=True, timeout=wall, env={})
    except subprocess.TimeoutExpired:
        raise NotRead(f"no answer after {wall} s") from None
    if p.returncode:
        why = p.stderr.decode("ascii", "replace").split()
        raise NotRead(f"exit {p.returncode}, {why[-1][:60] if why else 'no reason'}")
    return p.stdout.decode("utf-8", "replace")


def _child(memory: int) -> int:
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        resource.setrlimit(resource.RLIMIT_CPU, (MAX_CPU, MAX_CPU))
        import io
        import logging
        logging.disable(logging.CRITICAL)  # the reader quotes the document in its warnings
        from pypdf import PdfReader
        out: list[str] = []
        room = MAX_CHARS
        for page in PdfReader(io.BytesIO(sys.stdin.buffer.read())).pages[:MAX_PAGES]:
            out.append((page.extract_text() or "")[:room])
            room -= len(out[-1])
            if room <= 0:
                break
        sys.stdout.buffer.write("\n".join(out).encode("utf-8", "replace"))
        return 0
    except Exception as e:  # MemoryError included; the parent decides what it means
        sys.stderr.write(type(e).__name__)
        return 1


if __name__ == "__main__":
    sys.exit(_child(int(sys.argv[1]) if len(sys.argv) > 1 else MAX_MEMORY))
