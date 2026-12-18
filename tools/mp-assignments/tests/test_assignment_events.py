"""Check replay, scoring and private data boundaries across both providers."""

import hashlib
import json
import sqlite3

import pytest
from test_mcp import command

AFTER = "2026-01-01T00:00:00Z"
NOW = "2026-01-02T00:00:00Z"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))

    class Registry:
        @staticmethod
        def database():
            return tmp_path / ".local/state/mp-assignments/events.sqlite3"

        @staticmethod
        def execute(op, data=None):
            if op == "review" and "expected" not in data:
                data = dict(data, expected=command("snapshot")["versions"])
            if op == "history" and data:
                return command("history", None, "--after", str(data["after"]))
            return command(op, data)

    ledger = Registry()
    for sub in (".claude/projects/project", ".codex/sessions/2026/01/02", ".codex/archived_sessions"):
        (tmp_path / sub).mkdir(parents=True)
    command("init", None, "--after", AFTER)
    return ledger


def seed(home):
    message = {"role": "user", "content": [{"type": "text", "text": "do not retain this prompt"}]}
    claude = home / ".claude/projects/project/one.jsonl"
    claude.write_text(
        json.dumps({"timestamp": NOW, "type": "user", "sessionId": "one", "uuid": "123", "message": message}) + "\n"
    )
    codex = home / ".codex/sessions/2026/01/02/rollout-two.jsonl"
    codex.write_text(
        json.dumps({"type": "session_meta", "payload": {"id": "two", "source": "vscode"}})
        + "\n"
        + json.dumps({"timestamp": NOW, "type": "response_item", "payload": {**message, "id": "t1", "type": "message"}})
        + "\n"
    )


def test_restart_and_handoff(store, tmp_path):
    seed(tmp_path)
    before = store.execute("scan")
    assert len(before["signals"]) == 2
    a, b = sorted(before["signals"], key=lambda k: before["signals"][k]["provider"])
    assert before["signals"][a]["provider"] == "Claude"
    assert before["signals"][b]["provider"] == "Codex"
    assert store.execute("scan")["signals"] == before["signals"]
    rows = [
        dict(
            id=a,
            kind="technical",
            outcome="Blocked",
            goal="Check result",
            pending=["L3 approval"],
            evidence="L4 waiting",
            complete="H",
        ),
        dict(id=b, kind="continue", parent=a, evidence="L1 handoff"),
    ]
    store.execute("review", {"changes": rows})
    state = store.execute("snapshot")
    assert state["reviews"][b]["parent"] == a
    assert state["reviews"][a]["pending"] == ["L3 approval"]
    assert state["signals"][a]["metrics_version"] == "v0.1"
    assert "do not retain this prompt" not in json.dumps(state)
    with sqlite3.connect(store.database()) as conn:
        records = conn.execute("SELECT kind,payload FROM events ORDER BY seq").fetchall()
        assert "do not retain this prompt" not in str(records)
        assert [r[0] for r in records].count("AssignmentStarted") == 1
        assert [r[0] for r in records].count("InputObserved") == 2
        conn.execute("DELETE FROM cache")
        with pytest.raises(sqlite3.IntegrityError, match="append only"):
            conn.execute("DELETE FROM events")
    replay = store.execute("snapshot")
    assert replay["reviews"] == state["reviews"]
    assert replay["signals"] == state["signals"]
    assert store.execute("status")["all"]["started"] == 1


def test_recovery_follows_linked_input(store, tmp_path):
    seed(tmp_path)
    parent, child = store.execute("scan")["signals"]
    checkpoint = dict(assignment=child, expected=0, next_step="Check the result", evidence="L5")
    store.execute("checkpoint", checkpoint)
    store.execute(
        "review",
        {
            "changes": [
                dict(id=parent, kind="technical", goal="Check", evidence="L1", outcome="Unfinished"),
                dict(id=child, kind="continue", parent=parent, evidence="L4 transfer"),
            ]
        },
    )
    for key in (parent, child):
        result = store.execute("resume", dict(assignment=key))
        assert result["assignment"] == parent
        assert result["checkpoint"]["evidence"] == "L5"
    with pytest.raises(ValueError, match="stale checkpoint"):
        store.execute("checkpoint", checkpoint)
    assert store.execute("resume", dict(assignment=parent))["checkpoint"]["revision"] == 1


