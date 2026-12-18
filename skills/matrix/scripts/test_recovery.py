"""Exercise the router CLI across processes, including simultaneous dispatch and duplicate wakes."""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("recovery.py")


def call(folder, *args, provider="codex", run=None, error=None):
    before = {p: p.read_bytes() for p in folder.iterdir()} if error else None
    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(folder), provider, run or folder.name, *args],
        text=True,
        capture_output=True,
        check=False,
    )
    if error:
        assert result.returncode == 2 and error in result.stderr, result.stderr
        assert before == {p: p.read_bytes() for p in folder.iterdir()}
        return
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_binding(tmp_path, provider):
    call(tmp_path, "init", "CH-1", provider="unknown", error="invalid choice")
    assert call(tmp_path, "init", "CH-1", provider=provider)["provider"] == provider
    other = "claude" if provider == "codex" else "codex"
    call(tmp_path, "reserve", "CH-1", provider=other, error="provider mismatch")
    call(tmp_path, "reserve", "CH-1", provider=provider, run="another", error="run mismatch")
    call(tmp_path, "init", "CH-1", provider=provider, error="already initialized")
    call(tmp_path, "reserve", "CH-2", provider=provider, error="unknown chain")
    if provider == "claude":
        call(tmp_path, "reserve", "heartbeat", provider=provider, error="unknown chain")


@pytest.mark.parametrize("key", ["CH-1", "heartbeat"])
def test_competing_routers_and_restart(tmp_path, key):
    call(tmp_path, "init", "CH-1")
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: call(tmp_path, "reserve", key), range(2)))
    assert sorted(r["action"] for r in results) == ["reconcile", "start"]
    token = results[0]["token"]
    assert results[1]["token"] == token
    assert call(tmp_path, "inspect", key)["action"] == "reconcile"
    call(tmp_path, "bind", key, "bad", "writer", error="stale token")
    assert call(tmp_path, "bind", key, token, "writer")["owner"] == "writer"
    assert call(tmp_path, "inspect", key, "writer")["action"] == "keep"
    assert call(tmp_path, "inspect", key)["action"] == "verify-stop"
    call(tmp_path, "inspect", key, "other", error="unexpected live owner")
    call(tmp_path, "bind", key, token, "other", error="already bound")
    call(tmp_path, "release", key, token, "other", error="owner mismatch")
    call(tmp_path, "release", key, token, "writer")
    assert call(tmp_path, "reserve", key)["token"] != token
    call(tmp_path, "bind", key, token, "writer", error="stale token")


def accept(folder, when):
    note = folder / "CH-1.md"
    note.write_text("read only")
    status = folder / "CH-1.json"
    status.write_text(json.dumps({"id": "CH-1", "state": "merged"}))
    subprocess.run(
        [sys.executable, SCRIPT.with_name("handoff.py"), "accept", note, status, "--wake-at", when], check=True
    )
    return note


def test_wake(tmp_path):
    call(tmp_path, "init", "CH-1")
    accept(tmp_path, "2099-01-01T00:00:00Z")
    assert call(tmp_path, "recover")["chains"]["CH-1"]["state"] == "waiting"
    call(tmp_path, "take", "CH-1", error="not due")
    call(tmp_path, "reserve", "CH-1", error="inactive chain")
    note = accept(tmp_path, "2001-01-01T00:00:00Z")
    assert call(tmp_path, "recover")["chains"]["CH-1"]["state"] == "due"
    note.write_text("changed")
    call(tmp_path, "take", "CH-1", error="not the one")
    note.write_text("read only")
    assert call(tmp_path, "take", "CH-1")["note"] == "read only"
    duplicate = call(tmp_path, "take", "CH-1")
    assert duplicate["action"] == "reconcile"
    assert call(tmp_path, "take", "CH-1", "--resume", duplicate["token"])["note"] == "read only"
    call(tmp_path, "take", "CH-1", "--resume", duplicate["token"], error="stale token")
    status = tmp_path / "CH-1.json"
    status.write_text("broken")
    assert call(tmp_path, "recover")["chains"]["CH-1"]["state"] == "invalid"
    call(tmp_path, "take", "CH-1", error="no usable")
    status.write_text(json.dumps({"id": "CH-1", "state": "closed"}))
    assert call(tmp_path, "recover")["chains"]["CH-1"]["state"] == "closed"
    call(tmp_path, "take", "CH-1", error="not due")
    call(tmp_path, "reserve", "CH-1", error="inactive chain")


def test_corrupt_state_cannot_become_a_due_verdict(tmp_path):
    call(tmp_path, "init", "CH-1")
    status = tmp_path / "CH-1.json"
    status.write_text(json.dumps({"id": "CH-1", "state": "due"}))
    assert call(tmp_path, "recover")["chains"]["CH-1"]["state"] == "invalid"
    call(tmp_path, "take", "CH-1", error="unexpected chain")


def test_local_failed_access_never_consumes_the_claim(tmp_path):
    call(tmp_path, "init", "CH-1")
    accept(tmp_path, "2020-01-01T00:00:00Z")
    assert call(tmp_path, "take", "CH-1", "--access", "denied") == {"action": "blocked", "notify": True}
    assert not call(tmp_path, "recover")["taken"]
    assert call(tmp_path, "take", "CH-1", "--access", "ok")["action"] == "read"
