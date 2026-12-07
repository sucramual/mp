"""Write and read the "accepted" state of a /matrix chain: a worker handed off a long wait and ended.

Usage:
  handoff.py check <note>                   print the fields of a hand-off note, or refuse it
  handoff.py accept <note> <status file> [--note <few words>]
                                            check the note, then write the chain status file with the
                                            state "accepted", "wake_at" from the note, and "handoff"
  handoff.py due <chain status folder>      print one JSON line for each accepted chain, with a verdict:
                                            "due", "waiting", or "invalid"

A refusal exits 2, names each problem on stderr, and writes nothing. `accept` keeps the "id", "pr", and
"url" of the status file, so the file must exist with its chain ID. No worker is open after "accepted",
so a note with a gap must never reach that state. `due` exists because a router that compares dates by
reading can skip a proof, and that comparison is the only thing that recovers a lost wake.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import tempfile
from pathlib import Path

FIELDS = ("Waits for", "Earliest", "Command", "Pass when", "On fail")  # the Event section of the note
FIELD = re.compile(rf"^- ({'|'.join(FIELDS)}):[ \t]*(.*)$")
PLACEHOLDER = re.compile(r"^<[^<>]*>$")  # a line of the note format that nobody filled in


class Refusal(Exception):
    """The input cannot be accepted. Each line names one problem."""


def wake_time(value: object) -> dt.datetime:
    """Read a time that names its zone. A time with no zone could be any hour, so it is refused."""
    if not isinstance(value, str):
        raise ValueError("not a string")
    time = dt.datetime.fromisoformat(value.strip())
    if "T" not in value.upper() or time.tzinfo is None:
        raise ValueError("no time of day or no zone")
    return time.astimezone(dt.UTC)


def unfenced(value: str) -> str:
    """Drop the Markdown fence lines of a field, so an empty code block counts as an empty field."""
    return "\n".join(line for line in value.splitlines() if not line.strip().startswith("```")).strip()


def read_note(path: Path) -> dict[str, str]:
    try:
        lines = path.read_text().splitlines()
    except OSError as error:
        raise Refusal(f"{path}: cannot read the hand-off note ({error.strerror})") from error
    found: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in lines:
        match = FIELD.match(line)
        if match:
            current = found.setdefault(match[1], [])
            current.append(match[2])
        elif line.startswith(("- ", "#")):
            current = None  # another bullet or a heading ends the field
        elif current is not None:
            current.append(line)
    values = {name: "\n".join(found.get(name, [])).strip() for name in FIELDS}
    content = {name: unfenced(value) for name, value in values.items()}  # a Markdown fence is not content
    problems = [f"{name}: missing or empty" for name in FIELDS if not content[name]]
    problems += [
        f"{name}: still holds the format text {content[name]}" for name in FIELDS if PLACEHOLDER.match(content[name])
    ]
    if values["Earliest"] and not PLACEHOLDER.match(values["Earliest"]):
        try:
            values["Earliest"] = wake_time(values["Earliest"]).isoformat()
        except ValueError:
            problems.append(
                f"Earliest: {values['Earliest']!r} is not a UTC ISO time with a zone, such as 2026-12-09T08:45:00Z"
            )
    if problems:
        raise Refusal("\n".join(f"{path}: {problem}" for problem in problems))
    return values


def write_atomic(path: Path, chain: dict) -> None:
    """Write a temporary file in the same folder, then rename it, so a reader never sees half a file."""
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(handle, "w") as file:
            json.dump(chain, file)
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def accept(note: Path, status: Path, words: str | None) -> None:
    values = read_note(note)
    try:
        chain = json.loads(status.read_text())
        chain_id = chain["id"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Refusal(f"{status}: the chain status file must exist and give the chain id") from error
    if not isinstance(chain_id, str):
        raise Refusal(f"{status}: the chain id must be a string")
    kept = {key: chain[key] for key in ("id", "pr", "url") if key in chain}
    new = {**kept, "state": "accepted", "wake_at": values["Earliest"], "handoff": str(note.resolve())}
    if words:
        new["note"] = words
    new["updated"] = dt.datetime.now(dt.UTC).isoformat()
    write_atomic(status, new)
    print(f"accepted {chain_id}: wake_at {values['Earliest']}")


def due(folder: Path) -> None:
    if not folder.is_dir():
        raise Refusal(f"{folder}: not a folder, so no chain was checked")
    now = dt.datetime.now(dt.UTC)
    for path in sorted(folder.glob("*.json")):
        row: dict[str, object] = {"id": path.stem, "verdict": "invalid", "file": str(path)}
        try:
            chain = json.loads(path.read_text())
            if chain["state"] != "accepted":
                continue
            row["id"] = chain["id"]
            row.update({key: chain[key] for key in ("wake_at", "handoff") if key in chain})
            row["verdict"] = "due" if wake_time(chain["wake_at"]) <= now else "waiting"
        except (OSError, ValueError, KeyError, TypeError):
            pass  # a file that cannot be read may be an accepted chain, so it is reported and not skipped
        print(json.dumps(row), flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check").add_argument("note", type=Path)
    accepting = commands.add_parser("accept")
    accepting.add_argument("note", type=Path)
    accepting.add_argument("status", type=Path)
    accepting.add_argument("--note", dest="words")
    commands.add_parser("due").add_argument("folder", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "check":
            for name, value in read_note(args.note).items():
                print(f"{name}: {value}")
        elif args.command == "accept":
            accept(args.note, args.status, args.words)
        else:
            due(args.folder)
    except Refusal as refusal:
        print(refusal, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
