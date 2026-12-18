"""Bind a matrix run, reserve native workers and recover waits. The host owns native timers and workers."""

import argparse
import datetime as dt
import json
import re
import secrets
import sys
from pathlib import Path

from handoff import Refusal, read_status, wake_time, write_atomic
from matrix_stream import SERVER, Stream, grant, locked, managed, tracked


def status(folder: Path, key: str, *, take: bool = False, stream=None) -> dict:
    path = folder / f"{key}.json"
    backup = stream.notes.get(key) if stream else None
    if not path.exists() and not backup:
        return {"state": "pending"}
    row = read_status(path, dt.datetime.now(dt.UTC), include_note=take, stream=stream)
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


def summary(folder, data, stream):
    keys = data.get("outstanding", data["slots"])
    chains = {k: status(folder, k, stream=stream) for k in keys if k != "heartbeat"}
    result = {**data, "chains": chains}
    if stream:
        now = dt.datetime.now(dt.UTC)
        wakes = []
        for row in chains.values():
            if row["state"] == "waiting":
                wakes.append(wake_time(row["wake_at"]) + dt.timedelta(minutes=5))
            else:
                slow = row["state"] == "needs_you"
                wakes.append(now + dt.timedelta(minutes=240 if slow else 30))
        result["wake_at"] = min(wakes).isoformat() if wakes else None
    return result


def save(path, data, stream):
    if stream:
        stream.append("RunSaved", data)
    write_atomic(path, data)


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise Refusal("duplicate chain or check")
    return result


