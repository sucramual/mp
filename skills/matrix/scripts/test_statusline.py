"""Black-box tests for the /matrix status line: run the script as Claude Code does."""

from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).with_name("statusline.py")
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def run(tmp_path: Path, session_id: str = "s-1") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT)],
        input=json.dumps({"session_id": session_id, "model": {"display_name": "Opus"}}),
        capture_output=True,
        text=True,
        env={"XDG_STATE_HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
        check=False,
    )


def write_status(tmp_path: Path, chains: list[dict], session_id: str = "s-1", minutes_ago: int = 12) -> None:
    updated = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=minutes_ago)
    folder = tmp_path / "matrix"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{session_id}.json").write_text(
        json.dumps({"ticket": "ABC-123", "updated": updated.isoformat(), "chains": chains})
    )


def plain(result: subprocess.CompletedProcess[str]) -> str:
    return ANSI.sub("", result.stdout).strip()


def test_no_run_for_this_session_prints_nothing(tmp_path: Path) -> None:
    # Bug caught: another session's run leaks into this session's status line.
    write_status(tmp_path, [{"id": "CH-1", "state": "running"}], session_id="other")
    result = run(tmp_path)
    assert result.returncode == 0
    assert result.stdout == ""


def test_run_shows_each_chain_and_who_waits_on_marcus(tmp_path: Path) -> None:
    write_status(
        tmp_path,
        [
            {"id": "CH-1", "state": "merging", "pr": 412},
            {"id": "CH-2", "state": "running", "pr": 413, "note": "neo loop"},
            {"id": "CH-3", "state": "needs_you", "pr": 414, "note": "approve guarded change"},
            {"id": "CH-4", "state": "blocked", "note": "waits on CH-1"},
        ],
    )
    result = run(tmp_path)
    line = plain(result)
    assert result.returncode == 0
    assert line.startswith("matrix ABC-123 1 need you")
    assert "CH-1 ● #412 merging" in line
    assert "CH-2 ◐ #413 neo loop" in line
    assert "CH-3 ⏸ #414 approve guarded change" in line
    assert "CH-4 ○ waits on CH-1" in line
    assert re.search(r"updated 1[12]m ago$", line)


def test_many_chains_fold_quiet_ones_into_counts(tmp_path: Path) -> None:
    # Bug caught: a long run makes the line wider than the terminal and hides the chain that waits on Marcus.
    chains = [{"id": f"CH-{n}", "state": "merged", "pr": 400 + n} for n in range(1, 6)]
    chains += [
        {"id": "CH-6", "state": "blocked"},
        {"id": "CH-7", "state": "needs_you", "note": "manual test"},
    ]
    write_status(tmp_path, chains)
    line = plain(run(tmp_path))
    assert "CH-7 ⏸ manual test" in line
    assert "+5 merged" in line
    assert "+1 blocked" in line
    assert "CH-1 " not in line


def test_broken_status_file_never_breaks_the_status_line(tmp_path: Path) -> None:
    folder = tmp_path / "matrix"
    folder.mkdir()
    (folder / "s-1.json").write_text("{not json")
    result = run(tmp_path)
    assert result.returncode == 0
    assert result.stdout == ""
