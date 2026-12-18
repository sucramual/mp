"""Drive both Matrix helpers through the real task server in a private home."""

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_mcp import BIN, command

SCRIPTS = Path(__file__).resolve().parents[3] / "skills/matrix/scripts"
RUN = "572a4a79-d300-4e7d-a9c0-72e8b10bfc02"


@pytest.fixture(params=["claude", "codex"])
def run(request, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    binary = tmp_path / ".local/bin/mp-assignments"
    binary.parent.mkdir(parents=True)
    binary.symlink_to(BIN)
    command("init", None, "--after", "2026-01-01T00:00:00Z")
    folder = tmp_path / ".local/state/matrix" / RUN
    folder.mkdir(parents=True)
    checks = {"CH-1": {"A": "Read live totals", "B": "Confirm expiry"}, "CH-2": {"C": "Confirm delivery"}}

    def call(*args, error=None):
        prefix = ["recovery.py", folder, request.param, RUN]
        if args[0] == "accept":
            prefix = ["handoff.py"]
        p = subprocess.run(
            [sys.executable, SCRIPTS / str(prefix[0]), *prefix[1:], *args], text=True, capture_output=True, timeout=15
        )
        if error:
            assert p.returncode == 2 and error in p.stderr, p.stderr
            assert not p.stdout
            return
        assert p.returncode == 0, p.stderr
        if args[0] != "accept":
            return json.loads(p.stdout)

    call("init", "--checks", json.dumps(checks))
    path = folder / "CH-1.json"
    path.write_text(json.dumps({"id": "CH-1", "state": "merged", "pr": 12}))
    note = folder / "handoff/CH-1.md"
    note.parent.mkdir()
    note.write_text("Read daily totals.\nPass when both are nonzero.")
    return folder, call, note, path


def test_lost_run_and_duplicate_wake(run):
    folder, call, note, path = run
    token = call("reserve", "CH-2")["token"]
    call("bind", "CH-2", token, "worker")
    call("accept", note, path, "--wake-at", "2020-01-01T00:00:00Z")
    expected = note.read_text()
    shutil.rmtree(folder)
    state = call("recover")
    assert state["outstanding"]["CH-2"] == {"C": "Confirm delivery"}
    assert state["slots"]["CH-2"]["owner"] == "worker"
    assert state["chains"]["CH-1"]["state"] == "due"
    call("take", "CH-1", error="check access")
    assert call("take", "CH-1", "--access", "ok")["note"] == expected
    shutil.rmtree(folder)
    assert call("take", "CH-1", "--access", "ok")["action"] == "reconcile"


def test_access_outage_and_sign_in_are_not_completion(run):
    folder, call, note, path = run
    call("accept", note, path, "--wake-at", "2020-01-01T00:00:00Z")
    for kind, notify in [("outage", False), ("signin", True), ("signin", False)]:
        result = call("take", "CH-1", "--access", kind)
        assert result == {"action": "blocked", "notify": notify}
        state = call("recover")
        assert state["wake_at"] and not state["taken"]
        (folder / ".run").unlink(missing_ok=True)
    assert call("take", "CH-1", "--access", "ok")["action"] == "read"
    note.write_text("unreviewed command")
    call("take", "CH-1", "--access", "ok", error="not the one")
    assert note.read_text() == "unreviewed command"
    assert call("recover")["wake_at"]


def test_only_audited_or_cancelled_items_stop_wakes(run):
    folder, call, note, path = run
    call("accept", note, path, "--wake-at", "2099-01-01T00:00:00Z")
    call("finish", "CH-2", "C", "verified", " ", error="evidence")
    assert call("recover")["outstanding"]["CH-2"] == {"C": "Confirm delivery"}
    call("finish", "CH-2", "C", "verified", "audit #12")
    assert call("recover")["wake_at"].startswith("2099-01-01T00:05")
    call("finish", "CH-1", "A", "verified", "too soon", error="not claimed")
    call("finish", "CH-1", "A", "cancelled", "owner message 7")
    path.write_text(json.dumps({"id": "CH-1", "state": "closed"}))
    state = call("recover")
    assert state["wake_at"] and state["outstanding"] == {"CH-1": {"B": "Confirm expiry"}}
    call("finish", "CH-1", "B", "cancelled", "owner message 8")
    shutil.rmtree(folder)
    state = call("recover")
    assert state["wake_at"] is None and state["outstanding"] == {}
    assert state["finished"]["CH-1"]["A"]["outcome"] == "cancelled"
    call("reserve", "CH-1", error="inactive chain")
    call("take", "CH-1", "--access", "ok", error="inactive chain")
    assert call("recover")["outstanding"] == {}


def test_revocation_cannot_silently_downgrade(run):
    folder, call, note, path = run
    before = path.read_bytes()
    grant = folder.parents[1] / "mp-assignments/matrix" / f"{RUN}.json"
    grant.chmod(0o644)
    call("accept", note, path, "--wake-at", "2020-01-01T00:00:00Z", error="stream")
    assert path.read_bytes() == before
    grant.unlink()
    call("recover", error="stream")
    assert path.read_bytes() == before


def test_native_timer_owner_survives_restart(run):
    folder, call, note, path = run
    token = call("reserve", "heartbeat")["token"]
    call("bind", "heartbeat", token, "timer-9")
    call("accept", note, path, "--wake-at", "2020-01-01T00:00:00Z")
    shutil.rmtree(folder)
    assert call("reserve", "heartbeat") == {"action": "reconcile", "token": token, "owner": "timer-9"}
    call("release", "heartbeat", token, "another", error="owner mismatch")
    assert call("inspect", "heartbeat", "timer-9")["action"] == "keep"
    assert call("take", "CH-1", "--access", "ok")["action"] == "read"
    call("finish", "CH-1", "A", "verified", "audit 1")
    call("finish", "CH-1", "B", "verified", "audit 2")
    assert call("finish", "CH-2", "C", "verified", "audit 3")["wake_at"] is None
    call("release", "heartbeat", token, "timer-9")
    call("reserve", "heartbeat", error="inactive")
    assert call("recover")["slots"]["heartbeat"] is None


def test_new_runs_cannot_drop_checks(run):
    folder, call, note, path = run
    other = folder.parent / "another-run"
    other.mkdir()
    for argv, expected in [
        (["CH-1"], "use --checks"),
        (["--checks", '{"CH-1":{"A":"one","A":"two"}}'], "duplicate"),
    ]:
        result = subprocess.run(
            [sys.executable, SCRIPTS / "recovery.py", other, "codex", other.name, "init", *argv],
            text=True,
            capture_output=True,
            timeout=15,
        )
        assert result.returncode == 2 and expected in result.stderr, result.stderr
        assert not (other / ".run").exists()
        assert not (folder.parents[1] / "mp-assignments/matrix/another-run.json").exists()


def test_rearm_after_folder_loss_and_interrupted_read(run):
    folder, call, note, path = run
    call("accept", note, path, "--wake-at", "2020-01-01T00:00:00Z")
    shutil.rmtree(folder)
    read = call("take", "CH-1", "--access", "ok")
    assert read["action"] == "read"
    call("take", "CH-1", "--access", "denied")
    call("finish", "CH-1", "A", "verified", "old claim", error="access blocked")
    assert "A" in call("recover")["outstanding"]["CH-1"]
    pending = call("take", "CH-1", "--access", "ok")
    assert pending["action"] == "reconcile"
    call("take", "CH-1", "--access", "ok", "--resume", pending["token"])
    note.parent.mkdir(exist_ok=True)
    note.write_text(read["note"] + "\nEarliest 2099-01-01T00:00:00Z")
    call("accept", note, path, "--wake-at", "2099-01-01T00:00:00Z")
    state = call("recover")
    assert state["chains"]["CH-1"]["state"] == "waiting"
    assert json.loads(path.read_text())["pr"] == 12
    call("finish", "CH-1", "A", "verified", "earlier window", error="not claimed")
    assert "A" in call("recover")["outstanding"]["CH-1"]


def test_acceptance_has_to_exist_in_the_stream(run):
    folder, call, note, path = run

    path.write_text(
        json.dumps(
            dict(
                id="CH-1",
                state="accepted",
                updated="copied",
                wake_at="2020-01-01T00:00:00Z",
                handoff=str(note),
                handoff_sha256=hashlib.sha256(note.read_bytes()).hexdigest(),
            )
        )
    )
    call("take", "CH-1", "--access", "ok", error="missing stream acceptance")
    state = call("recover")
    assert not state["taken"] and state["chains"]["CH-1"]["state"] == "invalid"


def test_interrupted_status_replace_does_not_restart_worker(run):
    folder, call, note, path = run
    merged = path.read_bytes()
    call("accept", note, path, "--wake-at", "2020-01-01T00:00:00Z")
    path.write_bytes(merged)
    call("reserve", "CH-1", error="inactive chain")
    current = call("recover")
    assert current["chains"]["CH-1"]["state"] == "due"
    assert current["slots"]["CH-1"] is None
    assert call("take", "CH-1", "--access", "ok")["action"] == "read"
    assert call("recover")["chains"]["CH-1"]["state"] == "due"
    again = call("take", "CH-1", "--access", "ok")
    assert again["action"] == "reconcile"
    resumed = call("take", "CH-1", "--access", "ok", "--resume", again["token"])
    assert resumed["note"] == note.read_text()
