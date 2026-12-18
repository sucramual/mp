"""Keep the test ledger and its settings outside the program directory."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import monitor

START = "2026-12-09T15:00:00Z"


def prepare_stream(root):
    from unittest.mock import patch

    import assignments
    import streams

    assert monitor.SHARED == Path(streams.__file__).parent
    target = root / "assignments.db"
    with patch.object(assignments, "database", return_value=target):
        assignments.initialize("2026-01-01T00:00:00Z")
    streams.enroll(target, "preview", root / "state" / "preview.stream.json")


def write_settings(root, **changes):
    config = root / "preview.json"
    values = dict(
        repository="example/app",
        workflow="preview.yml",
        preview_host="preview.example.org",
        start=START,
        database=str(root / "state" / "events.db"),
        report=str(root / "report.md"),
    )
    config.write_text(json.dumps(values | changes))
    config.chmod(0o600)
    return str(config)


class IsolatedTask:
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        prepare_stream(self.root)
        self.db = self.root / "state" / "events.db"
        self.report = self.root / "report.md"
        self.env = dict(os.environ, MP_PREVIEW_CONFIG=write_settings(self.root), HOME=str(self.root))

    def pin(self):
        pin = self.db.with_suffix(".migration.json")
        mapping = dict(
            sha256=hashlib.sha256(self.db.read_bytes()).hexdigest(),
            target=dict(
                start=START, repository="example/app", workflow="preview.yml", preview_host="preview.example.org"
            ),
        )
        pin.write_text(json.dumps(mapping))
        pin.chmod(0o600)

    def invoke(self, op):
        return subprocess.run(
            [sys.executable, "-B", str(Path(__file__).with_name("client.py")), op],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=15,
        )


class SettingsTests(IsolatedTask, unittest.TestCase):
    def test_changed_target_cannot_read_history_add_events_or_republish(self):
        init = self.invoke("init")
        self.assertEqual(init.returncode, 0, init.stderr)
        write_settings(self.root, repository="example/other")
        for op in ("history", "begin"):
            with self.subTest(op=op):
                result = self.invoke(op)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("target mismatch", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual(result.stdout, "")
        with closing(sqlite3.connect(self.root / "assignments.db")) as db:
            self.assertEqual(db.execute("SELECT kind FROM task_events").fetchall(), [("PilotStarted",)])
        self.assertFalse(self.report.exists())

    def test_client_rejects_report_over_database_before_init(self):
        write_settings(self.root, report=str(self.db))
        result = self.invoke("init")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("distinct", result.stderr)
        self.assertFalse(self.db.exists())

    def test_missing_start_event_cannot_publish(self):
        self.db.parent.mkdir(exist_ok=True)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY, at TEXT, kind TEXT, payload TEXT)")
            payload = json.dumps(dict(source="github", reason="Missing read"))
            db.execute("INSERT INTO events VALUES (1, ?, 'SourceBlocked', ?)", (START, payload))
        result = self.invoke("migrate")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing initialization event", result.stderr)
        self.assertFalse(self.report.exists())

    def test_replay_preexisting_ledger_via_default_settings(self):
        default = self.root / ".config/mp/preview.json"
        default.parent.mkdir(parents=True)
        Path(self.env.pop("MP_PREVIEW_CONFIG")).rename(default)
        self.db.parent.mkdir(exist_ok=True)
        payload = json.dumps({"start": START})
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY, at TEXT, kind TEXT, payload TEXT)")
            db.execute("INSERT INTO events VALUES (1, ?, 'PilotStarted', ?)", (START, payload))
        self.pin()
        migrated = self.invoke("migrate")
        self.assertEqual(migrated.returncode, 0, migrated.stderr)
        result = self.invoke("status")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["through"], START)
        self.assertIn(START, self.report.read_text())
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT payload FROM events").fetchall(), [(payload,)])