def test_hook_changes_evidence_during_review(store, tmp_path):
    seed(tmp_path)
    original = store.execute("scan")
    key = next(k for k, v in original["signals"].items() if v["provider"] == "Claude")
    with (tmp_path / ".claude/projects/project/one.jsonl").open("a") as stream:
        print(
            json.dumps(
                {"type": "assistant", "sessionId": "one", "timestamp": NOW, "message": {"content": "new result"}}
            ),
            file=stream,
        )
    store.execute("scan")
    changes = [dict(id=key, kind="technical", goal="Check", evidence="L1", outcome="Unfinished")]
    with pytest.raises(ValueError, match="evidence changed"):
        store.execute("review", dict(changes=changes, expected=original["versions"]))
    assert not store.execute("snapshot")["reviews"]


def test_delayed_link_keeps_latest_checkpoint_and_both_receipts(store, tmp_path):
    seed(tmp_path)
    parent, child = store.execute("scan")["signals"]
    for key, step in ((child, "Run check"), (parent, "Check done, verify result")):
        store.execute("checkpoint", dict(assignment=key, expected=0, next_step=step, evidence="L3"))
        store.execute(
            "execute", dict(assignment=key, step="read", action="github_repository", repository="example/app")
        )
    store.execute(
        "review",
        {
            "changes": [
                dict(id=parent, kind="technical", goal="Check", evidence="L1", outcome="Unfinished"),
                dict(id=child, kind="continue", parent=parent, evidence="L4 transfer"),
            ]
        },
    )
    result = store.execute("resume", dict(assignment=parent))
    assert result["checkpoint"]["next_step"] == "Check done, verify result"
    assert result["checkpoint"]["revision"] == 2
    assert len(result["steps"]) == 2


def test_invalid_batch_never_changes_history(store, tmp_path):
    seed(tmp_path)
    state = store.execute("scan")
    a, b = list(state["signals"])
    review = dict(id=b, kind="technical", goal="Deliver", evidence="L2", outcome="Unattended", proof="L5")
    with pytest.raises(ValueError, match="human coverage"):
        store.execute("review", {"changes": [dict(id=a, kind="exclude", evidence="duplicate"), review]})
    assert store.execute("snapshot")["reviews"] == {}
    with pytest.raises(ValueError, match="comparison not ready"):
        store.execute("reported")
    assert "reported" not in store.execute("snapshot")


def test_hook_idempotency_and_replay(store):
    request = dict(provider="Claude", session="a", phase="UserPromptSubmit", key="a" * 64)
    store.execute("observe", request)
    store.execute("observe", request)
    store.execute("observe", dict(request, provider="Codex", phase="Stop"))
    rows = store.execute("history")["events"]
    assert [r["kind"] for r in rows if r["kind"] == "TurnObserved"] == ["TurnObserved"] * 2
    assert store.execute("status")["all"]["started"] == 0
    with pytest.raises(ValueError, match="invalid observation"):
        store.execute("observe", dict(request, phase="Pass"))
    assert store.execute("history", dict(after=rows[-1]["seq"]))["events"] == []


def test_missing_register_does_not_reset(store):
    db = store.database()
    assert db.exists()
    db.rename(db.with_suffix(".saved"))
    with pytest.raises(ValueError, match="missing"):
        store.execute("status")
    assert not db.exists()


def test_rescan_keeps_the_existing_id_of_a_structured_automation(store, tmp_path):
    # The old client derived missing IDs from the Python string form of structured output.
    output = [dict(type="input_text", text="<automation_id>test</automation_id>")]
    item = dict(
        type="response_item",
        timestamp="2026-02-01T12:00:00Z",
        payload=dict(type="function_call_output", name="automation_run", output=output),
    )
    line = json.dumps(item) + "\n"
    path = tmp_path / ".codex/sessions/rollout-zz.jsonl"
    path.write_text(json.dumps(dict(type="session_meta", payload=dict(id="zz", source="cli"))) + "\n" + line)
    stamp = "2026-02-01T12:00:00.000000Z"
    uid = stamp + hashlib.sha256(str(output).encode()).hexdigest()
    key = hashlib.sha256(f"Codex/zz/{uid}".encode()).hexdigest()[:16]
    signal = dict(
        id=key,
        at=stamp,
        source_hash=hashlib.sha256(line.encode()).hexdigest(),
        session="zz",
        provider="Codex",
        signal="scheduled",
        earlier_thread=False,
        task="test",
        line=2,
    )
    with sqlite3.connect(store.database()) as conn:
        conn.execute(
            "INSERT INTO events(at,kind,payload,dedupe) VALUES(?,?,?,?)",
            (stamp, "InputObserved", json.dumps(signal), "input:" + key),
        )
    for _ in range(2):
        state = store.execute("scan")
        assert list(state["signals"]) == [key]
        assert state["sources"][str(path.resolve())]["inputs"][0]["id"] == key
        assert state["gaps"] == []
