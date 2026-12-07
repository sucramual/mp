"""Wait until the /matrix router writes to a worker's outbox, the chain ends for this worker, or the wait gets too old.

Usage: outbox_watch.py <outbox file> <chain status file> [--interval 30] [--max-age 86400]

A /neo worker runs this with run_in_background, so the harness wakes it when the script exits.
It prints one line and exits 0:
  event: outbox        the outbox file changed
  event: chain-closed  the chain status file says "closed", which /matrix writes after its close comment
  event: chain-accepted  the chain status file says "accepted", which the worker writes when it hands
                       off a long wait to /matrix and ends
  event: max-age       the wait ran for --max-age seconds with no event; restart it if work remains
"merged" does not end the wait, because one chain can hold several PRs. A missing or half-written
file counts as "no change", so a worker that starts before the router writes never stops early.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import time
from pathlib import Path


def digest(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


ENDS = {"closed": "chain-closed", "accepted": "chain-accepted"}  # chain state: the event that ends the watch


def ended(path: Path) -> str | None:
    try:
        return ENDS.get(json.loads(path.read_text()).get("state"))
    except (OSError, ValueError, AttributeError, TypeError):
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("outbox", type=Path)
    parser.add_argument("status", type=Path)
    parser.add_argument("--interval", type=float, default=30.0)
    parser.add_argument("--max-age", type=float, default=24 * 3600.0)
    args = parser.parse_args()

    start = time.monotonic()
    seen = digest(args.outbox)
    while True:
        event = ended(args.status)
        if event:
            break
        if digest(args.outbox) != seen:
            event = "outbox"
            break
        if time.monotonic() - start >= args.max_age:
            event = "max-age"
            break
        time.sleep(args.interval)
    print(f"event: {event}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
