"""Write and read the "accepted" state of a /matrix chain: a worker handed off a long wait and ended.

Usage:
  handoff.py accept <note> <status file> --wake-at <UTC ISO time> [--note <few words>]
                                            write the chain status file with the state "accepted",
                                            "wake_at", and "handoff", the path of the hand-off note
  handoff.py due <chain status folder>      print one JSON line for each accepted chain, with a verdict:
                                            "due", "waiting", or "invalid"

`accept` also stores the SHA-256 digest of the note as "handoff_sha256". `due` gives "invalid" with a
"problem" when the note is missing or its digest differs, so a note that changed during the wait is
never run as the one that was confirmed.

A refusal exits 2, names the problem on stderr, and writes nothing. `accept` refuses a time with no
zone and a note path with no file, and it keeps the "id", "pr", and "url" of the status file, so that
file must exist with its chain ID. It never parses the note: an agent reads its text, and code reads
only its bytes for the digest, and the JSON status file. `due` exists because a router that
compares dates by reading can skip a proof, and that comparison is the only thing that recovers a
lost wake.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

from matrix_stream import Stream, locked, tracked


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


def accept(note: Path, status: Path, wake_at: str, words: str | None) -> None:
    if not note.is_file():
        raise Refusal(f"{note}: no hand-off note at this path")
    try:
        when = wake_time(wake_at).isoformat()
    except ValueError as error:
        raise Refusal(
            f"--wake-at {wake_at!r} is not a UTC ISO time with a zone, such as 2026-12-09T08:45:00Z"
        ) from error
    stream = Stream(status.parent) if tracked(status.parent) else None
    try:
        if stream and not status.exists():
            chain = stream.notes[status.stem]["status"]
        else:
            chain = json.loads(status.read_text())
        chain_id = chain["id"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Refusal(f"{status}: the chain status file must exist and give the chain id") from error
    if not isinstance(chain_id, str):
        raise Refusal(f"{status}: the chain id must be a string")
    kept = {key: chain[key] for key in ("id", "pr", "url") if key in chain}
    content = note.read_bytes()
    digest = hashlib.sha256(content).hexdigest()  # binds the note that the router confirmed
    new = {**kept, "state": "accepted", "wake_at": when, "handoff": str(note.resolve()), "handoff_sha256": digest}
    if words:
        new["note"] = words
    new["updated"] = dt.datetime.now(dt.UTC).isoformat()
    if stream:
        if chain_id != status.stem or chain_id not in stream.run["outstanding"]:
            raise Refusal("inactive chain")
        stream.append("HandoffAccepted", {"status": new, "note": content.decode()})
    write_atomic(status, new)
    print(f"accepted {chain_id}: wake_at {when}")


def read_status(path: Path, now: dt.datetime, *, include_note: bool = False, stream=None) -> dict:
    row: dict[str, object] = {"id": path.stem, "verdict": "invalid", "file": str(path)}
    backup = stream.notes.get(path.stem) if stream else None
    try:
        if stream and backup:
            # The stream commits before the local file. A stale file cannot retire an unclaimed proof.
            saved = backup["status"]
            claim = stream.run["taken"].get(path.stem, {})
            if claim.get("accepted") != saved["updated"] or not path.exists():
                chain = saved
            else:
                chain = json.loads(path.read_text())
        else:
            chain = json.loads(path.read_text())
            if stream and chain["state"] == "accepted":
                raise ValueError("missing stream acceptance")
        if chain["state"] != "accepted":
            return {"id": chain["id"], "state": chain["state"]}
        row["id"] = chain["id"]
        row.update({key: chain[key] for key in ("wake_at", "handoff") if key in chain})
        verdict = "due" if wake_time(chain["wake_at"]) <= now else "waiting"
        if backup and chain != backup["status"]:
            raise ValueError("status differs from the accepted hand-off")
        try:
            note = Path(chain["handoff"]).read_bytes()
        except FileNotFoundError:
            if not backup:
                raise
            note = backup["note"].encode()
        if hashlib.sha256(note).hexdigest() != chain["handoff_sha256"]:
            raise ValueError("the note is not the one that was accepted")
        if include_note:
            row.update(note=note.decode(), accepted=chain["updated"])
        row["verdict"] = verdict
    except OSError as error:
        row["problem"] = f"cannot read the status file or the hand-off note ({error.strerror})"
    except (ValueError, KeyError, TypeError) as error:
        # A file that cannot be read may be an accepted chain, so it is reported and not skipped.
        row["problem"] = f"no usable wake_at, or the hand-off note has no matching digest ({error!r})"
    return row


def due(folder: Path) -> None:
    if not folder.is_dir():
        raise Refusal(f"{folder}: not a folder, so no chain was checked")
    now = dt.datetime.now(dt.UTC)
    stream = Stream(folder) if tracked(folder) else None
    if stream:
        paths = [folder / f"{key}.json" for key in stream.run["outstanding"]]
    else:
        paths = sorted(folder.glob("*.json"))
    for path in paths:
        if stream and path.stem not in stream.notes and not path.exists():
            continue
        row = read_status(path, now, stream=stream)
        if "verdict" in row:
            print(json.dumps(row), flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    accepting = commands.add_parser("accept")
    accepting.add_argument("note", type=Path)
    accepting.add_argument("status", type=Path)
    accepting.add_argument("--wake-at", required=True)
    accepting.add_argument("--note", dest="words")
    commands.add_parser("due").add_argument("folder", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "accept":
            with locked(args.status.parent):
                accept(args.note, args.status, args.wake_at, args.words)
        else:
            due(args.folder)
    except (Refusal, OSError, ValueError, TypeError, KeyError) as refusal:
        print(refusal, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
