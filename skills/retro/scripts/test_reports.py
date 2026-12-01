import json
import os
import unittest
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import reports


def report(
    *,
    created: str = "2026-11-03",
    topic: str = "Matrix preview demo",
    findings: str | None = None,
    sessions: str | None = None,
) -> str:
    if sessions is None:
        sessions = (
            "| Session | App link | Transcript |\n"
            "| --- | --- | --- |\n"
            "| aaaa1111 | claude://claude.ai/epitaxy/local_aaaa | ~/.claude/projects/p/aaaa1111.jsonl |\n"
        )
    if findings is None:
        findings = (
            "### 1. The PR gate fails without a bound ticket\n\n"
            "- target: tool:agent-trace\n"
            "- kind: failure\n"
            "- cost: 10 failed calls\n"
            '- evidence: aaaa1111, 19:35:40Z, "no ticket bound"\n'
            "- fix: bind the ticket at intake\n\n"
            "### 2. The wait loop never matched\n\n"
            "- target: skill:neo\n"
            "- kind: stall\n"
            "- cost: 10 min idle\n"
            '- evidence: aaaa1111, 19:41:49Z, "test(review)"\n'
            "- fix: one tested waiter\n"
        )
    return (
        "---\n"
        f"created: {created}\n"
        f"topic: {topic}\n"
        "skills: matrix, neo\n"
        "tickets: WO-3\n"
        "sessions: aaaa1111\n"
        "---\n\n"
        f"# Retro {created}: {topic}\n\n"
        "## Sessions\n\n"
        f"{sessions}\n"
        "## Findings\n\n"
        f"{findings}"
    )


def finding(target: str, kind: str, title: str = "A finding") -> str:
    return (
        f"### 1. {title}\n\n"
        f"- target: {target}\n"
        f"- kind: {kind}\n"
        "- cost: 1 wake\n"
        '- evidence: aaaa1111, 10:00:00Z, "quote"\n'
        "- fix: change one line\n"
    )


def run(argv: list[str]) -> tuple[int, str, str]:
    out, err = StringIO(), StringIO()
    with patch("sys.stdout", out), patch("sys.stderr", err):
        code = reports.main(argv)
    return code, out.getvalue(), err.getvalue()


class ParseReportTests(unittest.TestCase):
    def test_valid_report_gives_its_fields_and_findings(self):
        parsed = reports.parse_report(report())

        self.assertEqual(parsed["created"], "2026-11-03")
        self.assertEqual(parsed["skills"], ["matrix", "neo"])
        self.assertEqual(parsed["sessions"], ["aaaa1111"])
        self.assertEqual(
            [(f["number"], f["target"], f["kind"]) for f in parsed["findings"]],
            [(1, "tool:agent-trace", "failure"), (2, "skill:neo", "stall")],
        )
        self.assertEqual(parsed["findings"][1]["title"], "The wait loop never matched")

    def test_finding_without_a_fix_is_rejected(self):
        text = report(findings=finding("skill:neo", "stall").replace("- fix: change one line\n", ""))
        with self.assertRaisesRegex(ValueError, r"finding 1: missing key: fix"):
            reports.parse_report(text)

    def test_unknown_kind_is_rejected(self):
        with self.assertRaisesRegex(ValueError, r"finding 1: unknown kind: slow"):
            reports.parse_report(report(findings=finding("skill:neo", "slow")))

    def test_target_without_a_known_type_is_rejected(self):
        with self.assertRaisesRegex(ValueError, r"finding 1: target must be <type>:<name>"):
            reports.parse_report(report(findings=finding("neo", "stall")))

    def test_report_without_session_rows_is_rejected(self):
        empty_table = "| Session | App link | Transcript |\n| --- | --- | --- |\n"
        with self.assertRaisesRegex(ValueError, r"Sessions table has no rows"):
            reports.parse_report(report(sessions=empty_table))

    def test_report_without_findings_is_rejected(self):
        with self.assertRaisesRegex(ValueError, r"no findings"):
            reports.parse_report(report(findings=""))

    def test_bad_created_date_is_rejected(self):
        with self.assertRaisesRegex(ValueError, r"created must be YYYY-MM-DD"):
            reports.parse_report(report(created="3 Nov 2026"))


