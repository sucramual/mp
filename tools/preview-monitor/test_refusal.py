"""A stale preview request can recover only on its named commit."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import evidence
from test_pilot import BAD, END, GOOD, NOW, PROOF, REFUSAL

REPO = "https://github.com/example/app"
NAMED = REFUSAL["sha"]
HEAD = "b" * 40
STALE = (
    f"This `/preview` names `{NAMED}`, which is not the head of this pull request. "
    f"Review the new commits first: {REPO}/compare/{NAMED}...{HEAD}. "
    f"The head is `{HEAD}`. If you reviewed that commit, comment `/preview <sha>` with its SHA and any pages after it."
)


class Refusal(unittest.TestCase):
    def setUp(self):
        cfg = SimpleNamespace(repository="example/app", repo_url=REPO, preview_host="preview.example.org")
        self.enterContext(patch.object(evidence, "settings", return_value=cfg))
        self.comment = dict(
            id=330,
            user=dict(login="github-actions[bot]"),
            body=STALE,
            created_at=NOW,
            issue_url="https://api.github.com/repos/example/app/issues/12",
        )
        self.job = dict(
            id=111,
            run_id=101,
            run_attempt=1,
            status="completed",
            name="gate",
            started_at=NOW,
            completed_at=END,
            conclusion="failure",
        )
        self.github = {
            "actions/runs/101/attempts/1/jobs?per_page=100": dict(total_count=1, jobs=[self.job]),
            "actions/jobs/111/logs": f"{NOW} {REPO}/pull/12#issuecomment-330",
            "issues/comments/330": self.comment,
        }
        self.enterContext(patch.object(evidence, "read", side_effect=lambda path, **_: self.github[path]))

    def reconcile(self, item, sha=HEAD):
        writes = []
        jobs = [
            dict(self.job, run_id=102, id=jid, name=name, conclusion="success")
            for jid, name in [(128, "publish"), (129, "preview-url-check"), (130, "report")]
        ]
        self.github["actions/runs/102/attempts/1/jobs?per_page=100"] = dict(total_count=3, jobs=jobs)
        self.github["actions/jobs/130/logs"] = f"{NOW} SHA: {sha}\n{NOW} {REPO}/pull/12#issuecomment-331"
        ready = f"Preview for `{sha}`: https://pr-12.preview.example.org/\nReady after 6 min."
        self.github["issues/comments/331"] = dict(self.comment, id=331, body=ready)

        def execute(op, data=None, *, verify=None):
            if op == "status":
                return {"writes": writes}
            verify(data)
            writes.append((op, data))

        monitor = SimpleNamespace(observations=lambda: ({101: BAD, 102: GOOD}, [item]), execute=execute)
        return evidence.reconcile(monitor)

    def test_new_and_unknown_refusals_stay_open_after_a_preview_of_the_head(self):
        for item in [dict(run=101, attempt=1, kind="unreviewed"), dict(REFUSAL, kind="unknown")]:
            with self.subTest(kind=item["kind"]):
                view = self.reconcile(item)
                self.assertEqual(view["evidence_gaps"], [])
                self.assertEqual(len(view["writes"]), 1)
                op, found = view["writes"][0]
                self.assertEqual((op, found["kind"], found["sha"]), ("finding", "rejected", NAMED))
                self.assertEqual((found["pr"], found["job"], found["refusal_comment"]), (12, 111, 330))

    def test_only_the_named_commit_closes_the_request(self):
        item = dict(REFUSAL, kind="unknown")
        self.assertEqual([op for op, _ in self.reconcile(item, "c" * 40)["writes"]], ["finding"])
        self.assertEqual(self.reconcile(item, NAMED)["writes"][1:], [("recover", PROOF)])

    def test_unrelated_unknown_is_unchanged(self):
        for change in [dict(job=999), dict(pr=13), dict(sha=HEAD), dict(refusal_comment=332)]:
            with self.subTest(change=change):
                view = self.reconcile(dict(REFUSAL, kind="unknown", **change))
                self.assertEqual(view["writes"], [])

    def test_verification_rejects_a_different_target_or_inconsistent_comment(self):
        evidence.finding(REFUSAL)
        with self.assertRaisesRegex(ValueError, evidence.MISMATCH):
            evidence.finding(dict(REFUSAL, sha=HEAD))
        for body in [
            STALE.replace(NAMED, HEAD),
            STALE.replace(NAMED, NAMED[:7]),
            STALE.replace(HEAD, HEAD[:7]),
            STALE.replace(REPO, REPO + "-other"),
            STALE.replace(f"/compare/{NAMED}", f"/compare/{HEAD}"),
            STALE.replace(f"...{HEAD}", f"...{NAMED}"),
        ]:
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, evidence.MISMATCH):
                self.comment["body"] = body
                evidence.finding(REFUSAL)

    def test_unverified_bot_or_incomplete_job_cannot_replace_unknown(self):
        for source, change in [(self.comment, dict(user=dict(login="human"))), (self.job, dict(status="in_progress"))]:
            with self.subTest(change=change), patch.dict(source, change):
                view = self.reconcile(dict(REFUSAL, kind="unknown"))
                self.assertEqual(view, {"writes": [], "evidence_gaps": [101]})
