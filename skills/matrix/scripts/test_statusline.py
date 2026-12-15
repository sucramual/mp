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


def write_chain(tmp_path: Path, chain: object, chain_id: str = "CH-1", session_id: str = "s-1") -> None:
    folder = tmp_path / "matrix" / session_id
    folder.mkdir(parents=True, exist_ok=True)
    text = chain if isinstance(chain, str) else json.dumps(chain)
    (folder / f"{chain_id}.json").write_text(text)


def ago(minutes: int) -> str:
    return (dt.datetime.now(dt.UTC) - dt.timedelta(minutes=minutes)).isoformat()


def test_chain_file_overrides_router_entry_and_adds_chain_only_entries(tmp_path: Path) -> None:
    # Bug caught: the line shows the router's old state for up to one heartbeat after a worker changed it.
    write_status(tmp_path, [{"id": "CH-1", "state": "running", "pr": 412}, {"id": "CH-2", "state": "blocked"}])
    write_chain(tmp_path, {"id": "CH-1", "state": "merging", "pr": 412, "updated": ago(1)})
    write_chain(tmp_path, {"id": "CH-3", "state": "needs_you", "note": "manual test", "updated": ago(2)}, "CH-3")
    line = plain(run(tmp_path))
    assert "CH-1 ● #412 merging" in line
    assert "CH-1 ◐" not in line
    assert "CH-2 ○ blocked" in line
    assert "CH-3 ⏸ manual test" in line
    assert line.startswith("matrix ABC-123 1 need you")
    assert re.search(r"updated 1[12]m ago$", line)


def test_each_chain_shows_its_own_age(tmp_path: Path) -> None:
    # Bug caught: a worker that stopped writing looks as fresh as the router's last wake.
    write_status(tmp_path, [{"id": "CH-1", "state": "running"}, {"id": "CH-2", "state": "running"}], minutes_ago=50)
    write_chain(tmp_path, {"id": "CH-1", "state": "running", "updated": ago(3)})
    write_chain(tmp_path, {"id": "CH-2", "state": "running", "updated": ago(180)}, "CH-2")
    line = plain(run(tmp_path))
    assert re.search(r"CH-1 ◐ running · [34]m", line)
    assert "CH-2 ◐ running · 3h" in line
    assert re.search(r"updated 5[01]m ago$", line)


def test_router_only_chain_shows_the_router_age(tmp_path: Path) -> None:
    write_status(tmp_path, [{"id": "CH-1", "state": "merging", "pr": 412}])
    line = plain(run(tmp_path))
    assert re.search(r"CH-1 ● #412 merging · 1[12]m", line)


def test_malformed_chain_files_are_skipped(tmp_path: Path) -> None:
    # Bug caught: one half-written or wrong chain file hides the whole status line.
    write_status(tmp_path, [{"id": "CH-1", "state": "running"}])
    write_chain(tmp_path, "{not json", "CH-1")
    write_chain(tmp_path, {"id": "CH-2", "state": "running"}, "CH-2")
    write_chain(tmp_path, {"id": "CH-3", "state": "sleeping", "updated": ago(1)}, "CH-3")
    write_chain(tmp_path, ["CH-4"], "CH-4")
    write_chain(tmp_path, {"id": "CH-5", "state": "merged", "pr": 9, "updated": ago(1)}, "CH-5")
    result = run(tmp_path)
    line = plain(result)
    assert result.returncode == 0
    assert "CH-1 ◐ running" in line
    assert "CH-5 ✔ #9 merged" in line
    for skipped in ("CH-2", "CH-3", "CH-4"):
        assert skipped not in line


URL = "https://github.com/example/repo/pull/1"
LINK = f"\x1b]8;;{URL}\x1b\\#412\x1b]8;;\x1b\\"


def test_pr_number_links_to_the_pr_when_the_chain_has_a_url(tmp_path: Path) -> None:
    # Bug caught: Marcus cannot open a chain's PR from the status line, from a router entry or a chain file.
    write_status(
        tmp_path, [{"id": "CH-1", "state": "running", "pr": 412, "url": URL}, {"id": "CH-2", "state": "blocked"}]
    )
    write_chain(tmp_path, {"id": "CH-2", "state": "merging", "pr": 412, "url": URL, "updated": ago(1)}, "CH-2")
    result = run(tmp_path)
    assert result.stdout.count(LINK) == 2
    assert "CH-1 ◐ #412 running" in plain(result).replace(LINK, "#412")


def test_pr_number_is_plain_text_without_a_url(tmp_path: Path) -> None:
    # Bug caught: a chain with no url prints an empty or broken link.
    write_status(tmp_path, [{"id": "CH-1", "state": "running", "pr": 412}])
    result = run(tmp_path)
    assert "CH-1 ◐ #412 running" in plain(result)
    assert "\x1b]8" not in result.stdout


