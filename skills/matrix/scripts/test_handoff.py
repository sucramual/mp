"""Black-box tests for handoff.py, which writes and reads the "accepted" state of a /matrix chain.

Bugs these catch: a worker hand-writes "accepted" with a time that no reader can use, or for a note
that does not exist, and then ends; and a router that compares dates by reading skips a proof that is due.
"""

from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).with_name("handoff.py")
STATUSLINE = Path(__file__).with_name("statusline.py")

NOTE = "# Hand-off: 2026-12-02-docs-cap.CH-1 CH-1\n"  # code never reads the content of a note
WAKE = "2026-12-09T08:45:00Z"


def run(*args: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True, check=False)


def write_chain(path: Path, **fields: object) -> str:
    text = json.dumps({"id": "CH-1", "state": "merged", "updated": "2026-12-07T08:30:00+00:00", **fields})
    path.write_text(text)
    return text


def test_accept_writes_the_accepted_state(tmp_path: Path) -> None:
    note, status = tmp_path / "CH-1.md", tmp_path / "CH-1.json"
    note.write_text(NOTE)
    write_chain(status, pr=412, url="https://github.com/example/repo/pull/412")
    result = run("accept", note, status, "--wake-at", WAKE, "--note", "proof window")
    assert result.returncode == 0, result.stderr
    chain = json.loads(status.read_text())
    assert chain["state"] == "accepted"
    assert dt.datetime.fromisoformat(chain["wake_at"]) == dt.datetime(2026, 12, 9, 8, 45, tzinfo=dt.UTC)
    assert Path(chain["handoff"]) == note.resolve()
    assert (chain["id"], chain["pr"], chain["url"]) == ("CH-1", 412, "https://github.com/example/repo/pull/412")
    assert chain["note"] == "proof window"
    assert dt.datetime.fromisoformat(chain["updated"]) > dt.datetime(2026, 12, 7, 9, tzinfo=dt.UTC)
    assert not [p for p in tmp_path.iterdir() if p not in (note, status)]  # no temporary file is left


