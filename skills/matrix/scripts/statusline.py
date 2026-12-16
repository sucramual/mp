"""Print one status line for the /matrix run of this Claude Code session, or nothing.

Claude Code passes the session JSON on stdin. The /matrix router writes
`$XDG_STATE_HOME/matrix/<session_id>.json` (default `~/.local/state`), and each worker writes
its own chain to `$XDG_STATE_HOME/matrix/<run>/<chain ID>.json`. A chain file wins over
the router's entry for that chain. A chain in the "accepted" state waits for a dated event with no
worker open: its `wake_at` (a UTC ISO time) says when the router runs the proof, and the line shows the
chain as overdue after that time. This script never fails: a missing or broken router file
prints nothing, so the main status line still shows, and a broken chain file is skipped.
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
    "accepted": ("◷", "36", False),  # the worker handed off a long wait and ended; loud when the wake is late
    "closed": ("✔", "2", False),  # /matrix posted the close comment, which ends the worker's waits
}
FOLD_AFTER = 5  # with more chains than this, quiet chains become counts
ORDER = list(STYLE)


def colour(code: str, text: str) -> str:
    return f"\033[{code}m{text}{RESET}"


def link(url: object, text: str) -> str:
    """Wrap the text in an OSC 8 terminal hyperlink. An unsafe URL gives the plain text."""
    if not (isinstance(url, str) and url.startswith("https://") and url.isprintable() and " " not in url):
        return text  # isprintable() is false for control characters and for whitespace other than a space
    return f"\033]8;;{url}\033\\{text}\033]8;;\033\\"


def age(updated: str, now: dt.datetime) -> str:
    minutes = max(0, int((now - dt.datetime.fromisoformat(updated)).total_seconds() // 60))
    return f"{minutes}m" if minutes < 120 else f"{minutes // 60}h"


def span(minutes: int) -> str:
    if minutes < 120:
        return f"{minutes}m"
    return f"{minutes // 60}h" if minutes < 48 * 60 else f"{minutes // (24 * 60)}d"


def due(chain: dict, now: dt.datetime) -> tuple[str, bool]:
    """Say when an accepted chain's proof is due, and whether it is late or has no usable date."""
    try:
        minutes = int((dt.datetime.fromisoformat(chain["wake_at"]) - now).total_seconds() // 60)
    except (KeyError, TypeError, ValueError):  # missing, not a string, not a time, or a time with no zone
        return "no wake date", True
    return (f"due in {span(minutes)}", False) if minutes > 0 else (f"overdue {span(-minutes)}", True)


def loud(chain: dict, now: dt.datetime) -> bool:
    """A chain that stays in full when the line folds: its state says so, or its wake is late."""
    return STYLE[chain["state"]][2] or (chain["state"] == "accepted" and due(chain, now)[1])


def chain_text(chain: dict, now: dt.datetime) -> str:
    icon, code, _ = STYLE[chain["state"]]
    pr = f" {link(chain.get('url'), '#' + str(chain['pr']))}" if chain.get("pr") else ""
    note = chain.get("note") or chain["state"]
    if chain["state"] == "accepted":
        when, late = due(chain, now)
        note, code = f"{note} · {when}", "31" if late else code
    return colour(code, f"{chain['id']} {icon}{pr} {note} · {age(chain['updated'], now)}")


def read_chains(folder: Path, now: dt.datetime) -> list[dict]:
    """Read each worker's chain file. Skip a file that is not a valid chain."""
    chains = []
    for path in sorted(folder.glob("*.json")):
        try:
            chain = json.loads(path.read_text())
            if isinstance(chain, dict) and isinstance(chain.get("id"), str) and chain.get("state") in STYLE:
                age(chain["updated"], now)  # raises on a missing or bad time
                chains.append(chain)
        except Exception:  # noqa: BLE001 - one broken chain file must not hide the others
            continue
    return chains


def render(status: dict, now: dt.datetime, overrides: list[dict]) -> str:
    merged = {c["id"]: {"updated": status["updated"], **c} for c in status["chains"]}
    merged.update({c["id"]: c for c in overrides})
    chains = [c for c in merged.values() if c.get("state") in STYLE]
    shown, folded = chains, {}
    if len(chains) > FOLD_AFTER:
        shown = sorted((c for c in chains if loud(c, now)), key=lambda c: ORDER.index(c["state"]))
        for c in chains:
            if not loud(c, now):
                folded[c["state"]] = folded.get(c["state"], 0) + 1
    parts = [chain_text(c, now) for c in shown]
    parts += [colour("2", f"+{n} {state}") for state, n in folded.items()]

    head = colour("1", f"matrix {status['ticket']}")
    need = sum(c["state"] == "needs_you" for c in chains)
    if need:
        head += " " + colour("1;35", f"{need} need you")
    return " │ ".join([head, *parts, colour("2", f"updated {age(status['updated'], now)} ago")])


def main() -> None:
    try:
        session_id = json.load(sys.stdin)["session_id"]
        state_home = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        folder = state_home / "matrix"
        name = Path(session_id).name
        status = json.loads((folder / f"{name}.json").read_text())
        now = dt.datetime.now(dt.UTC)
        run = status.get("run", name)  # Older routers used the session ID as the run folder.
        if not run or run in (".", "..") or Path(run).name != run:
            return
        print(render(status, now, read_chains(folder / run, now)))
    except Exception:  # noqa: BLE001 - a status line must never fail
        return


if __name__ == "__main__":
    main()
