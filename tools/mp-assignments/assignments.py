"""One local assignment stream. Only transcript lookup data is disposable."""

import json
import os
import re
import sqlite3
import subprocess
from contextlib import closing, contextmanager
from pathlib import Path

import actions
import capture
import measurements as metrics
import streams
from measurements import PIN, now, require


def database():
    configured = actions.settings().get("database")
    path = Path(configured) if configured else Path.home() / ".local/state/mp-assignments/events.sqlite3"
    require(path.is_absolute() and not path.is_symlink(), "invalid database path")
    return path


def emit(conn, kind, record, key=None):
    conn.execute(
        "INSERT INTO events(at,kind,payload,dedupe) VALUES(?,?,?,?) ON CONFLICT(dedupe) DO NOTHING",
        (now(), kind, json.dumps(record, sort_keys=True, allow_nan=False), key),
    )


def initialize(after):
    stamp = capture.utc(after)
    require(stamp <= now(), "future start")
    path = database()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(not path.parent.stat().st_mode & 0o077, "use a private state directory")
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript("""
        CREATE TABLE events(seq INTEGER PRIMARY KEY,at TEXT NOT NULL,kind TEXT NOT NULL,
                            payload TEXT NOT NULL,dedupe TEXT UNIQUE);
        CREATE TRIGGER immutable BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT,'append only'); END;
        CREATE TRIGGER retained BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT,'append only'); END;
        CREATE TABLE cache(id INTEGER PRIMARY KEY,data TEXT NOT NULL);
        """)
        streams.prepare(conn)
        emit(conn, "TrackingStarted", dict(after=stamp, **PIN))
    return dict(after=stamp, **PIN)


def replay(conn):
    state = dict(
        signals={},
        reviews={},
        events=[],
        missed={},
        schedules=[],
        steps={},
        checkpoints={},
        versions={},
        files={},
        gaps=[],
        seq=0,
    )
    for seq, at, kind, payload in conn.execute("SELECT seq,at,kind,payload FROM events ORDER BY seq"):
        require(seq == state["seq"] + 1 and (seq == 1) == (kind == "TrackingStarted"), "invalid sequence")
        state["seq"] = seq
        r = json.loads(payload)
        if kind == "TrackingStarted":
            require(all(r[k] == v for k, v in PIN.items()), "wrong metrics version")
            state.update(r, created=at)
        elif kind == "InputObserved":
            state["signals"][r["id"]] = r
        elif kind in ("AssignmentStarted", "ReviewRecorded", "InputLinked", "InputExcluded"):
            if kind == "InputLinked":
                source, target = r["id"], r["parent"]
                for step, record in state["steps"].pop(source, {}).items():
                    steps = state["steps"].setdefault(target, {})
                    if step in steps:
                        step = f"{source}:{step}"
                    record["request"]["assignment"] = target
                    steps[step] = record
                if previous := state["checkpoints"].pop(source, None):
                    current = state["checkpoints"].get(target, {})
                    latest = max((previous, current), key=lambda item: item.get("seq", 0))
                    state["checkpoints"][target] = {
                        **latest,
                        "assignment": target,
                        "revision": previous["revision"] + current.get("revision", 0),
                    }
            state["reviews"][r["id"]] = r
            state["events"].append(dict(at=at, review=r, **PIN))
        elif kind == "ScheduleGap":
            state["missed"][r["id"]] = r
        elif kind == "ScheduleObserved":
            state["schedules"].append(r)
        elif kind == "ScanCompleted":
            state["versions"].update(r["versions"])
            for session in r["removed"]:
                state["versions"].pop(session, None)
            state.update(gaps=r["gaps"], files=r["files"], scanned=at)
        elif kind == "ComparisonRecorded":
            state["reported"] = r
        elif kind == "CheckpointSaved":
            state["checkpoints"][r["assignment"]] = dict(r, seq=seq)
        elif kind in ("ActionReserved", "ActionFinished"):
            original = r["request"]["assignment"]
            target = state["reviews"].get(original, {}).get("parent", original)
            steps = state["steps"].setdefault(target, {})
            step = r["request"]["step"]
            r["request"]["assignment"] = target
            steps[f"{original}:{step}" if f"{original}:{step}" in steps else step] = r
        elif kind not in ("TurnObserved", "AccessChecked"):
            raise ValueError("unknown event")
    require(state["seq"], "empty register")
    return state


