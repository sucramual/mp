"""A task must keep its receipts and never fall back to writing the old database."""

import json
import sqlite3
import unittest
from contextlib import closing

from test_settings import START, IsolatedTask


class Migration(IsolatedTask, unittest.TestCase):
    def test_one_shared_stream_keeps_the_original_sequence(self):
        self.db.parent.mkdir(exist_ok=True)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY, at TEXT, kind TEXT, payload TEXT)")
            conn.execute("INSERT INTO events VALUES (1, ?, 'PilotStarted', ?)", (START, json.dumps({"start": START})))
            conn.execute(
                "INSERT INTO events VALUES (2, ?, 'SourceBlocked', ?)",
                (START, json.dumps(dict(source="worker", reason="missing"))),
            )
        self.pin()
        before = self.db.read_bytes()
        for op in ["migrate", "migrate", "begin", "history"]:
            result = self.invoke(op)
            self.assertEqual(result.returncode, 0, result.stderr)
        events = json.loads(result.stdout)["events"]
        self.assertEqual(
            [(e["seq"], e["type"]) for e in events],
            [(1, "PilotStarted"), (2, "SourceBlocked"), (3, "TargetBound"), (4, "AttemptStarted")],
        )
        self.assertEqual(events[0]["at"], START)
        self.assertEqual(events[1]["data"], dict(source="worker", reason="missing"))
        self.assertEqual(self.db.read_bytes(), before)
        with closing(sqlite3.connect(self.root / "assignments.db")) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM task_events").fetchone(), (4,))
            self.assertEqual(conn.execute("SELECT kind FROM events").fetchall(), [("TrackingStarted",)])

    def test_migrated_start_only_archive_binds_target(self):
        from test_settings import write_settings

        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY, at TEXT, kind TEXT, payload TEXT)")
            conn.execute("INSERT INTO events VALUES (1, ?, 'PilotStarted', ?)", (START, json.dumps({"start": START})))
        self.pin()
        migrated = self.invoke("migrate")
        self.assertEqual(migrated.returncode, 0, migrated.stderr)
        write_settings(self.root, repository="example/other")
        read = self.invoke("status")
        self.assertNotEqual(read.returncode, 0)
        self.assertIn("target mismatch", read.stderr)
        self.assertFalse(self.report.exists())

    def test_wrong_target_cannot_claim_an_unbound_archive(self):
        from test_settings import write_settings

        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY, at TEXT, kind TEXT, payload TEXT)")
            conn.execute("INSERT INTO events VALUES (1, ?, 'PilotStarted', ?)", (START, json.dumps({"start": START})))
        self.pin()
        write_settings(self.root, repository="example/other")
        failed = self.invoke("migrate")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("archive mismatch", failed.stderr)
        with closing(sqlite3.connect(self.root / "assignments.db")) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM task_events").fetchone(), (0,))
        self.assertFalse(self.report.exists())

    def test_unrenderable_history_cannot_be_imported(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY, at TEXT, kind TEXT, payload TEXT)")
            db.execute("INSERT INTO events VALUES (1, ?, 'PilotStarted', ?)", (START, json.dumps({"start": START})))
            db.execute(
                "INSERT INTO events VALUES (2, ?, 'ScanCompleted', ?)",
                (START, json.dumps({"end": "bad-date", "digest": "x"})),
            )
        self.pin()
        result = self.invoke("migrate")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid archive", result.stderr)
        with closing(sqlite3.connect(self.root / "assignments.db")) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM task_events").fetchone(), (0,))
        self.assertFalse(self.report.exists())