def test_unsafe_url_prints_plain_text(tmp_path: Path) -> None:
    # Bug caught: a url from a status file injects terminal escape codes or opens a non-https target.
    unsafe = [URL + "\x1b]0;x\x07", URL + " x", "http://github.com/example/repo/pull/1", "file:///etc/hosts", 7]
    for n, url in enumerate(unsafe, start=1):
        write_chain(
            tmp_path, {"id": f"CH-{n}", "state": "running", "pr": 412, "url": url, "updated": ago(1)}, f"CH-{n}"
        )
    write_status(tmp_path, [])
    result = run(tmp_path)
    assert plain(result).count(" ◐ #412 running") == len(unsafe)
    assert "\x1b]" not in result.stdout


def test_a_closed_chain_still_shows_and_folds_as_quiet(tmp_path: Path) -> None:
    # Bug caught: a chain file in the "closed" state, which /matrix writes after its close comment, is
    # skipped as unknown, so the router's stale entry for that chain shows instead.
    write_status(tmp_path, [{"id": "CH-1", "state": "merging", "pr": 412}])
    write_chain(tmp_path, {"id": "CH-1", "state": "closed", "pr": 412, "updated": ago(1)})
    line = plain(run(tmp_path))
    assert "CH-1 ✔ #412 closed" in line
    assert "merging" not in line
    others = [{"id": f"CH-{n}", "state": "running"} for n in range(2, 8)]
    write_status(tmp_path, [*others, {"id": "CH-1", "state": "merging", "pr": 412}])
    line = plain(run(tmp_path))
    assert "CH-2 ◐ running" in line
    assert "+1 closed" in line
    assert "CH-1" not in line


def later(minutes: int) -> str:
    return (dt.datetime.now(dt.UTC) + dt.timedelta(minutes=minutes)).isoformat()


def test_an_accepted_chain_shows_when_its_proof_is_due(tmp_path: Path) -> None:
    # Bug caught: a chain file in the "accepted" state, which a worker writes when it hands off a long
    # wait, is skipped as unknown, so the router's stale entry shows and the date of the wake is hidden.
    write_status(tmp_path, [{"id": "CH-1", "state": "merged", "pr": 412}])
    chain = {"id": "CH-1", "state": "accepted", "pr": 412, "note": "proof window", "updated": ago(1)}
    write_chain(tmp_path, {**chain, "wake_at": later(26 * 60 + 30), "handoff": "/plan/handoff/CH-1.md"})
    line = plain(run(tmp_path))
    assert "CH-1 ◷ #412 proof window · due in 26h" in line
    assert "merged" not in line


def test_an_overdue_accepted_chain_says_so_and_never_folds(tmp_path: Path) -> None:
    # Bug caught: the router's timer is lost while the laptop sleeps, and nothing shows that a proof is late.
    others = [{"id": f"CH-{n}", "state": "running"} for n in range(3, 9)]
    write_status(tmp_path, others)
    write_chain(tmp_path, {"id": "CH-1", "state": "accepted", "wake_at": ago(200), "updated": ago(3000)})
    write_chain(tmp_path, {"id": "CH-2", "state": "accepted", "wake_at": later(600), "updated": ago(5)}, "CH-2")
    line = plain(run(tmp_path))
    assert "CH-1 ◷ accepted · overdue 3h" in line
    assert "+1 accepted" in line
    assert "CH-2" not in line


def test_an_accepted_chain_without_a_usable_date_is_shown_as_such(tmp_path: Path) -> None:
    # Bug caught: a missing or broken wake_at hides the chain or the whole line, so a wait with no wake looks fine.
    others = [{"id": f"CH-{n}", "state": "running"} for n in range(5, 11)]
    write_status(tmp_path, others)
    for n, wake_at in enumerate([None, "next week", "2026-12-09T08:45:00", 7], start=1):
        chain = {"id": f"CH-{n}", "state": "accepted", "updated": ago(1)}
        write_chain(tmp_path, chain if wake_at is None else {**chain, "wake_at": wake_at}, f"CH-{n}")
    result = run(tmp_path)
    line = plain(result)
    assert result.returncode == 0
    assert "CH-5 ◐ running" in line
    assert line.count(" ◷ accepted · no wake date") == 4


def test_same_session_displays_only_current_run(tmp_path: Path) -> None:
    write_status(tmp_path, [{"id": "CH-1", "state": "running"}])
    root = tmp_path / "matrix"
    path = root / "s-1.json"
    status = json.loads(path.read_text())
    path.write_text(json.dumps({**status, "run": "new-run"}))
    for folder, note in (("s-1", "old run"), ("new-run", "current run")):
        (root / folder).mkdir()
        (root / folder / "CH-1.json").write_text(
            json.dumps({"id": "CH-1", "state": "running", "note": note, "updated": status["updated"]})
        )
    line = plain(run(tmp_path))
    assert "current run" in line and "old run" not in line