@contextmanager
def transaction():
    path = database()
    require(path.is_file(), "missing assignment register")
    require(not path.stat().st_mode & 0o077, "private database required")
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=8)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        yield conn, replay(conn)


def cache(conn):
    row = conn.execute("SELECT data FROM cache WHERE id=1").fetchone()
    return json.loads(row[0]) if row else {}


def scan(conn, state):
    sources, seen, versions, gaps, files = capture.discover(Path.home(), state["after"], cache(conn))
    for key, item in sorted(seen.items(), key=lambda pair: (pair[1]["at"], pair[0])):
        if key not in state["signals"]:
            emit(conn, "InputObserved", dict(**item, **PIN, seen=now()), "input:" + key)
        elif any(state["signals"][key][k] != item[k] for k in ("at", "provider", "session", "signal")):
            gaps.append("Changed identity " + key)
    for key in state["signals"].keys() - seen.keys():
        if key not in state["reviews"] or state["reviews"][key].get("outcome") in ("Blocked", "Unfinished", "Unknown"):
            gaps.append("Source missing for " + key)
    tasks, missing = capture.schedules(Path.home())
    if not state["schedules"] or any(
        state["schedules"][-1][k] != v for k, v in (("tasks", tasks), ("unknown", missing))
    ):
        emit(conn, "ScheduleObserved", dict(at=now(), tasks=tasks, unknown=missing))
    emit(
        conn,
        "ScanCompleted",
        dict(
            files=files,
            gaps=sorted(set(gaps)),
            versions={s: v for s, v in versions.items() if state["versions"].get(s) != v},
            removed=sorted(state["versions"].keys() - versions.keys()),
        ),
    )
    conn.execute("INSERT OR REPLACE INTO cache VALUES(1,?)", (json.dumps(sources),))


def review(conn, state, rows):
    old = state["reviews"].copy()
    metrics.apply(state, rows)
    for row in rows:
        key = row["id"]
        if row["kind"] in ("gap", "resolved"):
            emit(conn, "ScheduleGap", dict(id=key, **state["missed"][key]))
            continue
        if row == old.get(key):
            continue
        kind = {"continue": "InputLinked", "exclude": "InputExcluded"}.get(row["kind"], "AssignmentStarted")
        emit(conn, "ReviewRecorded" if key in old else kind, row)


def validate(state, key):
    require(key in state["signals"], "unknown input")
    item = state["reviews"].get(key, {})
    require(item.get("kind") != "exclude", "excluded input")
    return item.get("parent", key)


def perform(req):
    require(
        set(req) <= {"assignment", "step", "repository", "number", "action"}
        and re.fullmatch(r"[\w.-]{1,96}", req["step"], re.ASCII),
        "invalid request",
    )
    with transaction() as (conn, state):
        key = validate(state, req["assignment"])
        alias = f"{req['assignment']}:{req['step']}"
        req = dict(req, assignment=key)
        slots = state["steps"].get(key, {})
        slot = slots.get(alias, slots.get(req["step"]))
        if slot:
            require(slot["request"] == req, "step belongs to a different request")
            require(
                alias not in slots or slot["result"]["state"] != "blocked", "use a fresh step after a name collision"
            )
            if slot["result"]["state"] != "blocked":
                return slot["result"]
        if not actions.permitted(req):
            denied = dict(state="denied", reason="outside configured scope")
            emit(conn, "ActionFinished", dict(request=req, result=denied))
            return denied
        # Commit before external work. Never automatically repeat an ambiguous operation.
        emit(conn, "ActionReserved", dict(request=req, result=dict(state="interrupted")))
    access = actions.credentials(["gh"], "0s")
    with transaction() as (conn, state):
        emit(conn, "AccessChecked", dict(assignment=key, step=req["step"], **access))
    result = dict(state="blocked", reason=access["providers"]["gh"] if not access["ok"] else "unavailable")
    if access["ok"]:
        try:
            if actions.permitted(req):
                result = actions.read(req)
            else:
                result = dict(state="denied", reason="scope changed")
        except (ValueError, KeyError, TypeError, OSError, subprocess.TimeoutExpired):
            result = dict(state="blocked", reason="unverified")
    with transaction() as (conn, state):
        emit(conn, "ActionFinished", dict(request=req, result=result))
    return result


