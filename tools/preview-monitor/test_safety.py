"""Test retries that cross process boundaries and changes in upstream evidence."""

import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import collect
import ledger
from monitor import open_monitor
from settings import settings
from test_collect import run_row
from test_pilot import BAD, END, GOOD, NOW, PROOF, REFUSAL, SCAN, START
from test_settings import prepare_stream, write_settings


class Safety(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.report = root / "report.md"
        prepare_stream(root)
        self.db = root / "assignments.db"
        self.enterContext(patch.dict(os.environ, MP_PREVIEW_CONFIG=write_settings(root)))
        settings.cache_clear()
        self.addCleanup(settings.cache_clear)
        self.enterContext(patch.object(ledger, "now", return_value="2026-12-21T12:00:00Z"))
        self.task = self.enterContext(open_monitor())
        self.task.initialize()
        self.task.execute("scan", SCAN)

    def test_same_command_at_once_persists_one_event_even_if_report_write_fails(self):
        before = self.task.execute("status")
        with patch.object(ledger, "publish", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                self.task.execute("finding", REFUSAL)
        with ThreadPoolExecutor(max_workers=4) as pool:
            views = list(pool.map(lambda _: self.task.execute("finding", REFUSAL), range(8)))
        self.assertTrue(all(v == views[0] for v in views))
        self.assertEqual(views[0]["version"], before["version"] + 1)
        self.assertEqual(self.report.read_text(), ledger.render(views[0]))

    def test_rerun_cannot_erase_a_watch_or_hide_an_unreviewed_failure(self):
        again = dict(BAD, attempt=2, state="success", updated=END)
        newer = self.task.execute("scan", dict(SCAN, runs=[again, GOOD]))
        self.assertEqual(newer["counts"], {"success": 2})
        self.assertEqual([(i["run"], i["attempt"]) for i in newer["open"]], [(101, 1)])
        view = self.task.execute("finding", dict(REFUSAL, kind="revision"))
        self.assertEqual(view["open"][0]["kind"], "revision")
        self.assertEqual(view["open"][0]["attempt"], 1)

    def test_replaced_proof_can_be_verified_again(self):
        self.task.execute("finding", REFUSAL)
        self.task.execute("recover", PROOF)
        again = dict(GOOD, attempt=2, updated=END)
        view = self.task.execute("scan", dict(SCAN, runs=[BAD, again]))
        self.assertEqual(view["recovered"], 0)
        self.assertEqual(view["open"][0]["run"], 101)
        replacement = dict(PROOF, success_attempt=2, published_job=909, checked_job=910, ready_comment=911)
        self.assertEqual(self.task.execute("recover", replacement)["receipts"], [replacement])
        with self.assertRaisesRegex(ValueError, "mismatch"):
            self.task.execute("recover", PROOF)
        self.assertEqual(self.task.execute("status")["receipts"], [replacement])

    def test_pending_can_finish_skipped_but_cannot_disappear(self):
        waiting = dict(BAD, id=103, state="pending")
        before = self.task.execute("scan", dict(SCAN, runs=[BAD, GOOD, waiting], total=3))
        with self.assertRaisesRegex(ValueError, "missing pending"):
            self.task.execute("scan", dict(SCAN, end="2026-12-11T11:00:00Z"))
        self.assertEqual(before, self.task.execute("status"))
        rows = [
            run_row(i, state, NOW) | dict(run_attempt=1, updated_at=NOW)
            for i, state in [(101, "failure"), (102, "success"), (103, "skipped"), (104, "skipped")]
        ]
        with patch.object(collect, "fetch", return_value=(4, rows)):
            payload = collect.window(START, END, {103})
        self.assertEqual(payload["skipped"], 1)
        view = self.task.execute("scan", ledger.Scan.model_validate(payload).model_dump())
        self.assertEqual(view["counts"], {"failure": 1, "success": 1})
        self.assertEqual(view["pending"], [])

    def test_partial_or_stale_write_rolls_back_all_events(self):
        before = self.task.execute("status")
        with self.assertRaisesRegex(ValueError, "conflicting final"):
            self.task.execute("scan", dict(SCAN, runs=[dict(BAD, updated=END), dict(GOOD, state="failure")]))
        self.assertEqual(before, self.task.execute("status"))
        with sqlite3.connect(self.db) as db:
            for statement in ("UPDATE task_events SET kind='bad'", "DELETE FROM task_events"):
                with self.assertRaisesRegex(sqlite3.IntegrityError, "append only"):
                    db.execute(statement)
        self.assertEqual(before, self.task.execute("status"))

    def test_no_setup_credit_or_credit_for_a_pr_authors_retry(self):
        self.task.execute("finding", REFUSAL)
        self.task.execute("recover", PROOF)
        setup = self.task.execute("review", dict(through=END, intervention="unknown", note="Historical"))
        self.assertEqual(setup["attempt_count"], 0)
        self.assertIsNone(setup["last_attempt"])
        first = self.task.execute("begin")
        auto = dict(id="read1", action="GitHub read", decision="automatic")
        data = dict(
            attempt=first["last_attempt"]["attempt"],
            outcome="completed",
            note="Read succeeded",
            human_interventions=[],
            permission_escalations=[auto],
            autonomous_recoveries=[],
        )
        with self.assertRaisesRegex(ValueError, "fresh"):
            self.task.execute("finish", data)
        self.assertEqual(first, self.task.execute("status"))
        cutoff = "2026-12-21T11:55:00Z"
        self.task.execute("scan", dict(start=END, end=cutoff, total=0, skipped=0, runs=[]))
        before = self.task.execute("review", dict(through=cutoff, intervention="none", note="Completed"))
        for patch_data, reason in [
            (dict(permission_escalations=[auto, auto]), "duplicate"),
            (dict(permission_escalations=[dict(auto, decision="marcus")]), "human"),
            (dict(attempt=1), "stale"),
            (dict(human_interventions=None), "intervention"),
        ]:
            with self.assertRaisesRegex(ValueError, reason):
                self.task.execute("finish", data | patch_data)
            self.assertEqual(before, self.task.execute("status"))
        after = self.task.execute("finish", data)
        self.assertEqual(after["recovered"], 1)
        self.assertEqual(
            after["last_attempt"]["counts"],
            dict(human_interventions=0, permission_escalations=1, autonomous_recoveries=0),
        )
        self.assertEqual(after, self.task.execute("finish", data))
        self.assertEqual(after, self.task.execute("begin"))

    def test_missed_finish_stays_unknown_and_next_jst_day_is_separate(self):
        first = self.task.execute("begin")
        with patch.object(ledger, "now", return_value="2026-12-21T15:01:00Z"):
            second = self.task.execute("begin")
            self.assertEqual(second["attempt_count"], 2)
            self.assertFalse(second["last_attempt"]["first"])
            self.assertEqual(second["last_attempt"]["day"], "2026-12-22")
            data = dict(
                attempt=second["last_attempt"]["attempt"],
                outcome="blocked",
                note="Slack remains unavailable",
                human_interventions=None,
                permission_escalations=[],
                autonomous_recoveries=[
                    dict(
                        id="sync",
                        problem="Reader lost coverage",
                        action="Resumed from cutoff",
                        proof="All pages matched",
                    )
                ],
            )
            with self.assertRaisesRegex(ValueError, "stale"):
                self.task.execute("finish", dict(data, attempt=first["last_attempt"]["attempt"]))
            self.assertEqual(second, self.task.execute("status"))
            saved = self.task.execute("finish", data)
            self.assertEqual(saved["unfinished_days"], ["2026-12-21"])
            self.assertEqual(
                saved["last_attempt"]["counts"],
                dict(human_interventions=None, permission_escalations=0, autonomous_recoveries=1),
            )
            self.assertIn("All pages matched", self.report.read_text())

    def test_measurement_version_stays_fixed_across_an_upgrade(self):
        begin = self.task.execute("begin")["last_attempt"]
        self.assertEqual(begin["metrics_version"], "v0.1")
        with patch.object(ledger, "METRICS_VERSION", "v0.2"):
            self.assertEqual(self.task.execute("begin")["last_attempt"], begin)
            self.task.execute("finding", REFUSAL)
            later = "2026-12-21T11:55:00Z"
            self.task.execute("scan", dict(start=END, end=later, total=0, skipped=0, runs=[]))
            review = dict(through=later, intervention="none", note="Verified")
            recorded = self.task.execute("review", review)
            self.assertEqual(recorded["last_review"]["metrics_version"], "v0.1")
            self.assertEqual(self.task.execute("review", review), recorded)
            result = dict(
                attempt=begin["attempt"],
                outcome="completed",
                note="Checked",
                human_interventions=[],
                permission_escalations=[dict(id="p", action="Read", decision="automatic")],
                autonomous_recoveries=[],
            )
            saved = self.task.execute("finish", result)
            self.assertEqual(saved, self.task.execute("finish", result))
            self.assertEqual(saved["last_attempt"]["metrics_version"], "v0.1")
            self.assertIn("Metrics v0.1", self.report.read_text())
            events = self.task.execute("history", dict(after=0))["events"]
            self.assertEqual(
                [
                    e["data"]["metrics_version"]
                    for e in events
                    if e["type"] in ("AttemptStarted", "ReviewRecorded", "AttemptFinished")
                ],
                ["v0.1"] * 3,
            )
            with patch.object(ledger, "now", return_value="2026-12-22T10:00:00Z"):
                second = self.task.execute("begin")["last_attempt"]
                self.assertEqual(second["metrics_version"], "v0.2")
                blocked = self.task.execute(
                    "finish", dict(result, attempt=second["attempt"], outcome="blocked", permission_escalations=None)
                )
                groups = blocked["metrics_by_version"]
                self.assertEqual(groups["v0.1"]["counts"]["permission_escalations"], 1)
                self.assertIsNone(groups["v0.2"]["counts"]["permission_escalations"])
                self.assertEqual(groups["v0.2"]["unknown"]["permission_escalations"], 1)
                self.assertEqual(groups["v0.2"]["counts"]["human_interventions"], 0)
                self.assertEqual(groups["v0.2"]["outcomes"], {"blocked": 1})

    def test_old_events_keep_their_meaning_and_retry_without_rewriting(self):
        review = dict(through=END, intervention="unknown", note="Setup")
        prior = self.task.execute("status")["version"]
        result = dict(
            attempt=prior + 2,
            outcome="blocked",
            note="Missing access",
            human_interventions=None,
            permission_escalations=[],
            autonomous_recoveries=[],
        )
        with sqlite3.connect(self.db) as db:
            for kind, payload in [
                ("ReviewRecorded", review),
                ("AttemptStarted", dict(day="2026-12-20")),
                ("AttemptFinished", result),
            ]:
                db.execute(
                    "INSERT INTO task_events(stream,seq,at,kind,payload) "
                    "SELECT 'preview',max(seq)+1,?,?,? FROM task_events WHERE stream='preview'",
                    (END, kind, ledger.encode(payload)),
                )
        original = self.task.execute("history", dict(after=prior))
        before = self.task.execute("status")
        self.assertEqual(before["last_review"]["metrics_version"], "unversioned")
        self.assertEqual(before["last_attempt"]["metrics_version"], "unversioned")
        self.assertEqual(before["last_attempt"]["counts"]["permission_escalations"], 0)
        self.assertEqual(self.task.execute("review", review), before)
        self.assertEqual(self.task.execute("finish", result), before)
        self.assertEqual(self.task.execute("history", dict(after=prior)), original)
        fresh = self.task.execute("begin")
        self.assertEqual(fresh["metrics_by_version"]["v0.1"]["outcomes"], {"unfinished": 1})
        self.assertEqual(fresh["metrics_by_version"]["unversioned"]["outcomes"], {"blocked": 1})
        self.task.execute("scan", dict(start=END, end="2026-12-21T11:00:00Z", total=0, skipped=0, runs=[]))
        self.task.execute("finding", REFUSAL)
        new = self.task.execute("review", dict(review, through="2026-12-21T11:00:00Z"))
        self.assertEqual(new["reviews_by_version"], {"unversioned": {"unknown": 1}, "v0.1": {"unknown": 1}})
        self.assertEqual(new["reviews"], {"unknown": 1})

    def test_no_silent_quiet_closure_during_coverage_loss(self):
        self.task.execute("finding", dict(REFUSAL, kind="revision"))
        self.task.execute("block", dict(source="github", reason="No access"))
        blocked = self.task.execute("status")
        self.assertEqual(blocked["quiet"], [])
        self.assertEqual(blocked["through"], END)
        self.assertEqual(blocked["open"][0]["kind"], "revision")
        quiet = self.task.execute("scan", dict(start=END, end="2026-12-17T11:00:00Z", total=0, skipped=0, runs=[]))
        self.assertEqual(quiet["quiet"], ["revision"])
        self.assertEqual(quiet["blocks"], {})
