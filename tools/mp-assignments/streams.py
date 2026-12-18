"""Private task streams in the assignment register. The caller cannot select a database or stream over MCP."""

import json
import os
import re
import sqlite3
import stat
import time
from contextlib import closing
from pathlib import Path


def prepare(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS task_events(
            stream TEXT NOT NULL, seq INTEGER NOT NULL, at TEXT NOT NULL, kind TEXT NOT NULL,
            payload TEXT NOT NULL, PRIMARY KEY(stream,seq));
        CREATE TRIGGER IF NOT EXISTS keep_task_events BEFORE DELETE ON task_events
            BEGIN SELECT RAISE(ABORT,'append only'); END;
        CREATE TRIGGER IF NOT EXISTS immutable_task_events BEFORE UPDATE ON task_events
            BEGIN SELECT RAISE(ABORT,'append only'); END;
    """)


def private(path):
    info = path.lstat()
    return (
        path.is_absolute()
        and stat.S_ISREG(info.st_mode)
        and info.st_uid == os.getuid()
        and stat.S_IMODE(info.st_mode) == 0o600
    )


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


def grant(path, write=False):
    try:
        if not path.is_absolute():
            raise ValueError
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
                raise ValueError
            g = json.load(f, object_pairs_hook=unique)
        if not isinstance(g, dict) or g.keys() - {"database", "stream", "write", "expires_at"}:
            raise ValueError
        if type(g["write"]) is not bool or (write and not g["write"]):
            raise ValueError
        if not re.fullmatch("[a-zA-Z0-9_-]{1,80}", g["stream"]) or not Path(g["database"]).is_absolute():
            raise ValueError
        expires = g.get("expires_at", 2**63 - 1)
        if type(expires) is not int or not 0 <= expires < 2**63:
            raise ValueError
    except (OSError, KeyError, TypeError, ValueError):
        raise ValueError("access denied") from None
    if expires <= time.time():
        raise ValueError("access expired")
    return g


def enroll(database, name, path):
    """Local operator setup only. Refuse to create a new assignment register or replace a grant."""
    if not re.fullmatch("[a-zA-Z0-9_-]{1,80}", name) or not private(database) or not path.is_absolute():
        raise ValueError("invalid stream settings")
    with closing(sqlite3.connect(database.as_uri() + "?mode=rw", uri=True)) as conn:
        if conn.execute("SELECT kind FROM events WHERE seq=1").fetchone() != ("TrackingStarted",):
            raise ValueError("invalid assignment register")
        prepare(conn)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("x") as f:
        os.fchmod(f.fileno(), 0o600)
        json.dump(dict(stream=name, database=str(database), write=True), f)


def reject_constant(value):
    raise ValueError("invalid JSON constant")


def object_payload(value):
    if not isinstance(value, str):
        return False
    try:
        return isinstance(json.loads(value, parse_constant=reject_constant), dict)
    except ValueError:
        return False


def valid(event):
    return (
        isinstance(event, dict)
        and event.keys() == {"type", "at", "data"}
        and object_payload(event["data"])
        and isinstance(event["type"], str)
        and re.fullmatch("[A-Za-z][A-Za-z0-9_]{0,79}", event["type"])
        and isinstance(event["at"], str)
        and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", event["at"], re.ASCII)
    )


def encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)


def load(conn, name):
    rows = conn.execute("SELECT seq,at,kind,payload FROM task_events WHERE stream=? ORDER BY seq", (name,))
    events = []
    try:
        for seq, at, kind, payload in rows:
            event = dict(at=at, type=kind, data=payload)
            if seq != len(events) + 1 or not valid(event):
                raise ValueError
            events.append(event)
    except (TypeError, ValueError):
        raise ValueError("invalid stream") from None
    return events


def access(path, bound, batch=None):
    write = batch is not None
    g = grant(path, write)
    database = Path(g["database"])
    try:
        if not private(database):
            raise ValueError("register unavailable")
        identity = (g["stream"], database, database.stat().st_dev, database.stat().st_ino)
        if bound.setdefault("target", identity) != identity:
            raise ValueError("access denied")
        uri = database.as_uri() + ("?mode=rw" if write else "?mode=ro")
        with closing(sqlite3.connect(uri, uri=True, timeout=8)) as conn, conn:
            if write:
                conn.execute("BEGIN IMMEDIATE")
            if (
                g != grant(path, write)
                or not private(database)
                or identity[2:] != (database.stat().st_dev, database.stat().st_ino)
            ):
                raise ValueError("access denied")
            rows = load(conn, g["stream"])
            if not write:
                if grant(path) != g:
                    raise ValueError("access denied")
                return dict(version=len(rows), events=[dict(seq=i, **r) for i, r in enumerate(rows, 1)])
            expected, events = batch
            if (
                type(expected) is not int
                or not 0 <= expected < 2**63
                or not isinstance(events, list)
                or not 1 <= len(events) <= 10000
                or not all(map(valid, events))
            ):
                raise ValueError("invalid batch")
            end = expected + len(events)
            if expected == len(rows):
                inserted = conn.executemany(
                    "INSERT INTO task_events(stream,seq,at,kind,payload) VALUES(?,?,?,?,?)",
                    [(g["stream"], i, r["at"], r["type"], r["data"]) for i, r in enumerate(events, expected + 1)],
                )
                if inserted.rowcount != len(events):
                    raise ValueError("register unavailable")
            elif rows[expected:end] != events:
                raise ValueError("version conflict")
            return dict(version=end)
    except (OSError, sqlite3.Error):
        raise ValueError("register unavailable") from None


def serve(path):
    import asyncio

    from mcp import types
    from mcp.server import Server
    from mcp.server.stdio import stdio_server

    # No public desktop or reviewer tools in this process. The launch grant fixes its target.
    bound = {}
    server = Server("mp assignments")

    @server.list_tools()
    async def tools():
        schema = dict(type="object", additionalProperties=False)
        return [
            types.Tool(name="mp_stream_read", inputSchema={**schema, "properties": {}}),
            types.Tool(
                name="mp_stream_append",
                inputSchema={
                    **schema,
                    "required": ["expected", "events"],
                    "properties": {
                        "expected": {"type": "integer", "minimum": 0},
                        "events": {"type": "array", "items": {"type": "object"}},
                    },
                },
            ),
        ]

    @server.call_tool(validate_input=False)
    async def call(name, arguments):
        if name == "mp_stream_read" and not arguments:
            result = access(path, bound)
        elif name == "mp_stream_append" and arguments.keys() == {"expected", "events"}:
            result = access(path, bound, (arguments["expected"], arguments["events"]))
        else:
            raise ValueError("invalid batch")
        return [types.TextContent(type="text", text=encode(result))]

    async def run():
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())

    asyncio.run(run())
