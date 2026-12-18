"""Exercise the private ledger through the same protocol used by the scheduled reader."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_settings import START, prepare_stream, write_settings

ROOT = Path(__file__).resolve().parent
END = "2026-12-10T11:00:00Z"
NOW = "2026-12-10T10:00:00Z"
BAD = dict(id=101, attempt=1, created=NOW, updated=NOW, state="failure")
GOOD = dict(BAD, id=102, state="success")
SCAN = dict(start=START, end=END, total=2, skipped=0, runs=[BAD, GOOD])
REFUSAL = dict(
    run=101,
    attempt=1,
    job=111,
    kind="rejected",
    pr=12,
    sha="a" * 40,
    refusal_comment=330,
    evidence="Missing commit in command",
    next_step="Check the matching PR",
)
PROOF = dict(
    run=101,
    attempt=1,
    pr=12,
    sha="a" * 40,
    success=102,
    success_attempt=1,
    published_job=128,
    checked_job=129,
    ready_comment=331,
)


class Pilot(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.base = Path(cls.dir.name)
        cls.app = cls.base / "preview-monitor"
        cls.app.mkdir()
        for f in ("monitor.py", "ledger.py", "client.py", "collect.py", "settings.py", "evidence.py"):
            shutil.copy(ROOT / f, cls.app / f)
        (cls.base / "mp-assignments").symlink_to(ROOT.parent / "mp-assignments", target_is_directory=True)
        server = cls.app / "client.py"
        server.write_text('import ledger\nledger.now = lambda: "2026-12-20T00:00:00Z"\n' + server.read_text())
        gh = cls.app / "gh"
        gh.write_text(
            f"#!{sys.executable} -B\n"
            + """
import sys
from pathlib import Path
path = sys.argv[-1].split("?")[0]
name = path.split("/")[-1]
if name == "jobs":
    name = path.split("/")[-4]
if name == "logs":
    name = "log" + path.split("/")[-2]
    print(Path(__file__).with_name(name).read_text())
    sys.exit()
