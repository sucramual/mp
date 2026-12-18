"""Exercise the private Rust task server over MCP stdio."""

import asyncio
import json
import os
import signal
import sqlite3
import tempfile
import unittest
from contextlib import closing
from itertools import count
from pathlib import Path
from unittest.mock import patch

from test_mcp import BIN, command


def pack(event):
    return dict(event, data=json.dumps(event["data"], sort_keys=True, separators=(",", ":"), allow_nan=False))


def unpack(view):
    for event in view.get("events", []):
        event["data"] = json.loads(event["data"])
    return view


def event(label):
    return dict(at="2026-01-01T12:00:00Z", type="Observed", data=dict(label=label, note="secret"))


def history(*events):
    return dict(version=len(events), events=[dict(seq=i, **e) for i, e in enumerate(events, 1)])


class Stream(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HOME=str(self.home)))
        command("init", None, "--after", "2026-01-01T00:00:00Z")
        self.path = self.home / ".local/state/mp-assignments/events.sqlite3"
        self.db = self.enterContext(closing(sqlite3.connect(self.path)))
        self.ids = count(1)

    def grant(self, name="preview", **changes):
        grant = self.home / f"{name}.json"
        grant.touch(mode=0o600)
        grant.write_text(json.dumps(dict(database=str(self.path), stream=name, write=True) | changes))
        return grant

    async def stop(self, process):
        if process.returncode is None:
            process.kill()
        out, err = await asyncio.wait_for(process.communicate(), 5)
        self.assertNotIn(b"secret", err)
        self.assertIn(process.returncode, (0, -signal.SIGKILL), err)
        return out

    async def start(self, grant):
        process = await asyncio.create_subprocess_exec(
            BIN,
            "--task",
            grant,
            cwd=self.home,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        self.addAsyncCleanup(self.stop, process)
        params = dict(protocolVersion="2025-11-25", capabilities={}, clientInfo=dict(name="test", version="1"))
        request_id = next(self.ids)
        self.send(process, method="initialize", id=request_id, params=params)
        await self.result(process, request_id)
        self.send(process, method="notifications/initialized")
        return process

    def send(self, process, **message):
        process.stdin.write((json.dumps(dict(jsonrpc="2.0", **message)) + "\n").encode())

    async def result(self, process, request_id):
        line = await asyncio.wait_for(process.stdout.readline(), 15)
        self.assertTrue(line, "server closed stdout")
        response = json.loads(line)
        self.assertEqual(response["id"], request_id)
        self.assertIn("result", response)
        return response["result"]

    def submit(self, process, **arguments):
        name = "mp_stream_append" if "events" in arguments else "mp_stream_read"
        if "events" in arguments:
            arguments["events"] = [pack(item) for item in arguments["events"]]
        params = dict(name=name, arguments=arguments)
        request_id = next(self.ids)
        self.send(process, method="tools/call", id=request_id, params=params)
        return request_id

    def check(self, result, error=None):
        self.assertEqual(result.get("isError", False), error is not None, result)
        text = result["content"][0]["text"]
        if error:
            self.assertIn(error, text)
            self.assertNotIn("secret", json.dumps(result))
            self.assertNotIn(str(self.home), json.dumps(result))
        else:
            return unpack(json.loads(text))

    async def call(self, process, error=None, **arguments):
        request_id = self.submit(process, **arguments)
        return self.check(await self.result(process, request_id), error)

    async def test_killed_during_commit(self):
        grant = self.grant()
        server = await self.start(grant)
        seed = event("seed")
        batch = [event("first"), event("second")]
        self.assertEqual(await self.call(server, expected=0, events=[seed]), {"version": 1})

        # Hold a reader so SQLite cannot commit. Wait for the writer's rollback
        # journal to prove it has begun changing data before killing the server.
        journal = self.path.with_name(self.path.name + "-journal")
        self.assertFalse(journal.exists())
        self.db.execute("BEGIN")
        self.assertEqual(self.db.execute("SELECT count(*) FROM task_events").fetchone(), (1,))
        self.submit(server, expected=1, events=batch)
        async with asyncio.timeout(4):
            while not journal.exists() or journal.stat().st_size == 0:
                await asyncio.sleep(0.005)
        self.assertEqual(await self.stop(server), b"")
        self.assertEqual(server.returncode, -signal.SIGKILL)
        self.db.rollback()
        self.assertEqual(self.db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
        restarted = await self.start(grant)
        self.assertEqual(await self.call(restarted), history(seed))
        # Lose the reply after a successful commit. The next process must
        # recognize the retry from durable state alone.
        self.submit(restarted, expected=1, events=batch)
        async with asyncio.timeout(4):
            while self.db.execute("SELECT count(*) FROM task_events").fetchone() != (3,):
                await asyncio.sleep(0.005)
        await self.stop(restarted)
        self.assertEqual(restarted.returncode, -signal.SIGKILL)
        retry = await self.start(grant)
        self.assertEqual(await self.call(retry, expected=1, events=batch), {"version": 3})
        self.assertEqual(await self.call(retry), history(seed, *batch))

    async def test_two_writers_and_delayed_retry(self):
        grant = self.grant()
        servers = await asyncio.gather(self.start(grant), self.start(grant))
        events = [event("left"), event("right")]
        # Queue both writes against the same version before either can commit.
        self.db.execute("BEGIN IMMEDIATE")
        requests = [self.submit(p, expected=0, events=[e]) for p, e in zip(servers, events, strict=True)]
        self.db.rollback()
        replies = await asyncio.gather(*(self.result(p, i) for p, i in zip(servers, requests, strict=True)))
        winner, other = (1, 0) if replies[0].get("isError") else (0, 1)
        self.assertEqual(self.check(replies[winner]), {"version": 1})
        self.check(replies[other], "version conflict")
        first, second = events[winner], events[other]
        self.assertEqual(await self.call(servers[other]), history(first))
        self.assertEqual(await self.call(servers[other], expected=1, events=[second]), {"version": 2})
        retry = dict(first, data=dict(reversed(first["data"].items())))
        self.assertEqual(await self.call(servers[other], expected=0, events=[retry]), {"version": 1})
        self.assertEqual(await self.call(servers[winner]), history(first, second))

    async def test_grant_rechecked_for_each_request(self):
        grant = self.grant()
        server = await self.start(grant)
        seed = event("seed")
        self.assertEqual(await self.call(server, expected=0, events=[seed]), {"version": 1})
        before = self.db.execute("SELECT * FROM task_events").fetchall()
        grant.chmod(0o400)
        await self.call(server, "access denied")
        await self.call(server, "access denied", expected=1, events=[event("wrong mode")])
        self.assertEqual(self.db.execute("SELECT * FROM task_events").fetchall(), before)
        grant.chmod(0o600)
        self.grant(write=False)
        self.assertEqual(await self.call(server), history(seed))
        await self.call(server, "access denied", expected=1, events=[event("read-only")])
        self.assertEqual(self.db.execute("SELECT * FROM task_events").fetchall(), before)
        self.grant(expires_at=1)
        await self.call(server, "access expired")
        await self.call(server, "access expired", expected=1, events=[event("expired")])
        self.assertEqual(self.db.execute("SELECT * FROM task_events").fetchall(), before)
        grant.unlink()
        await self.call(server, "access denied")
        await self.call(server, "access denied", expected=1, events=[event("revoked")])
        self.assertEqual(self.db.execute("SELECT * FROM task_events").fetchall(), before)

    async def test_invalid_batch_and_separate_streams(self):
        left, right = await asyncio.gather(self.start(self.grant("left")), self.start(self.grant("right")))
        first, second = event("left"), event("right")
        self.assertEqual(await self.call(left, expected=0, events=[first]), {"version": 1})
        self.assertEqual(await self.call(right), history())
        await self.call(right, "invalid batch", stream="left")
        await self.call(right, "invalid batch", stream="left", expected=0, events=[second])
        self.assertEqual(await self.call(right), history())
        invalid = dict(second, type="not valid")
        await self.call(right, "invalid batch", expected=0, events=[second, invalid])
        self.assertEqual(await self.call(right), history())
        self.assertEqual(await self.call(right, expected=0, events=[second]), {"version": 1})
        self.assertEqual(await self.call(left), history(first))
        self.assertEqual(await self.call(right), history(second))
        self.grant("left", stream="right")
        await self.call(left, "access denied")
        await self.call(left, "access denied", expected=1, events=[first])
        self.assertEqual(await self.call(right), history(second))
        self.assertEqual(self.db.execute("SELECT count(*) FROM task_events").fetchone(), (2,))
        self.assertEqual(self.db.execute("SELECT kind FROM events").fetchall(), [("TrackingStarted",)])

    async def test_second_insert_failure_rolls_back_batch(self):
        server = await self.start(self.grant())
        batch = [event("first"), event("second")]
        self.db.execute("""
            CREATE TRIGGER reject_second BEFORE INSERT ON task_events WHEN NEW.seq = 2
            BEGIN SELECT RAISE(ABORT, 'secret cause'); END
        """)
        await self.call(server, "register unavailable", expected=0, events=batch)
        self.assertEqual(await self.call(server), history())
        self.db.execute("DROP TRIGGER reject_second")
        self.assertEqual(await self.call(server, expected=0, events=batch), {"version": 2})
        self.assertEqual(await self.call(server), history(*batch))

    async def test_ignored_row_is_not_a_receipt(self):
        server = await self.start(self.grant())
        self.db.execute("""
            CREATE TRIGGER ignore_second BEFORE INSERT ON task_events WHEN NEW.seq = 2
            BEGIN SELECT RAISE(IGNORE); END
        """)
        await self.call(server, "register unavailable", expected=0, events=[event("one"), event("two")])
        self.assertEqual(await self.call(server), history())

    async def test_conflicting_grant_is_denied(self):
        grant = self.grant(write=False)
        grant.write_text(grant.read_text()[:-1] + ', "write":true}')
        server = await self.start(grant)
        await self.call(server, "access denied", expected=0, events=[event("forbidden")])
        self.assertEqual(self.db.execute("SELECT count(*) FROM task_events").fetchone(), (0,))

    async def test_nested_ids_and_reserved_names_round_trip(self):
        server = await self.start(self.grant())
        item = event({"$serde_json::private::Number": "5"})
        large = event(2**80 + 1)
        self.assertEqual(await self.call(server, expected=0, events=[item, large]), {"version": 2})
        self.assertEqual(await self.call(server), history(item, large))

    async def test_invalid_json_does_not_poison_replay(self):
        server = await self.start(self.grant())
        request_id = next(self.ids)
        entry = dict(event("bad"), data='{"bad":NaN}')
        self.send(
            server,
            method="tools/call",
            id=request_id,
            params={"name": "mp_stream_append", "arguments": {"expected": 0, "events": [entry]}},
        )
        self.check(await self.result(server, request_id), "invalid batch")
        self.assertEqual(await self.call(server), history())
