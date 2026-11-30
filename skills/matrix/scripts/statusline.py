"""Print one status line for the /matrix run of this Claude Code session, or nothing.

Claude Code passes the session JSON on stdin. The /matrix router writes
`$XDG_STATE_HOME/matrix/<session_id>.json` (default `~/.local/state`). This script
never fails: a missing or broken file prints nothing, so the main status line still shows.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path

RESET = "\033[0m"
STYLE = {  # state: (icon, ANSI colour, shown in full when the line is folded)
    "needs_you": ("⏸", "1;35", True),
    "failed": ("✖", "31", True),
    "running": ("◐", "33", True),
    "merging": ("●", "32", True),
    "merged": ("✔", "32", False),
    "blocked": ("○", "2", False),
}
FOLD_AFTER = 5  # with more chains than this, quiet chains become counts
ORDER = list(STYLE)


def colour(code: str, text: str) -> str:
    return f"\033[{code}m{text}{RESET}"


def chain_text(chain: dict) -> str:
    icon, code, _ = STYLE[chain["state"]]
    pr = f" #{chain['pr']}" if chain.get("pr") else ""
    note = chain.get("note") or chain["state"]
    return colour(code, f"{chain['id']} {icon}{pr} {note}")


def render(status: dict, now: dt.datetime) -> str:
    chains = [c for c in status["chains"] if c.get("state") in STYLE]
    shown, folded = chains, {}
    if len(chains) > FOLD_AFTER:
        shown = sorted((c for c in chains if STYLE[c["state"]][2]), key=lambda c: ORDER.index(c["state"]))
        for c in chains:
            if not STYLE[c["state"]][2]:
                folded[c["state"]] = folded.get(c["state"], 0) + 1
    parts = [chain_text(c) for c in shown]
    parts += [colour("2", f"+{n} {state}") for state, n in folded.items()]

    head = colour("1", f"matrix {status['ticket']}")
    need = sum(c["state"] == "needs_you" for c in chains)
    if need:
        head += " " + colour("1;35", f"{need} need you")
    updated = dt.datetime.fromisoformat(status["updated"])
    minutes = max(0, int((now - updated).total_seconds() // 60))
    age = f"{minutes}m" if minutes < 120 else f"{minutes // 60}h"
    return " │ ".join([head, *parts, colour("2", f"updated {age} ago")])


def main() -> None:
    try:
        session_id = json.load(sys.stdin)["session_id"]
        state_home = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        status = json.loads((state_home / "matrix" / f"{Path(session_id).name}.json").read_text())
        print(render(status, dt.datetime.now(dt.UTC)))
    except Exception:  # noqa: BLE001 - a status line must never fail
        return


if __name__ == "__main__":
    main()
