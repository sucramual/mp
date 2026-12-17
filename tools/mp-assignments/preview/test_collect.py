"""Exercise the reader CLI with a temporary gh that has no network access."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import collect
from test_settings import write_settings

READER = Path(__file__).resolve().with_name("collect.py")
START, END = "2026-01-01T00:00:00Z", "2026-01-01T00:00:01Z"
PATH = ".github/workflows/preview.yml"
ENDPOINT = "repos/example/app/actions/workflows/preview.yml/runs"


def run_row(i, outcome="success", created=START):
    return dict(
        id=i,
        run_attempt=2,
        created_at=created,
        updated_at=END,
        path=PATH,
        status="completed" if outcome else "queued",
        conclusion=outcome,
        display_title="private title",
    )


def page(total, rows):
    return {"total_count": total, "workflow_runs": rows}


class ReaderTests(unittest.TestCase):
    def read(self, pages, *, start=START, end=END, error=None, config=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mock = root / "gh"
            mock.write_text(
                f"#!{sys.executable} -B\n"
                + """
from pathlib import Path
import sys
with open("calls", "a") as log:
    print(*sys.argv[1:], file=log)
reply = Path(str(len(Path("calls").read_text().splitlines())))
if not reply.exists():
    sys.exit("private gh error")
print(reply.read_text())
"""
            )
            mock.chmod(0o700)
            for number, reply in enumerate(pages, 1):
                if reply is not None:
                    (root / str(number)).write_text(json.dumps(reply))
            proc = subprocess.run(
                [sys.executable, "-B", str(READER), start, end],
                cwd=tmp,
                env={"PATH": tmp, "TMPDIR": tmp, "MP_PREVIEW_CONFIG": write_settings(root, **(config or {}))},
                capture_output=True,
                text=True,
                timeout=15,
            )
            calls = root / "calls"
            self.calls = calls.read_text().splitlines() if calls.exists() else []
            if error:
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn(error, proc.stderr)
                self.assertNotIn("private", proc.stderr)
                self.assertEqual(proc.stdout, "")
            else:
                self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(len(self.calls), len(pages))
            if not error:
                return json.loads(proc.stdout)

    def test_all_states_and_only_allowed_fields(self):
        rows = [
            run_row(1),
            run_row(2, "failure"),
            run_row(3, "cancelled"),
            run_row(4, None),
            run_row(5, "timed_out", END),
            run_row(6, "skipped"),
        ]
        result = self.read([page(6, rows)])
        expected = ["success", "failure", "cancelled", "pending", "other"]
        self.assertEqual(
            result,
            dict(
                start=START,
                end=END,
                total=6,
                skipped=1,
                runs=[
                    dict(id=i, attempt=2, created=END if i == 5 else START, updated=END, state=s)
                    for i, s in enumerate(expected, 1)
                ],
            ),
        )
        self.assertIn("GET", self.calls[0].split())
        self.assertIn(f"{ENDPOINT}?created={START}..{END}", self.calls[0])
        self.assertNotIn("status=", self.calls[0])

    def test_invalid_private_target_fails_before_gh(self):
        for change in [
            {"workflow": "../other.yml"},
            {"repository": "example/app?target=other"},
            {"preview_host": "example.org/path"},
            {"start": "2026-02-30T00:00:00Z"},
            {"database": "state/events.db"},
            {"other": "extra"},
        ]:
            with self.subTest(change=change):
                self.read([], error="Invalid preview configuration", config=change)

    def test_untrusted_windows_stop_before_gh(self):
        self.read([], start="2026-01-01", error="UTC")
        self.read([], start=END, end=START, error="window")

    def test_wrong_or_malformed_rows_never_reach_stdout(self):
        for change, reason in [
            ({"path": "other.yml"}, "path"),
            ({"id": True}, "id"),
            ({"run_attempt": 0}, "attempt"),
            ({"status": "?"}, "status"),
            ({"created_at": "2025-12-31T23:59:59Z"}, "window"),
        ]:
            with self.subTest(change=change):
                self.read([page(1, [run_row(1) | change])], error=reason)

    def test_invalid_second_page_cannot_publish_the_first(self):
        first = page(101, [run_row(i, "skipped") for i in range(1, 101)])
        for reply, reason in [
            (page(101, []), "incomplete"),
            (page(101, [run_row(1)]), "duplicate"),
            (page(102, [run_row(101)]), "changed"),
            (None, "gh"),
        ]:
            with self.subTest(reason=reason):
                self.read([first, reply], error=reason)

    def test_server_can_handle_reader_error_without_exiting(self):
        with patch.object(collect, "fetch", return_value=(1, [])) as fetch:
            with self.assertRaisesRegex(ValueError, "incomplete"):
                collect.window(START, END)
            self.assertEqual(fetch.call_count, 1)

    def test_capped_parent_count_is_a_lower_bound(self):
        # Observed counts for a seven-day scan, compressed to eight seconds.
        pages = [page(2500, [])]
        next_id = 1
        for first, count in [(0, 592), (4, 625)]:
            pages.append(page(4 * count, []))  # The two halves reported 2,368 and 2,500.
            for second in range(first, first + 4):
                if second % 2 == 0:
                    pages.append(page(2 * count, []))
                stamp = f"2026-01-01T00:00:0{second}Z"
                rows = [run_row(i, "skipped", stamp) | {"updated_at": stamp} for i in range(next_id, next_id + count)]
                pages.extend(page(count, rows[i : i + 100]) for i in range(0, count, 100))
                next_id += count
        result = self.read(pages, end="2026-01-01T00:00:07Z")
        self.assertEqual((result["total"], result["skipped"], result["runs"]), (4868, 4868, []))

    def test_uncapped_parent_count_still_requires_an_exact_match(self):
        # The children found one extra run. A non-capped parent must agree exactly.
        pages = [page(1001, [])]
        for offset, stamp in [(0, START), (501, END)]:
            rows = [run_row(i, "skipped", stamp) for i in range(offset + 1, offset + 502)]
            pages.extend(page(501, rows[i : i + 100]) for i in range(0, 501, 100))
        self.read(pages, error="count changed")

    def test_split_at_search_cap_includes_both_boundary_seconds(self):
        pages = [page(1000, [run_row(i) for i in range(1, 101)])]
        for offset, created in [(0, START), (500, END)]:
            for base in range(offset, offset + 500, 100):
                pages.append(page(500, [run_row(base + i, "skipped", created) for i in range(1, 101)]))
        result = self.read(pages)
        self.assertEqual(result, dict(start=START, end=END, total=1000, skipped=1000, runs=[]))
        for i, call in enumerate(self.calls[1:]):
            date = START if i < 5 else END
            self.assertIn(f"created={date}..{date}", call)
            self.assertIn(f"&page={i % 5 + 1}", call)
        self.read(pages[:1], end=START, error="cap")


if __name__ == "__main__":
    unittest.main()
