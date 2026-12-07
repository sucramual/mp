"""Tests for outbox_watch.py, the wait that a /neo worker runs on its router outbox.

Bug these catch: the old inline loop exited only when the outbox changed, so a worker that
forgot to stop it after Close kept a shell running for up to 3.5 days (retro 2026-12-02).
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

SCRIPT = Path(__file__).with_name("outbox_watch.py")
FAST = ["--interval", "0.05"]


def start(outbox: Path, status: Path, *extra: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, str(SCRIPT), str(outbox), str(status), *FAST, *extra],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def write_state(status: Path, state: str) -> None:
    status.write_text(json.dumps({"id": "CH-1", "state": state, "updated": "2026-12-02T00:00:00+00:00"}))


def finish(proc: subprocess.Popen[str], timeout: float = 5) -> tuple[int, str]:
    out, _ = proc.communicate(timeout=timeout)
    return proc.returncode, out.strip()


def still_running(proc: subprocess.Popen[str], seconds: float = 0.5) -> bool:
    time.sleep(seconds)
    return proc.poll() is None


def test_exits_when_the_router_writes_to_the_outbox(tmp_path: Path) -> None:
    outbox, status = tmp_path / "CH-1.md", tmp_path / "CH-1.json"
    outbox.write_text("")
    write_state(status, "running")
    proc = start(outbox, status)
    assert still_running(proc)
    outbox.write_text("- restack PR-1 onto main\n")
    assert finish(proc) == (0, "event: outbox")


def test_exits_when_the_chain_is_closed(tmp_path: Path) -> None:
    outbox, status = tmp_path / "CH-1.md", tmp_path / "CH-1.json"
    outbox.write_text("")
    write_state(status, "running")
    proc = start(outbox, status)
    assert still_running(proc)
    write_state(status, "closed")
    assert finish(proc) == (0, "event: chain-closed")


def test_exits_when_the_worker_hands_off_a_long_wait(tmp_path: Path) -> None:
    # Bug caught: a worker that handed off a long wait and ended leaves its watch running until the
    # router closes the chain, which was about 57 hours in the run of 2026-12-07.
    outbox, status = tmp_path / "CH-1.md", tmp_path / "CH-1.json"
    outbox.write_text("")
    write_state(status, "merged")
    proc = start(outbox, status)
    assert still_running(proc)
    write_state(status, "accepted")
    assert finish(proc) == (0, "event: chain-accepted")


def test_keeps_waiting_when_a_pr_merges(tmp_path: Path) -> None:
    # A chain can hold several PRs, so merged is not the end of the chain.
    outbox, status = tmp_path / "CH-1.md", tmp_path / "CH-1.json"
    outbox.write_text("")
    write_state(status, "merged")
    proc = start(outbox, status)
    try:
        assert still_running(proc)
    finally:
        proc.kill()
        proc.communicate()


def test_exits_at_max_age_when_nothing_happens(tmp_path: Path) -> None:
    outbox, status = tmp_path / "CH-1.md", tmp_path / "CH-1.json"
    outbox.write_text("")
    write_state(status, "running")
    proc = start(outbox, status, "--max-age", "0.3")
    assert finish(proc) == (0, "event: max-age")


def test_missing_files_are_waited_on_not_errors(tmp_path: Path) -> None:
    # The router creates the outbox, and the worker writes the status file later.
    outbox, status = tmp_path / "CH-1.md", tmp_path / "CH-1.json"
    proc = start(outbox, status)
    assert still_running(proc)
    outbox.write_text("- first entry\n")
    assert finish(proc) == (0, "event: outbox")


def test_a_half_written_status_file_does_not_end_the_watch(tmp_path: Path) -> None:
    outbox, status = tmp_path / "CH-1.md", tmp_path / "CH-1.json"
    outbox.write_text("")
    status.write_text('{"id": "CH-1", "sta')
    proc = start(outbox, status)
    try:
        assert still_running(proc)
    finally:
        proc.kill()
        proc.communicate()