def test_the_status_line_reads_what_accept_writes(tmp_path: Path) -> None:
    # Bug caught: the writer and the status line disagree on a field name or a time format.
    folder = tmp_path / "matrix" / "s-1"
    folder.mkdir(parents=True)
    note, status = tmp_path / "CH-1.md", folder / "CH-1.json"
    note.write_text(NOTE)
    write_chain(status)
    assert run("accept", note, status, "--wake-at", "2020-01-01T00:00:00Z").returncode == 0
    now = dt.datetime.now(dt.UTC).isoformat()
    (tmp_path / "matrix" / "s-1.json").write_text(json.dumps({"ticket": "ABC-123", "updated": now, "chains": []}))
    line = subprocess.run(
        [sys.executable, "-I", str(STATUSLINE)],
        input=json.dumps({"session_id": "s-1"}),
        capture_output=True,
        text=True,
        env={"XDG_STATE_HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
        check=False,
    ).stdout
    assert "CH-1 ◷ accepted · overdue" in line


def refused(tmp_path: Path, wake_at: str, problem: str, *, with_note: bool = True) -> None:
    note, status = tmp_path / "CH-1.md", tmp_path / "CH-1.json"
    if with_note:
        note.write_text(NOTE)
    before = write_chain(status, pr=412)
    result = run("accept", note, status, "--wake-at", wake_at)
    assert result.returncode == 2, (result.returncode, result.stdout, result.stderr)
    assert problem in result.stderr
    assert status.read_text() == before  # nothing after the refusal ran
    assert not list(tmp_path.glob("*.tmp*"))


def test_accept_refuses_a_time_that_is_missing_a_zone_or_is_not_a_time(tmp_path: Path) -> None:
    for n, bad in enumerate(["2026-12-09T08:45:00", "next Wednesday", "2026-12-09"]):
        folder = tmp_path / str(n)
        folder.mkdir()
        refused(folder, bad, "--wake-at")


def test_accept_refuses_a_missing_note_and_a_status_file_without_a_chain_id(tmp_path: Path) -> None:
    refused(tmp_path, WAKE, "CH-1.md", with_note=False)
    note, status = tmp_path / "CH-1.md", tmp_path / "CH-2.json"
    note.write_text(NOTE)
    result = run("accept", note, status, "--wake-at", WAKE)
    assert result.returncode == 2
    assert "id" in result.stderr
    assert not status.exists()


def accepted(folder: Path, chain_id: str, wake_at: str) -> Path:
    """Hand off one chain as a worker does, and return the path of its note."""
    notes = folder / "handoff"  # the real layout: the notes are in a folder next to the chain status files
    notes.mkdir(exist_ok=True)
    note = notes / f"{chain_id}.md"
    note.write_text(NOTE + f"- Command: read-only query for {chain_id}\n")
    write_chain(folder / f"{chain_id}.json", id=chain_id)
    result = run("accept", note, folder / f"{chain_id}.json", "--wake-at", wake_at)
    assert result.returncode == 0, result.stderr
    return note


def verdicts(folder: Path) -> dict[str, dict]:
    result = run("due", folder)
    assert result.returncode == 0, result.stderr
    return {row["id"]: row for row in map(json.loads, result.stdout.splitlines())}


def times() -> tuple[str, str]:
    now = dt.datetime.now(dt.UTC)
    return (now - dt.timedelta(hours=3)).isoformat(), (now + dt.timedelta(hours=3)).isoformat()


def test_due_lists_each_accepted_chain_with_its_verdict(tmp_path: Path) -> None:
    folder = tmp_path / "chains"
    folder.mkdir()
    past, future = times()
    note = accepted(folder, "CH-1", past)
    accepted(folder, "CH-2", future)
    write_chain(folder / "CH-3.json", id="CH-3", state="accepted", wake_at="2026-12-09T08:45:00")
    write_chain(folder / "CH-4.json", id="CH-4", state="accepted")
    write_chain(folder / "CH-5.json", id="CH-5", state="running", wake_at=past)
    (folder / "CH-6.json").write_text('{"id": "CH-6", "sta')
    rows = verdicts(folder)
    assert {chain: row["verdict"] for chain, row in rows.items()} == {
        "CH-1": "due",
        "CH-2": "waiting",
        "CH-3": "invalid",
        "CH-4": "invalid",
        "CH-6": "invalid",
    }
    assert Path(rows["CH-1"]["handoff"]) == note.resolve()
    assert rows["CH-2"]["wake_at"] == future


def test_due_marks_a_chain_whose_note_is_not_the_one_that_was_accepted(tmp_path: Path) -> None:
    # Bug caught: the note changes during the wait, and the router runs a command that nobody reviewed.
    folder = tmp_path / "chains"
    folder.mkdir()
    past, _ = times()
    accepted(folder, "CH-1", past)
    changed = accepted(folder, "CH-2", past)
    changed.write_text(changed.read_text().replace("read-only query", "another command"))
    accepted(folder, "CH-3", past).unlink()
    chain = json.loads((folder / "CH-1.json").read_text())
    del chain["handoff_sha256"]
    (folder / "CH-4.json").write_text(json.dumps({**chain, "id": "CH-4"}))  # written by hand, with no digest
    rows = verdicts(folder)
    assert rows["CH-1"]["verdict"] == "due"
    assert "problem" not in rows["CH-1"]
    for chain_id in ("CH-2", "CH-3", "CH-4"):
        assert rows[chain_id]["verdict"] == "invalid", chain_id
        assert "note" in rows[chain_id]["problem"], chain_id


def test_due_refuses_a_folder_that_does_not_exist(tmp_path: Path) -> None:
    # Bug caught: a wrong path prints nothing, which reads as "no proof is due".
    result = run("due", tmp_path / "missing")
    assert result.returncode == 2
    assert "missing" in result.stderr
    assert result.stdout == ""
