"""No silent grants, credential disclosure, or repeated calls after a handoff."""

import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools/mp-assignments"))
    mod = importlib.import_module("assignments")
    cfg = tmp_path / ".config/mp/assignments.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"repositories": ["example/project"]}))
    cfg.chmod(0o600)
    cl = tmp_path / ".claude/projects/project/one.jsonl"
    cl.parent.mkdir(parents=True)
    cl.write_text(
        json.dumps(
            {
                "type": "user",
                "timestamp": "2026-01-01T01:00:00Z",
                "uuid": "a",
                "sessionId": "one",
                "message": {"role": "user", "content": "task"},
            }
        )
        + "\n"
    )
    mod.initialize("2026-01-01T00:00:00Z")
    assignment = next(iter(mod.execute("scan")["signals"]))
    return mod, dict(assignment=assignment, step="read", action="github_repository", repository="example/project")


def test_deny_before_execution(runtime, monkeypatch):
    mod, req = runtime
    monkeypatch.setattr(mod.actions, "run", lambda *a: pytest.fail("no external calls on denial"))
    denied = mod.execute("execute", dict(req, repository="example/other"))
    assert denied["state"] == "denied"
    assert mod.execute("resume", dict(assignment=req["assignment"]))["steps"]["read"]["state"] == "denied"
    with pytest.raises(ValueError, match="different request"):
        mod.execute("execute", req)
    with pytest.raises(ValueError, match="unknown input"):
        mod.execute("execute", dict(req, assignment="0" * 16))


def test_expired_then_restored_then_replayed(runtime, monkeypatch):
    mod, req = runtime
    calls = []

    def reply(argv):
        calls.append(argv)
        if "--only-required" in argv:
            ok = len(calls) > 1
            report = dict(
                ok=ok, providers=[dict(name="gh", account="secret-account", status="ok" if ok else "expired")]
            )
            return SimpleNamespace(returncode=int(not ok), stdout=json.dumps(report), stderr="private")
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps(dict(full_name="example/project", id=8, permissions={"pull": True})),
            stderr="",
        )

    monkeypatch.setattr(mod.actions, "run", reply)
    assert mod.execute("execute", req)["state"] == "blocked"
    assert len(calls) == 1
    result = mod.execute("execute", req)
    assert result["state"] == "verified"
    assert len(calls) == 3
    assert mod.execute("execute", req) == result
    assert len(calls) == 3
    assert "secret-account" not in str(mod.execute("snapshot"))
    assert mod.execute("resume", dict(assignment=req["assignment"]))["steps"]["read"] == result


def test_horizon_preserves_uncertainty(runtime, monkeypatch):
    mod, req = runtime
    report = dict(ok=True, providers=[dict(name="gh", status="ok", expires_source="unknown", warning="private")])
    monkeypatch.setattr(mod.actions, "run", lambda argv: SimpleNamespace(returncode=0, stdout=json.dumps(report)))
    response = mod.execute("preflight", dict(assignment=req["assignment"], required=["gh"], horizon="2h"))
    assert response["uncertain"] == ["gh"]
    assert "private" not in str(response)


def test_missing_identity_evidence(runtime, monkeypatch):
    mod, req = runtime
    monkeypatch.setattr(
        mod.actions, "run", lambda argv: SimpleNamespace(returncode=0, stdout='{"ok":true,"providers":[]}', stderr="")
    )
    assert mod.execute("execute", req)["state"] == "blocked"
    assert mod.execute("status")["all"]["started"] == 0


def test_interruption_requires_reconciliation(runtime, monkeypatch):
    mod, req = runtime

    def stop(argv):
        raise KeyboardInterrupt

    monkeypatch.setattr(mod.actions, "run", stop)
    with pytest.raises(KeyboardInterrupt):
        mod.execute("execute", req)
    assert mod.execute("execute", req)["state"] == "interrupted"