print(Path(__file__).with_name(name + ".json").read_text())
"""
        )
        gh.chmod(0o700)
        cls.report = cls.base / "report.md"
        cls.config = write_settings(cls.base)

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def setUp(self):
        if (self.base / "state").exists():
            shutil.rmtree(self.base / "state")
        (self.base / "assignments.db").unlink(missing_ok=True)
        prepare_stream(self.base)
        self.report.write_text("# Existing report\n")

        def job(rid, jid, name, outcome="success"):
            return dict(
                run_id=rid,
                id=jid,
                run_attempt=1,
                name=name,
                conclusion=outcome,
                status="completed",
                started_at=NOW,
                completed_at=END,
            )

        self.source("101", dict(total_count=1, jobs=[job(101, 111, "gate", "failure")]))
        self.source(
            "102",
            dict(
                total_count=3,
                jobs=[job(102, 128, "publish"), job(102, 129, "preview-url-check"), job(102, 130, "report")],
            ),
        )
        self.comment(330, "This `/preview` names no full commit SHA. The head is `" + REFUSAL["sha"] + "`.")
        self.ready = "Preview for `" + PROOF["sha"] + "`: https://pr-12.preview.example.org/\nReady after 6 min."
        self.comment(331, self.ready)
        self.log(111, 330)
        self.log(130, 331)
        self.call("init")
        self.assertTrue((self.base / "assignments.db").is_file())
        self.assertFalse((self.base / "state" / "events.db").exists())
        self.assertEqual((self.base / "state" / "baseline.md").read_text(), "# Existing report\n")
        self.call("scan", SCAN)

    def source(self, name, data):
        (self.app / (str(name) + ".json")).write_text(json.dumps(data))

    def log(self, jid, cid):
        url = f"https://github.com/example/app/pull/12#issuecomment-{cid}"
        (self.app / f"log{jid}").write_text(f"{NOW}   SHA: {PROOF['sha']}\n{NOW} {url}\n")

    def comment(self, cid, text, pr=12, created=NOW, login="github-actions[bot]"):
        self.source(
            cid,
            dict(
                id=cid,
                user=dict(login=login),
                body=text,
                created_at=created,
                issue_url=f"https://api.github.com/repos/example/app/issues/{pr}",
            ),
        )

    def call(self, op, body=None, error=None):
        if op == "scan":
            rows = [
                dict(
                    id=r["id"],
                    run_attempt=r["attempt"],
                    created_at=r["created"],
                    updated_at=r["updated"],
                    path=".github/workflows/preview.yml",
                    status="completed",
                    conclusion=r["state"],
                )
                for r in body["runs"]
            ]
            self.source("runs", dict(total_count=body["total"], workflow_runs=rows))
            body = {k: body[k] for k in ("start", "end")}
        p = subprocess.run(
            [sys.executable, "-B", str(self.app / "client.py"), op],
            env=dict(os.environ, PATH=str(self.app), MP_PREVIEW_CONFIG=self.config),
            capture_output=True,
            text=True,
            input=json.dumps(body or {}),
            timeout=25,
        )
        if error:
            self.assertNotEqual(p.returncode, 0)
            self.assertIn(error, p.stderr)
            return
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def test_restart_retry_and_projection_loss(self):
        before = self.call("finding", REFUSAL)
        self.assertEqual(before["counts"], {"rejected": 1, "success": 1})
        original = self.report.read_text()
        self.report.unlink()
        self.assertEqual(before, self.call("scan", SCAN))
        self.assertEqual(before, self.call("finding", REFUSAL))
        self.assertEqual(original, self.report.read_text())
        history = self.call("history")["events"]
        self.assertEqual(len(history), before["version"])
        self.assertEqual(sum(x["type"] == "FindingRecorded" for x in history), 1)

    def test_incomplete_duplicate_and_gapped_scans(self):
        before = self.call("status")
        for update, reason in [
            ({"total": 3}, "incomplete"),
            ({"runs": [BAD, BAD]}, "duplicate"),
            ({"start": "2026-12-10T12:00:00Z", "end": "2026-12-10T13:00:00Z", "runs": [], "total": 0}, "gap"),
        ]:
            self.call("scan", dict(SCAN, **update), reason)
        self.assertEqual(before, self.call("status"))
        after = self.call("block", dict(reason="Page 2 unavailable", source="github"))
        self.assertEqual(after["through"], END)
        self.assertEqual(after["open"], before["open"])
        self.assertEqual(after["blocks"]["github"], "Page 2 unavailable")

    def test_matching_recovery_only(self):
        before = self.call("finding", REFUSAL)
        for change in [
            dict(pr=13),
            dict(sha="b" * 40),
            dict(success_attempt=3),
            dict(checked_job=128),
            dict(success=101),
        ]:
            self.call("recover", dict(PROOF, **change), "mismatch")
        self.assertEqual(before, self.call("status"))
        done = self.call("recover", PROOF)
        self.assertEqual(len(done["open"]), 0)
        self.assertEqual(done["recovered"], 1)
        self.assertEqual(done, self.call("recover", PROOF))

    def test_new_attempt_and_stale_input(self):
        self.call("finding", REFUSAL)
        new = dict(BAD, attempt=2, updated=END)
        after = self.call("scan", dict(SCAN, runs=[new, GOOD]))
        self.assertEqual(after["counts"], {"failure": 1, "success": 1})
        self.assertEqual(after["open"][0]["attempt"], 2)
        self.call("finding", dict(REFUSAL, job=888), "stale")
        self.assertEqual(after, self.call("status"))
        self.assertEqual(after, self.call("scan", SCAN))

    def test_quiet_is_not_a_repair(self):
        self.call("finding", dict(REFUSAL, kind="revision"))
        quiet = self.call("scan", dict(start=END, end="2026-12-17T11:00:00Z", total=0, skipped=0, runs=[]))
        self.assertEqual(quiet["quiet"], ["revision"])
        self.assertEqual(quiet["recovered"], 0)
        self.assertIn("cause unresolved", self.report.read_text())

    def test_github_evidence_must_agree_with_caller(self):
        before = self.call("status")
        self.comment(330, "No preview here")
        self.call("finding", REFUSAL, "mismatch")
        self.assertEqual(before, self.call("status"))
        self.comment(330, "This `/preview` names no full commit SHA. The head is `" + REFUSAL["sha"] + "`.")
        before = self.call("finding", REFUSAL)
        for change in [dict(pr=13), dict(login="human"), dict(created="2026-12-10T11:00:01Z")]:
            self.comment(331, self.ready, **change)
            self.call("recover", PROOF, "mismatch")
        self.comment(331, self.ready.replace(PROOF["sha"], "b" * 40))
        self.call("recover", PROOF, "mismatch")
        self.comment(331, self.ready.replace("preview.example.org", "wrong.example.org"))
        self.call("recover", PROOF, "mismatch")
        self.comment(331, self.ready)
        self.call("recover", dict(PROOF, published_job=678), "mismatch")
        self.log(130, 332)
        self.call("recover", PROOF, "mismatch")
        self.assertEqual(before, self.call("status"))

    def test_restore_needs_evidence_and_github_requires_a_scan(self):
        self.call("block", dict(source="worker", reason="No report"))
        after = self.call("restore", dict(source="worker", evidence="Located report"))
        self.assertEqual(after["blocks"], {})
        held = self.call("block", dict(source="github", reason="No response"))
        self.call("restore", dict(source="github", evidence="Unverified"), "source")
        self.assertEqual(held, self.call("status"))

    def test_reconcile_discovers_only_the_exact_recovery_and_resumes(self):
        self.log(130, 440)
        first = self.call("reconcile")
        self.assertEqual(first["counts"], {"rejected": 1, "success": 1})
        self.assertEqual(first["recovered"], 0)
        self.assertEqual(first["open"][0]["run"], 101)
        self.log(130, 331)
        second = self.call("reconcile")
        self.assertEqual(second["receipts"], [PROOF])
        self.assertEqual(second["open"], [])
        self.assertEqual(self.call("reconcile")["version"], second["version"])

    def test_measurement_version_is_in_the_receipt_and_report(self):
        view = self.call("begin")
        first = view["last_attempt"]
        self.assertEqual(first["metrics_version"], "v0.1")
        self.assertIsInstance(view["version"], int)
        result = dict(
            attempt=first["attempt"],
            outcome="blocked",
            note="Read unavailable",
            human_interventions=[],
            permission_escalations=None,
            autonomous_recoveries=[],
        )
        self.call("finish", dict(result, metrics_version="v99"), "metrics_version")
        self.assertEqual(self.call("status"), view)
        done = self.call("finish", result)
        self.report.unlink()
        self.assertEqual(self.call("finish", result), done)
        self.assertIn("Metrics v0.1", self.report.read_text())
        start, finish = self.call("history")["events"][-2:]
        self.assertEqual(start["type"], "AttemptStarted")
        self.assertEqual(finish["type"], "AttemptFinished")
        for event in (start, finish):
            self.assertEqual(event["data"]["metrics_version"], "v0.1")
        self.assertEqual(
            finish["data"]["counts"], dict(human_interventions=0, permission_escalations=None, autonomous_recoveries=0)
        )

    def test_first_blocked_attempt_survives_restart_and_retry(self):
        first = self.call("begin")
        self.assertEqual(first["attempt_count"], 1)
        attempt = first["last_attempt"]
        self.assertEqual(attempt["outcome"], "unfinished")
        self.assertTrue(attempt["first"])
        self.assertEqual(first, self.call("begin"))
        self.call("block", dict(source="github", reason="Access unavailable"))
        body = dict(
            attempt=attempt["attempt"],
            outcome="blocked",
            note="Access needed",
            human_interventions=[
                dict(id="access", need="Choose account", state="pending", remove="Select the account at intake")
            ],
            permission_escalations=[dict(id="read1", action="Read workflow", decision="denied")],
            autonomous_recoveries=None,
        )
        saved = self.call("finish", body)
        self.assertEqual(saved["through"], END)
        self.assertEqual(saved["reviews"], {})
        self.assertEqual(
            saved["last_attempt"]["counts"],
            dict(human_interventions=1, permission_escalations=1, autonomous_recoveries=None),
        )
        self.assertEqual(saved, self.call("finish", body))
        self.assertEqual(saved, self.call("begin"))
        self.call("finish", dict(body, note="Replaced"), "conflicting")
        self.assertEqual(saved, self.call("status"))
        self.assertIn("Select the account at intake", self.report.read_text())
        self.assertIn("unknown", self.report.read_text())

    def test_review_requires_current_evidence_and_counts_human_help_only_when_observed(self):
        view = self.call("status")
        review = dict(through=view["through"], intervention="unknown", note="No attributable decision")
        self.call("review", review, "unreviewed")
        self.assertEqual(view, self.call("status"))
        self.call("finding", REFUSAL)
        before = self.call("status")
        self.call("review", dict(review, through=NOW), "stale")
        self.assertEqual(before, self.call("status"))
        done = self.call("review", review)
        self.assertEqual(done["reviews"], {"unknown": 1})
        self.assertEqual(self.call("review", review), done)
        self.call("review", dict(review, intervention="none"), "conflicting")
        self.assertEqual(self.call("status"), done)

    def test_stale_commit_in_blocked_check_survives_restart_and_corrected_preview(self):
        from test_refusal import HEAD, NAMED, STALE

        self.comment(330, STALE)
        first = self.call("finding", dict(REFUSAL, kind="unknown"))
        self.assertEqual(first["open"][0]["kind"], "unknown")
        self.call("block", dict(source="worker", reason="Cannot classify a stale SHA"))
        self.comment(331, self.ready.replace(NAMED, HEAD))
        view = self.call("reconcile")
        self.assertEqual(view["evidence_gaps"], [])
        self.assertEqual(view["receipts"], [])
        self.assertEqual([(r["kind"], r["sha"]) for r in view["open"]], [("rejected", NAMED)])
        self.assertIn("worker", view["blocks"])
        self.call("restore", dict(source="worker", evidence="Verified stale refusal against bot and job"))
        self.comment(331, self.ready)
        fixed = self.call("reconcile")
        self.assertEqual(fixed["receipts"], [PROOF])
        self.assertEqual(fixed["blocks"], {})
        self.assertEqual(self.call("reconcile"), fixed)


if __name__ == "__main__":
    unittest.main()
