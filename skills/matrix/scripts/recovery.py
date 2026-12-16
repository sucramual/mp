"""Bind a matrix run, reserve native workers and recover waits. No native calls or grants."""

import argparse
import datetime as dt
import fcntl
import json
import os
import re
import secrets
import sys
from pathlib import Path

from handoff import Refusal, read_status, write_atomic


def status(folder: Path, key: str, *, take: bool = False) -> dict:
    path = folder / f"{key}.json"
    if not path.exists():
        return {"state": "pending"}
    row = read_status(path, dt.datetime.now(dt.UTC), include_note=take)
    if "verdict" in row and row["id"] == key:
        row["state"] = row.pop("verdict")
        return row
    state = row.get("state")
    if row["id"] != key or state not in (
        "needs_you",
        "failed",
        "running",
        "merging",
        "merged",
        "blocked",
        "closed",
    ):
        return {"state": "invalid", "problem": "unexpected chain id or state"}
    return {**row, "state": state}


def operate(args, path: Path) -> dict:
    folder = path.parent
    if args.run != folder.name:
        raise Refusal("run mismatch")
    if args.command == "init":
        if path.exists() or any(folder.glob("*.json")):
            raise Refusal("already initialized or existing chain status")
        if len(set(args.chains)) != len(args.chains) or not all(re.fullmatch("CH-[1-9][0-9]*", k) for k in args.chains):
            raise Refusal("expected unique CH-<number> IDs")
        slots = dict.fromkeys(args.chains)
        if args.provider == "codex":
            slots["heartbeat"] = None
        data = {"provider": args.provider, "run": args.run, "slots": slots, "taken": {}}
        write_atomic(path, data)
        return data

    data = json.loads(path.read_text())
    if data["provider"] != args.provider:
        raise Refusal("provider mismatch")
    if data["run"] != args.run:
        raise Refusal("run mismatch")
    slots = data["slots"]
    if args.command == "recover":
        return {**data, "chains": {k: status(folder, k) for k in slots if k != "heartbeat"}}

    key = args.key
    if key not in slots or (key == "heartbeat" and args.command == "take"):
        raise Refusal("unknown chain")
    slot = slots[key]
    if args.command == "take":
        row = status(folder, key, take=True)
        if row["state"] != "due":
            raise Refusal(row.get("problem", "not due"))
        prior = data["taken"].get(key, {})
        same = prior.get("accepted") == row["accepted"]
        if args.resume is not None:
            if not same or args.resume != prior["token"]:
                raise Refusal("stale token")
        elif same:
            return {"action": "reconcile", "token": prior["token"]}
        data["taken"][key] = {"accepted": row["accepted"], "token": secrets.token_hex(16)}
        result = {"action": "read", **row}
    elif args.command == "inspect":
        if not slot or "owner" not in slot:
            return {"action": "reconcile" if slot or args.live else "free", **(slot or {})}
        if args.live and args.live != [slot["owner"]]:
            raise Refusal("unexpected live owner")
        return {"action": "keep" if args.live else "verify-stop", **slot}
    elif args.command == "reserve":
        if key != "heartbeat" and status(folder, key)["state"] in ("invalid", "waiting", "due", "closed"):
            raise Refusal("inactive chain")
        if slot is not None:
            return {"action": "reconcile", **slot}
        slots[key] = {"token": secrets.token_hex(16)}
        result = {"action": "start", **slots[key]}
    else:
        if slot is None or slot["token"] != args.token:
            raise Refusal("stale token")
        if not args.owner.strip():
            raise Refusal("empty owner")
        if args.command == "bind":
            if "owner" in slot:
                raise Refusal("already bound")
            slot["owner"] = args.owner
            result = slot
        else:
            if slot.get("owner", "unstarted") != args.owner:
                raise Refusal("owner mismatch")
            slots[key] = None
            result = {"action": "released"}
    write_atomic(path, data)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("provider", choices=["claude", "codex"])
    parser.add_argument("run")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init").add_argument("chains", nargs="+")
    commands.add_parser("recover")
    for name in ("reserve", "inspect", "bind", "release", "take"):
        cmd = commands.add_parser(name)
        cmd.add_argument("key")
        if name == "take":
            cmd.add_argument("--resume")
        if name == "inspect":
            cmd.add_argument("live", nargs="*")
        if name in ("bind", "release"):
            cmd.add_argument("token")
            cmd.add_argument("owner")
    args = parser.parse_args()
    try:
        # The directory stays in place when the state file is atomically replaced.
        fd = os.open(args.folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            print(json.dumps(operate(args, args.folder / ".run")))
        finally:
            os.close(fd)
    except (OSError, Refusal, KeyError, ValueError, TypeError) as error:
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