def operate(args, path: Path) -> dict:
    folder = path.parent
    if args.run != folder.name:
        raise Refusal("run mismatch")
    stream = None
    if args.command == "init":
        if path.exists() or any(folder.glob("*.json")):
            raise Refusal("already initialized or existing chain status")
        if args.checks is not None:
            checks = json.loads(args.checks, object_pairs_hook=unique)
            if args.chains or not isinstance(checks, dict) or not checks:
                raise Refusal("use --checks with one object keyed by chain")
            for items in checks.values():
                if (
                    not isinstance(items, dict)
                    or not items
                    or not all(k.strip() and isinstance(v, str) and v.strip() for k, v in items.items())
                ):
                    raise Refusal("each chain needs named checks")
            args.chains = list(checks)
        elif managed(folder) and (SERVER.is_file() or SERVER.is_symlink() or grant(folder).exists()):
            raise Refusal("use --checks for new Matrix runs")
        elif not args.chains:
            raise Refusal("expected chains or new run with --checks")
        if len(set(args.chains)) != len(args.chains) or not all(re.fullmatch("CH-[1-9][0-9]*", k) for k in args.chains):
            raise Refusal("expected unique CH-<number> IDs")
        slots = dict.fromkeys(args.chains)
        if args.provider == "codex" or args.checks is not None:
            slots["heartbeat"] = None
        data = {"provider": args.provider, "run": args.run, "slots": slots, "taken": {}}
        if args.checks is not None:
            stream = Stream(folder, create=True)
            data.update(outstanding=checks, finished={}, access={})
        save(path, data, stream)
        return summary(folder, data, stream) if stream else data

    if tracked(folder):
        stream = Stream(folder)
    data = stream.run if stream else json.loads(path.read_text())
    if data["provider"] != args.provider:
        raise Refusal("provider mismatch")
    if data["run"] != args.run:
        raise Refusal("run mismatch")
    slots = data["slots"]
    if args.command == "recover":
        return summary(folder, data, stream)

    key = args.key
    if key not in slots or (key == "heartbeat" and args.command in ("take", "finish")):
        raise Refusal("unknown chain")
    slot = slots[key]
    if stream and key == "heartbeat" and args.command == "reserve" and not data["outstanding"]:
        raise Refusal("inactive run")
    if (
        stream
        and args.command in ("reserve", "take", "finish")
        and key != "heartbeat"
        and key not in data["outstanding"]
    ):
        raise Refusal("inactive chain")
    if args.command == "finish":
        if not stream or args.item not in data["outstanding"][key]:
            raise Refusal("unknown check")
        if not args.reference.strip():
            raise Refusal("missing evidence or cancellation reference")
        accepted = stream.notes.get(key)
        if args.outcome == "verified" and key in data["access"]:
            raise Refusal("access blocked")
        if args.outcome == "verified" and accepted:
            if data["taken"].get(key, {}).get("accepted") != accepted["status"]["updated"]:
                raise Refusal("hand-off not claimed")
        data["finished"].setdefault(key, {})[args.item] = dict(outcome=args.outcome, reference=args.reference)
        del data["outstanding"][key][args.item]
        if not data["outstanding"][key]:
            del data["outstanding"][key]
        save(path, data, stream)
        return summary(folder, data, stream)
    if args.command == "take":
        row = status(folder, key, take=True, stream=stream)
        if row["state"] != "due":
            raise Refusal(row.get("problem", "not due"))
        access = data.setdefault("access", {})
        if args.access is None and (stream or key in access):
            raise Refusal("check access in this session before taking the proof")
        if args.access and args.access != "ok":
            notify = args.access in ("signin", "denied") and access.get(key) != args.access
            if notify or key not in access:
                access[key] = args.access
                save(path, data, stream)
            return {"action": "blocked", "notify": notify}
        restored = access.pop(key, None)
        prior = data["taken"].get(key, {})
        same = prior.get("accepted") == row["accepted"]
        if args.resume is not None:
            if not same or args.resume != prior["token"]:
                raise Refusal("stale token")
        elif same:
            if restored:
                save(path, data, stream)
            return {"action": "reconcile", "token": prior["token"]}
        if stream and not same:
            # Restore the accepted status before a claim lets later wakes trust the local file.
            write_atomic(folder / f"{key}.json", stream.notes[key]["status"])
        data["taken"][key] = {"accepted": row["accepted"], "token": secrets.token_hex(16)}
        result = {"action": "read", **row}
    elif args.command == "inspect":
        if not slot or "owner" not in slot:
            return {"action": "reconcile" if slot or args.live else "free", **(slot or {})}
        if args.live and args.live != [slot["owner"]]:
            raise Refusal("unexpected live owner")
        return {"action": "keep" if args.live else "verify-stop", **slot}
    elif args.command == "reserve":
        if key != "heartbeat" and status(folder, key, stream=stream)["state"] in (
            "invalid",
            "waiting",
            "due",
            "closed",
        ):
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
    save(path, data, stream)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("provider", choices=["claude", "codex"])
    parser.add_argument("run")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init")
    init.add_argument("chains", nargs="*")
    init.add_argument("--checks")
    finish = commands.add_parser("finish")
    finish.add_argument("key")
    finish.add_argument("item")
    finish.add_argument("outcome", choices=["verified", "cancelled"])
    finish.add_argument("reference")
    commands.add_parser("recover")
    for name in ("reserve", "inspect", "bind", "release", "take"):
        cmd = commands.add_parser(name)
        cmd.add_argument("key")
        if name == "take":
            cmd.add_argument("--resume")
            cmd.add_argument("--access", choices=["ok", "signin", "denied", "outage"])
        if name == "inspect":
            cmd.add_argument("live", nargs="*")
        if name in ("bind", "release"):
            cmd.add_argument("token")
            cmd.add_argument("owner")
    args = parser.parse_args()
    try:
        # The directory stays in place when the state file is atomically replaced.
        if (
            not args.folder.exists()
            and managed(args.folder)
            and args.command != "init"
            and grant(args.folder).is_file()
        ):
            args.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with locked(args.folder):
            print(json.dumps(operate(args, args.folder / ".run")))
    except (OSError, Refusal, KeyError, ValueError, TypeError) as error:
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