def execute(op, data=None):
    data = {} if data is None else data
    if op == "execute":
        return perform(data)
    if op == "preflight":
        with transaction() as (_, state):
            key = validate(state, data["assignment"])
        result = actions.credentials(data["required"], data["horizon"])
        with transaction() as (conn, state):
            emit(conn, "AccessChecked", dict(assignment=key, horizon=data["horizon"], **result))
        return result
    with transaction() as (conn, state):
        if op == "history":
            after = data.get("after", 0)
            require(type(after) is int and after >= 0, "invalid sequence number")
            rows = conn.execute("SELECT seq,at,kind FROM events WHERE seq>? ORDER BY seq LIMIT 100", (after,))
            return dict(events=[dict(seq=i, at=t, kind=k) for i, t, k in rows], through=state["seq"])
        if op == "observe":
            require(
                set(data) == {"provider", "session", "phase", "key"}
                and data["provider"] in ("Claude", "Codex")
                and data["phase"] in ("UserPromptSubmit", "Stop")
                and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,160}", data["session"])
                and re.fullmatch("[0-9a-f]{64}", data["key"]),
                "invalid observation",
            )
            emit(conn, "TurnObserved", data, "turn:" + capture.digest(json.dumps(data, sort_keys=True).encode()))
            if conn.execute("SELECT changes()").fetchone()[0]:
                scan(conn, state)
            return dict(recorded=True)
        if op in ("scan", "reported", "reconcile"):
            scan(conn, state)
            state = replay(conn)
        if op == "review":
            for row in data["changes"]:
                if row["id"] in state["signals"]:
                    observed = data.get("expected", state["versions"])
                    for session, stamp in metrics.stamps(state, row["id"]).items():
                        require(observed.get(session) == stamp, "evidence changed, rescan and review again")
            review(conn, state, data["changes"])
            state = replay(conn)
        if op == "reported":
            view = metrics.status(state)
            require(view["ready"], "comparison not ready")
            emit(conn, "ComparisonRecorded", dict(at=now(), members=view["members"], cutoff=state["scanned"]))
            state = replay(conn)
        if op in ("status", "reconcile"):
            info = metrics.status(state)
            recent = sorted(state["signals"].values(), key=lambda s: s["at"], reverse=True)
            session = data.get("session")
            return dict(
                **PIN,
                through=state["seq"],
                all=info["all"],
                pending=len(info["pending"]),
                gaps=len(info["gaps"]),
                missed=sum(item["kind"] == "gap" for item in state["missed"].values()),
                inputs=[
                    {
                        **{k: item[k] for k in ("id", "at", "provider", "signal")},
                        "assignment": state["reviews"].get(item["id"], {}).get("parent", item["id"]),
                    }
                    for item in recent
                    if (not session or item["session"] == session)
                    and state["reviews"].get(item["id"], {}).get("kind") != "exclude"
                ][:20],
            )
        if op in ("resume", "checkpoint"):
            key = validate(state, data["assignment"])
            if op == "checkpoint":
                require(
                    set(data) == {"assignment", "next_step", "evidence", "expected"}
                    and all(
                        isinstance(data[k], str) and 0 < len(data[k].strip()) <= 280 for k in ("next_step", "evidence")
                    ),
                    "invalid checkpoint",
                )
                current = state["checkpoints"].get(key, {})
                require(current.get("revision", 0) == data["expected"], "stale checkpoint")
                row = dict(
                    assignment=key,
                    next_step=data["next_step"],
                    evidence=data["evidence"],
                    revision=data["expected"] + 1,
                )
                emit(conn, "CheckpointSaved", row)
                return row
            return dict(
                assignment=key,
                checkpoint=state["checkpoints"].get(key),
                steps={k: v["result"] for k, v in state["steps"].get(key, {}).items()},
                outcome=state["reviews"].get(key, {}).get("outcome"),
                **PIN,
            )
        require(op in ("scan", "snapshot", "review", "reported"), "unknown operation")
        return dict(**state, sources=cache(conn))
