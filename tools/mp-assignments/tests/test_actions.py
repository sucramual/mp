"""Exercise the compiled CLI with controlled login and GitHub responses."""

import json
import os
import shutil
import subprocess
import sys

import pytest
from test_mcp import BIN


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    home = tmp_path
    monkeypatch.setenv("HOME", str(home))
    cfg = home / ".config/mp/assignments.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"repositories": ["example/project"]}))
    cfg.chmod(0o600)
    script = home / "tools/auth-helper/bin/auth-helper"
    script.parent.mkdir(parents=True)
    app = home / "tools/mp-assignments/mp-assignments"
    app.parent.mkdir()
    shutil.copy(BIN, app)
    monkeypatch.setenv("PATH", str(home) + os.pathsep + os.environ["PATH"])
    calls = home / "calls"
    calls.touch()
    for executable in [script, home / "gh"]:
        executable.write_text(
            f"#!{sys.executable}\n"
            + """
import json, sys, os, signal
from pathlib import Path
home=Path.home()
login='--only-required' in sys.argv
with (home/'calls').open('a') as log:
    print('login' if login else 'gh',file=log)
if not login:
    assert sys.argv[1:]==['api','--hostname','github.com','--method','GET','repos/example/project']
    print(json.dumps(dict(full_name='example/project',id=8,permissions={'pull':True})))
    sys.exit(0)
mode=(home/'mode').read_text()
if mode=='redirect':
    cfg=home/'.config/mp/assignments.json'
    cfg.write_text(json.dumps(dict(repositories=['example/project'], database=str(home/'other.db'))))
if mode=='interrupt':
    os.kill(os.getppid(),signal.SIGKILL)
ok=mode!='expired'
rows=[] if mode=='missing' else [dict(name='gh',account='secret-account',warning='private',
    expires_source='unknown',status='ok' if ok else 'expired')]
print(json.dumps(dict(ok=ok,providers=rows)))
sys.exit(int(not ok))
"""
        )
        executable.chmod(0o700)
    cl = home / ".claude/projects/p/one.jsonl"
    cl.parent.mkdir(parents=True)
    cl.write_text(
        json.dumps(
            dict(
                type="user",
                timestamp="2026-01-01T01:00:00Z",
                uuid="a",
                sessionId="one",
                message=dict(role="user", content="task"),
            )
        )
        + "\n"
    )

    def run(op, data=None, *args):
        p = subprocess.run([app, op, *args], input=json.dumps(data), capture_output=True, text=True, timeout=15)
        if p.returncode:
            raise ValueError(p.stderr or f"exit {p.returncode}")
        return json.loads(p.stdout)

    run("init", None, "--after", "2026-01-01T00:00:00Z")
    assignment = next(iter(run("scan")["signals"]))
    return (
        run,
        dict(assignment=assignment, step="read", action="github_repository", repository="example/project"),
        home / "mode",
        calls,
    )


def test_deny_before_execution(runtime):
    run, req, _, calls = runtime
    denied = run("execute", dict(req, repository="example/other"))
    assert denied["state"] == "denied"
    assert run("resume", dict(assignment=req["assignment"]))["steps"]["read"] == denied
    with pytest.raises(ValueError, match="different request"):
        run("execute", req)
    with pytest.raises(ValueError, match="unknown input"):
        run("execute", dict(req, assignment="0" * 16))
    assert calls.read_text() == ""


def test_expired_then_restored_then_replayed(runtime):
    run, req, mode, calls = runtime
    mode.write_text("expired")
    assert run("execute", req) == dict(state="blocked", reason="expired")
    assert calls.read_text().splitlines() == ["login"]
    mode.write_text("ok")
    result = run("execute", req)
    assert result == dict(state="verified", repository_id=8)
    assert run("execute", req) == result
    assert calls.read_text().splitlines() == ["login", "login", "gh"]
    assert "secret-account" not in str(run("snapshot"))
    assert run("resume", dict(assignment=req["assignment"]))["steps"]["read"] == result


def test_horizon_preserves_uncertainty(runtime):
    run, req, mode, calls = runtime
    mode.write_text("ok")
    response = run("preflight", dict(assignment=req["assignment"], required=["gh"], horizon="2h"))
    assert response["uncertain"] == ["gh"]
    assert "private" not in str(response)
    assert calls.read_text().splitlines() == ["login"]


def test_missing_identity_evidence(runtime):
    run, req, mode, calls = runtime
    mode.write_text("missing")
    assert run("execute", req) == dict(state="blocked", reason="error")
    assert calls.read_text().splitlines() == ["login"]
    assert run("status")["all"]["started"] == 0


def test_interruption_requires_reconciliation(runtime):
    run, req, mode, calls = runtime
    mode.write_text("interrupt")
    with pytest.raises(ValueError, match="exit -9"):
        run("execute", req)
    assert run("execute", req) == dict(state="interrupted")
    assert calls.read_text().splitlines() == ["login"]


@pytest.mark.parametrize("op", ["execute", "preflight"])
def test_login_cannot_move_a_receipt_to_another_register(runtime, op):
    run, req, mode, calls = runtime
    home = mode.parent
    other = home / "other.db"
    cfg = home / ".config/mp/assignments.json"
    original = cfg.read_text()
    cfg.write_text(json.dumps(dict(database=str(other))))
    run("init", None, "--after", "2026-01-01T00:00:00Z")
    before = other.read_bytes()
    cfg.write_text(original)
    mode.write_text("redirect")
    payload = req if op == "execute" else dict(assignment=req["assignment"], required=["gh"], horizon="2h")
    with pytest.raises(ValueError, match="register changed"):
        run(op, payload)
    assert calls.read_text().splitlines() == ["login"]
    assert other.read_bytes() == before
    cfg.write_text(original)
    if op == "execute":
        assert run("execute", req) == dict(state="interrupted")
        assert calls.read_text().splitlines() == ["login"]
