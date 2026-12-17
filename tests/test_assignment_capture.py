"""Exercise discovery against synthetic client histories and schedule catalogs."""

import importlib.util
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

AFTER = "2025-01-01T00:00:00Z"
SCRIPT = Path(__file__).resolve().parents[1] / "tools/mp-assignments/capture.py"


@pytest.fixture(scope="module")
def capture():
    spec = importlib.util.spec_from_file_location("assignment_capture", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def histories(tmp_path):
    claude = tmp_path / ".claude/projects/ssh-example/a.jsonl"
    codex = tmp_path / ".codex/sessions/2025/01/01/rollout-b.jsonl"
    archive = tmp_path / ".codex/archived_sessions"
    for path in (claude.parent, codex.parent, archive):
        path.mkdir(parents=True)
    return claude, codex, archive


def write(path, *rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as stream:
        for row in rows:
            stream.write(json.dumps(row) + "\n")


def at(second):
    return f"2025-01-01T00:00:{second:02}Z"


def message(i, text="private text", session="a", **fields):
    return dict(type="user", timestamp=at(i), sessionId=session, uuid=f"m{i}", message={"content": text}, **fields)


def codex(i, kind="response_item", **payload):
    return dict(type=kind, timestamp=at(i), payload=payload)


def test_ssh_copies_workers_and_attachments(capture, tmp_path, histories):
    path, _, _ = histories
    write(
        path, message(1), message(2, isMeta=True), message(3, isSidechain=True), message(4, [{"type": "tool_result"}])
    )
    path.parent.with_name("alias").symlink_to(path.parent)
    write(path.with_name("copy.jsonl"), message(1), message(5, [{"type": "image"}], "copy"))
    write(path.with_name("agent-child.jsonl"), message(6))
    child = path.parent / "a/subagents/agent-1.jsonl"
    write(child, message(7))
    sources, rows, versions, gaps, counts = capture.discover(tmp_path, AFTER, {})
    assert not gaps and counts == {"Claude": 4, "Codex": 0}
    assert [(row["session"], row["line"]) for row in rows.values()] == [("a", 1), ("copy", 2)]
    assert "private text" not in json.dumps([sources, rows])
    write(child, message(8))
    _, again, changed, _, _ = capture.discover(tmp_path, AFTER, sources)
    assert again == rows and changed["a"] != versions["a"]


def test_archive_and_cutoff(capture, tmp_path, histories):
    _, path, archive = histories
    write(
        path,
        codex(0, "session_meta", id="b", source="vscode"),
        codex(0, role="user", content="earlier"),
        codex(1, role="user", id="u", content=[{"type": "input_text", "text": "private text"}]),
        codex(1, "event_msg", type="user_message", message="private text"),
        codex(2, role="user", content="<send_user_message_question_reply>yes"),
    )
    worker = {"subagent": {"thread_spawn": {"parent_thread_id": "b"}}}
    write(
        path.with_name("rollout-c.jsonl"),
        codex(1, "session_meta", id="c", source=worker),
        codex(3, role="user", content="work"),
    )
    sources, rows, versions, gaps, _ = capture.discover(tmp_path, AFTER, {})
    assert not gaps and set(versions) == {"b"}
    assert [(row["signal"], row["earlier_thread"]) for row in rows.values()] == [("request", True), ("reply", True)]
    assert "private text" not in json.dumps([sources, rows])
    path.rename(archive / path.name)
    cache, again, changed, gaps, _ = capture.discover(tmp_path, AFTER, sources)
    assert not gaps and again == rows and versions == changed
    _, later, _, _, _ = capture.discover(tmp_path, at(1), cache)
    assert [row["signal"] for row in later.values()] == ["reply"]


def test_scheduled_turn_and_observer(capture, tmp_path, histories):
    claude, path, _ = histories
    trigger = codex(1, "event_msg", type="task_started", turn_attribution={"turn_trigger": "cron"})
    write(claude, message(1, origin={"subkind": "scheduled-trigger"}, isMeta=True))
    write(path, codex(0, "session_meta", id="b"), trigger, trigger, codex(2, role="user", content="run"))
    src, rows, versions, gaps, _ = capture.discover(tmp_path, AFTER, {})
    assert len(gaps) == 1 and "scheduled turn" in gaps[0]
    assert [row["signal"] for row in rows.values()] == ["scheduled", "scheduled"]
    write(
        path,
        trigger,
        codex(3, role="developer", content="context"),
        codex(4, type="function_call_output", name="automation_run", output="<heartbeat>mp-metrics-observer-test"),
        codex(5, role="assistant", content="finished"),
    )
    _, again, changed, warnings, _ = capture.discover(tmp_path, AFTER, src)
    assert rows == again and changed == versions and warnings == gaps


def test_malformed_evidence_is_a_gap(capture, tmp_path, histories):
    path, _, archive = histories
    write(path, message(1), {**message(2), "timestamp": "invalid"}, {"type": "user", "message": None})
    (archive / "rollout-b.jsonl.zst").write_bytes(b"corrupt")
    sources, rows, _, gaps, _ = capture.discover(tmp_path, AFTER, {})
    assert len(rows) == 1 and sources[str(path.resolve())]["bad"] == [2, 3]
    assert len(gaps) == 2 and any("rollout-b" in gap for gap in gaps)


def test_damaged_worker_link_does_not_create_a_user_request(capture, tmp_path, histories):
    _, path, _ = histories
    worker = {"subagent": {"thread_spawn": {"parent_thread_id": ["b"]}}}
    write(path, codex(0, "session_meta", id="c", source=worker), codex(1, role="user", content="worker brief"))
    sources, rows, _, gaps, _ = capture.discover(tmp_path, AFTER, {})
    assert len(gaps) == 1 and sources[str(path.resolve())]["bad"] == [1]
    assert not rows


def test_compressed_history(capture, tmp_path, histories):
    _, _, archive = histories
    path = archive / "rollout-b.jsonl.zst"
    if sys.version_info >= (3, 14):
        from compression import zstd

        rows = [codex(0, "session_meta", id="b"), codex(1, role="user", content="ask")]
        path.write_bytes(zstd.compress("\n".join(map(json.dumps, rows)).encode()))
        _, records, _, gaps, _ = capture.discover(tmp_path, AFTER, {})
        assert not gaps and [row["line"] for row in records.values()] == [2]
    else:
        path.write_bytes(b"unavailable")
        _, records, _, gaps, _ = capture.discover(tmp_path, AFTER, {})
        assert not records and len(gaps) == 1 and "rollout-b" in gaps[0]


def test_schedule_sources(capture, tmp_path):
    tasks, missing = capture.schedules(tmp_path)
    assert not tasks and len(missing) == 2
    db = tmp_path / ".codex/sqlite/codex.db"
    db.parent.mkdir(parents=True)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE automations(id, last_run_at, next_run_at, rrule, status, prompt)")
        conn.executemany(
            "INSERT INTO automations VALUES (?, 1, 2, 'daily', 'ACTIVE', ?)",
            [("check", "private text"), ("self", "mp-metrics-observer-test")],
        )
    catalog = tmp_path / "Library/Application Support/Claude/claude-code-sessions/a/b/scheduled-tasks.json"
    catalog.parent.mkdir(parents=True)
    catalog.write_text(json.dumps({"scheduledTasks": [{"id": "example", "enabled": True, "prompt": "private text"}]}))
    tasks, missing = capture.schedules(tmp_path)
    assert not missing and [row["task"] for row in tasks] == ["example", "check"]
    assert tasks[1]["next"] == 2 and "private text" not in json.dumps(tasks)
    catalog.write_text('{"scheduledTasks": null}')
    tasks, missing = capture.schedules(tmp_path)
    assert [row["task"] for row in tasks] == ["check"] and missing == ["Claude schedule unavailable"]