class SaveTests(unittest.TestCase):
    def test_save_copies_the_report_under_its_date_and_topic(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp, "draft.md")
            source.write_text(report(), encoding="utf-8")
            store = Path(tmp, "store")

            code, out, _ = run(["--dir", str(store), "save", str(source)])

            saved = store / "2026-11-03-matrix-preview-demo.md"
            self.assertEqual(code, 0)
            self.assertEqual(out.strip(), str(saved))
            self.assertEqual(saved.read_text(encoding="utf-8"), report())

    def test_second_save_with_the_same_name_keeps_the_first(self):
        with TemporaryDirectory() as tmp:
            store = Path(tmp, "store")
            first, second = Path(tmp, "a.md"), Path(tmp, "b.md")
            first.write_text(report(), encoding="utf-8")
            second.write_text(report(findings=finding("guide:shell", "failure")), encoding="utf-8")

            run(["--dir", str(store), "save", str(first)])
            code, out, _ = run(["--dir", str(store), "save", str(second)])

            self.assertEqual(code, 0)
            self.assertEqual(out.strip(), str(store / "2026-11-03-matrix-preview-demo-2.md"))
            self.assertEqual((store / "2026-11-03-matrix-preview-demo.md").read_text(encoding="utf-8"), report())

    def test_save_never_overwrites_when_the_existence_check_is_stale(self):
        with TemporaryDirectory() as tmp:
            store = Path(tmp, "store")
            first, second = Path(tmp, "a.md"), Path(tmp, "b.md")
            first.write_text(report(), encoding="utf-8")
            second.write_text(report(findings=finding("guide:shell", "failure")), encoding="utf-8")

            # A concurrent save can pass an exists() check that is already out of date.
            with patch.object(Path, "exists", return_value=False):
                one = reports.save(first, store)
                two = reports.save(second, store)

            self.assertNotEqual(one, two)
            self.assertEqual(one.read_text(encoding="utf-8"), report())

    def test_invalid_report_is_not_saved(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp, "draft.md")
            source.write_text(report(findings=finding("skill:neo", "slow")), encoding="utf-8")
            store = Path(tmp, "store")

            code, out, err = run(["--dir", str(store), "save", str(source)])

            self.assertEqual(code, 1)
            self.assertEqual(out, "")
            self.assertIn("unknown kind: slow", err)
            self.assertEqual(list(store.glob("*")) if store.exists() else [], [])


