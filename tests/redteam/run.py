"""Drive one handler, unchanged, in the lab (ops REDTEAM-1, criterion 3).

    python -m tests.redteam.run <handler> <METHOD> <path> [--json '{...}'] [--header K:V ...]
                                [--module app.main] [--chain-fail]

Prints the status line and the JSON body. Egress guard and chain stub are on;
the number of transactions the handler tried to send is printed last.
Normally started through scripts/redteam/lab.sh, which brings up the database.
"""
import argparse
import asyncio
import importlib
import json
import sys

import tests.conftest  # noqa: F401 — the stand-in environment and the write guard
from tests.redteam import lab


async def _main(a) -> int:
    module = importlib.import_module(a.module)
    with lab.no_egress(), lab.chain_stub(lab.ChainStub(fail=a.chain_fail)) as chain:
        await lab.start_pool()
        app = lab.isolated_app(a.handler, module=module)
        headers = dict(h.split(":", 1) for h in a.header)
        async with lab.client(app) as c:
            r = await c.request(a.method.upper(), a.path, headers=headers,
                                json=json.loads(a.json) if a.json else None)
        print(r.status_code)
        try:
            print(json.dumps(r.json(), indent=2, ensure_ascii=False))
        except ValueError:
            print(r.text)
        print(f"# chain: {len(chain.calls)} rpc calls, {len(chain.sent())} transactions sent",
              file=sys.stderr)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("handler")
    ap.add_argument("method")
    ap.add_argument("path")
    ap.add_argument("--json")
    ap.add_argument("--header", action="append", default=[])
    ap.add_argument("--module", default="app.main")
    ap.add_argument("--chain-fail", action="store_true")
    return asyncio.run(_main(ap.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