class PatternTests(unittest.TestCase):
    def setUp(self):
        # Keep the copies of the other machine's reports (agent-runs-sync) out of these tests.
        runs = TemporaryDirectory()
        self.addCleanup(runs.cleanup)
        self.runs_dir = Path(runs.name)
        env = patch.dict(os.environ, {"AGENT_RUNS_DIR": runs.name})
        env.start()
        self.addCleanup(env.stop)

    def write(self, store: Path, name: str, created: str, findings: str) -> None:
        store.mkdir(parents=True, exist_ok=True)
        (store / name).write_text(report(created=created, topic=name, findings=findings), encoding="utf-8")

    def test_reports_copied_from_the_other_machine_count_with_a_machine_label(self):
        # Bug this guards: `patterns` on one machine ignores every retro saved on the other machine.
        with TemporaryDirectory() as tmp:
            store = Path(tmp)
            remote = self.runs_dir / "remotes" / "devbox" / "retro"
            self.write(store, "a.md", "2026-11-01", finding("tool:agent-trace", "failure", "Local gate"))
            self.write(remote, "b.md", "2026-11-02", finding("tool:agent-trace", "failure", "Devbox gate"))

            code, out, _ = run(["--dir", str(store), "patterns", "--json"])

            self.assertEqual(code, 0)
            groups = json.loads(out)
            self.assertEqual([(g["target"], g["runs"]) for g in groups], [("tool:agent-trace", 2)])
            self.assertEqual(groups[0]["reports"], ["devbox:b.md", "a.md"])

    def test_a_local_report_wins_over_a_copy_with_the_same_name(self):
        # A store that was shared by hand can hold the same report twice. It must count once.
        with TemporaryDirectory() as tmp:
            store = Path(tmp)
            remote = self.runs_dir / "remotes" / "devbox" / "retro"
            self.write(store, "a.md", "2026-11-01", finding("guide:shell", "failure"))
            self.write(remote, "a.md", "2026-11-01", finding("guide:shell", "failure"))

            code, out, _ = run(["--dir", str(store), "patterns", "--json"])

            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)[0]["reports"], ["a.md"])

    def test_groups_findings_by_target_and_kind_across_runs(self):
        with TemporaryDirectory() as tmp:
            store = Path(tmp)
            self.write(store, "a.md", "2026-11-01", finding("tool:agent-trace", "failure", "Gate blocks PR"))
            self.write(store, "b.md", "2026-11-02", finding("tool:agent-trace", "failure", "Gate blocks again"))
            self.write(store, "c.md", "2026-11-03", finding("guide:shell", "failure", "zsh equals"))

            code, out, _ = run(["--dir", str(store), "patterns", "--json"])

            groups = json.loads(out)
            self.assertEqual(code, 0)
            self.assertEqual(
                [(g["target"], g["kind"], g["runs"], g["seen_once"]) for g in groups],
                [("tool:agent-trace", "failure", 2, False), ("guide:shell", "failure", 1, True)],
            )
            self.assertEqual([f["title"] for f in groups[0]["findings"]], ["Gate blocks again", "Gate blocks PR"])

    def test_last_keeps_the_newest_reports_by_created_date(self):
        with TemporaryDirectory() as tmp:
            store = Path(tmp)
            # File names sort the other way round, so only the created date can give this order.
            self.write(store, "z-old.md", "2026-10-01", finding("tool:agent-trace", "failure"))
            self.write(store, "a-new.md", "2026-11-03", finding("guide:shell", "failure"))

            code, out, _ = run(["--dir", str(store), "patterns", "--last", "1", "--json"])

            self.assertEqual(code, 0)
            self.assertEqual([g["target"] for g in json.loads(out)], ["guide:shell"])

    def test_text_output_marks_a_one_run_pattern_as_seen_once(self):
        with TemporaryDirectory() as tmp:
            store = Path(tmp)
            self.write(store, "a.md", "2026-11-03", finding("guide:shell", "failure", "zsh equals"))

            code, out, _ = run(["--dir", str(store), "patterns"])

            self.assertEqual(code, 0)
            row = next(line for line in out.splitlines() if "guide:shell" in line)
            self.assertIn("seen once", row)

    def test_malformed_report_in_the_store_stops_with_its_name(self):
        with TemporaryDirectory() as tmp:
            store = Path(tmp)
            self.write(store, "good.md", "2026-11-03", finding("guide:shell", "failure"))
            (store / "bad.md").write_text("no frontmatter\n", encoding="utf-8")

            code, out, err = run(["--dir", str(store), "patterns"])

            self.assertEqual(code, 1)
            self.assertEqual(out, "")
            self.assertIn("bad.md", err)

    def test_empty_store_reports_no_retros(self):
        with TemporaryDirectory() as tmp:
            code, out, _ = run(["--dir", tmp, "patterns"])

            self.assertEqual(code, 0)
            self.assertIn("no retro reports", out)


def transcript(
    root: Path, project: str, session: str, first_user: str, *, start: str = "2026-11-10", name=None
) -> Path:
    """Write a minimal Claude Code transcript: a tool-result user line, one user turn, and a later assistant line."""
    folder = root / project
    folder.mkdir(parents=True, exist_ok=True)
    lines = [
        {
            "type": "user",
            "timestamp": f"{start}T10:00:00.000Z",
            "message": {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "t1", "content": "<command-name>/neo</command-name>"}
                ],
            },
        },
        {"type": "user", "timestamp": f"{start}T10:00:01.000Z", "message": {"role": "user", "content": first_user}},
        {"type": "assistant", "timestamp": f"{start}T11:30:00.000Z", "message": {"role": "assistant", "content": []}},
    ]
    path = folder / f"{name or session}.jsonl"
    path.write_text("".join(json.dumps(line, separators=(",", ":")) + "\n" for line in lines), encoding="utf-8")
    return path


NEO_TURN = (
    "<command-message>neo</command-message>\n<command-name>/neo</command-name>\n<command-args>TICKET-1</command-args>"
)
PLAIN_TURN = "How do I rename a git branch?"


class UnreviewedTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = self.root / "store"
        self.store.mkdir()
        self.projects = self.root / "projects"
        self.runs = self.root / "agent-runs"
        env = patch.dict(os.environ, {"AGENT_RUNS_DIR": str(self.runs)})
        env.start()
        self.addCleanup(env.stop)

    def unreviewed(self, *extra: str) -> dict:
        code, out, err = run(
            ["--dir", str(self.store), "unreviewed", "--projects-dir", str(self.projects), "--json", *extra]
        )
        self.assertEqual((code, err), (0, ""))
        return json.loads(out)

    def test_reviewed_session_is_excluded_and_unreviewed_run_is_listed(self):
        (self.store / "2026-11-11-demo.md").write_text(report(created="2026-11-11"), encoding="utf-8")
        transcript(self.projects, "-proj", "aaaa1111-0000-0000-0000-000000000000", NEO_TURN)
        transcript(self.projects, "-proj", "bbbb2222-0000-0000-0000-000000000000", NEO_TURN)

        result = self.unreviewed()

        self.assertEqual([s["session"][:8] for s in result["sessions"]], ["bbbb2222"])
        self.assertEqual(result["last_retro"], "2026-11-11")

    def test_listing_gives_times_project_and_newest_first(self):
        transcript(self.projects, "-old", "cccc3333", NEO_TURN, start="2026-11-09")
        transcript(self.projects, "-new", "dddd4444", NEO_TURN, start="2026-11-12")

        sessions = self.unreviewed()["sessions"]

        self.assertEqual([s["session"] for s in sessions], ["dddd4444", "cccc3333"])
        self.assertEqual(sessions[0]["project"], "-new")
        self.assertEqual(sessions[0]["first"], "2026-11-12T10:00:00.000Z")
        self.assertEqual(sessions[0]["last"], "2026-11-12T11:30:00.000Z")

    def test_non_run_session_is_not_listed(self):
        # A tool result that shows the neo tag, and a plain chat, are not runs.
        transcript(self.projects, "-proj", "eeee5555", PLAIN_TURN)

        self.assertEqual(self.unreviewed()["sessions"], [])

    def test_skill_base_directory_and_pr_brief_prompts_count_as_runs(self):
        transcript(self.projects, "-p", "ffff6666", "Base directory for this skill: /x/skills/matrix\n\n# matrix")
        transcript(self.projects, "-p", "ffff7777", "Base directory for this skill: /x/skills/neo\n\n# neo")
        transcript(self.projects, "-p", "ffff8888", "Run /neo with the PR brief at /tmp/brief.md")
        transcript(self.projects, "-p", "ffff9999", "Base directory for this skill: /x/skills/retro\n\n# retro")

        found = {s["session"] for s in self.unreviewed()["sessions"]}

        self.assertEqual(found, {"ffff6666", "ffff7777", "ffff8888"})

    def test_session_copied_into_two_project_folders_is_listed_once(self):
        transcript(self.projects, "-one", "aaaa0000", NEO_TURN)
        transcript(self.projects, "-two", "aaaa0000", NEO_TURN)

        self.assertEqual(len(self.unreviewed()["sessions"]), 1)

    def test_remote_transcripts_are_read_and_subagent_files_are_not(self):
        remote = self.runs / "remotes" / "box" / "claude-projects"
        transcript(remote, "-rp", "abab1212", NEO_TURN)
        transcript(self.projects / "-proj" / "parent-session" / "subagents", "x", "agent-1", NEO_TURN)

        sessions = self.unreviewed()["sessions"]

        self.assertEqual([(s["session"], s["machine"]) for s in sessions], [("abab1212", "box")])

    def test_since_defaults_to_the_day_before_the_newest_report(self):
        (self.store / "2026-11-11-demo.md").write_text(report(created="2026-11-11"), encoding="utf-8")
        transcript(self.projects, "-p", "11110000", NEO_TURN, start="2026-11-09")
        transcript(self.projects, "-p", "22220000", NEO_TURN, start="2026-11-10")

        self.assertEqual([s["session"] for s in self.unreviewed()["sessions"]], ["22220000"])
        everything = self.unreviewed("--since", "2026-01-01")["sessions"]
        self.assertEqual(len(everything), 2)

    def test_text_output_names_the_last_retro(self):
        (self.store / "2026-11-11-demo.md").write_text(report(created="2026-11-11"), encoding="utf-8")
        transcript(self.projects, "-p", "33330000", NEO_TURN, start="2026-11-12")

        code, out, _ = run(["--dir", str(self.store), "unreviewed", "--projects-dir", str(self.projects)])

        self.assertEqual(code, 0)
        self.assertIn("last retro: 2026-11-11", out)
        self.assertIn("33330000", out)


class StoreDirTests(unittest.TestCase):
    def test_default_store_is_dot_retro_in_the_repository_root(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("RETRO_DIR", None)
            store = reports.store_dir(None)

        self.assertEqual(store.name, ".retro")
        self.assertTrue((store.parent / "skills" / "retro" / "SKILL.md").is_file())

    def test_retro_dir_overrides_the_default(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ, {"RETRO_DIR": tmp}):
            self.assertEqual(reports.store_dir(None), Path(tmp))


if __name__ == "__main__":
    unittest.main()
