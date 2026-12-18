"""Check public, private observer and task access over fresh stdio connections."""

import json
import os
import subprocess
from pathlib import Path

import pytest

BIN = (
    Path(os.environ.get("CARGO_TARGET_DIR", Path(__file__).resolve().parents[1] / "target")).resolve()
    / "debug/mp-assignments"
)
PUBLIC = {"mp_status", "mp_reconcile", "mp_history", "mp_resume", "mp_checkpoint", "mp_execute", "mp_preflight"}
PRIVATE = {"mp_observe", "mp_review", "mp_snapshot", "mp_scan", "mp_reported"}


def command(op, data=None, *args):
    p = subprocess.run([BIN, op, *args], input=json.dumps(data), capture_output=True, text=True, timeout=15)
    if p.returncode:
        raise ValueError(p.stderr)
    return json.loads(p.stdout)


@pytest.fixture
def connect(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    command("init", None, "--after", "2026-01-01T00:00:00Z")
    providers = []

    def start(*args):
        p = subprocess.Popen([BIN, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        providers.append(p)

        def rpc(method, params, request_id=1):
            packet = dict(jsonrpc="2.0", method=method, params=params)
            if request_id:
                packet["id"] = request_id
            print(json.dumps(packet), file=p.stdin, flush=True)
            if request_id:
                return json.loads(p.stdout.readline())["result"]

        rpc(
            "initialize", dict(protocolVersion="2025-06-18", capabilities={}, clientInfo=dict(name="test", version="1"))
        )
        rpc("notifications/initialized", {}, None)
        return rpc

    yield start
    for p in providers:
        p.stdin.close()
        p.wait(timeout=10)


def tools(rpc):
    return {t["name"] for t in rpc("tools/list", {})["tools"]}


def rpc_call(rpc, name, **args):
    result = rpc("tools/call", dict(name=name, arguments=args))
    text = result["content"][0]["text"]
    if result.get("isError"):
        raise ValueError(text)
    return json.loads(text)


def test_role_boundaries(connect, tmp_path):
    public = connect()
    observer = connect("--observer")
    grant = tmp_path / "grant.json"
    command("enroll", None, "--stream", "check", "--grant", grant)
    task = connect("--task", grant)
    assert tools(public) == PUBLIC
    assert tools(observer) == PUBLIC | PRIVATE
    assert tools(task) == {"mp_stream_read", "mp_stream_append"}
    before = rpc_call(public, "mp_history")
    assert len(before["events"]) == 1
    for client, name in [(public, "mp_scan"), (public, "mp_stream_read"), (task, "mp_scan"), (task, "mp_status")]:
        with pytest.raises(ValueError, match="unknown tool"):
            rpc_call(client, name)
    with pytest.raises(ValueError, match="invalid arguments"):
        rpc_call(public, "mp_history", after=0, extra="secret")
    assert rpc_call(observer, "mp_history") == before
    assert rpc_call(task, "mp_stream_read") == dict(version=0, events=[])


def test_preview_replay_after_restart(connect, tmp_path):
    # A stale request and a later successful preview on another commit are separate facts.
    grant = tmp_path / "preview.json"
    command("enroll", None, "--stream", "preview", "--grant", grant)
    first = connect("--task", grant)

    def event(kind, sha):
        data = json.dumps(dict(pr=17, sha=sha), sort_keys=True)
        return dict(type=kind, at="2026-01-01T00:00:00Z", data=data)

    rejected = event("RequestRejected", "a" * 40)
    published = event("PreviewPublished", "b" * 40)
    assert rpc_call(first, "mp_stream_append", expected=0, events=[rejected]) == {"version": 1}
    second = connect("--task", grant)
    assert rpc_call(second, "mp_stream_append", expected=0, events=[rejected]) == {"version": 1}
    assert rpc_call(second, "mp_stream_append", expected=1, events=[published]) == {"version": 2}
    history = rpc_call(connect("--task", grant), "mp_stream_read")
    assert history == dict(version=2, events=[dict(seq=1, **rejected), dict(seq=2, **published)])
    open_cases = set()
    for record in history["events"]:
        payload = json.loads(record["data"])
        key = payload["pr"], payload["sha"]
        if record["type"] == "RequestRejected":
            open_cases.add(key)
        elif record["type"] == "PreviewPublished":
            open_cases.discard(key)
    assert open_cases == {(17, "a" * 40)}
    assert rpc_call(connect(), "mp_status")["all"]["started"] == 0


def test_resume_across_clients(connect, tmp_path):
    home = tmp_path
    public = connect()
    observer = connect("--observer")

    def call(command, data=None, tool=None):
        if tool:
            subprocess.run([BIN, "hook", command], input=json.dumps(data), text=True, check=True, timeout=20)
            return
        if command == "tools":
            return tools(public)
        if command in ("review", "snapshot"):
            return rpc_call(observer, "mp_" + command, **(data or {}))
        return rpc_call(connect() if command == "resume" else public, "mp_" + command, **(data or {}))

    assert set(call("tools")) == PUBLIC
    for folder in [".claude/projects/p", ".codex/sessions/2026/01/03", ".codex/archived_sessions"]:
        (home / folder).mkdir(parents=True)
    message = dict(role="user", content=[dict(type="text", text="private task body")])
    record = dict(sessionId="c", uuid="m", timestamp="2026-01-02T00:00:00Z", type="user", message=message)
    (home / ".claude/projects/p/c.jsonl").write_text(json.dumps(record) + "\n")
    call("Claude", dict(session_id="c", hook_event_name="UserPromptSubmit"), tool=True)
    key = call("status")["inputs"][0]["id"]
    call("checkpoint", dict(assignment=key, expected=0, evidence="L4", next_step="Confirm result"))
    f = home / ".codex/sessions/2026/01/03/rollout-two.jsonl"
    meta = dict(type="session_meta", payload=dict(id="two", source="vscode"))
    item = dict(
        timestamp="2026-01-03T00:00:00Z",
        type="response_item",
        payload={**message, "id": "q", "type": "message"},
    )
    f.write_text(json.dumps(meta) + "\n" + json.dumps(item) + "\n")
    call("Codex", dict(session_id="two", hook_event_name="Stop"), tool=True)
    view = call("snapshot")
    assert len(view["signals"]) == 2
    assert "private task body" not in json.dumps(view)
    child = next(k for k in view["signals"] if k != key)
    call(
        "review",
        dict(
            changes=[
                dict(id=key, kind="technical", outcome="Unfinished", goal="Check", evidence="L1"),
                dict(id=child, kind="continue", parent=key, evidence="L2 transfer"),
            ],
            expected=view["versions"],
        ),
    )
    resumed = call("resume", dict(assignment=child))
    assert resumed["assignment"] == key
    assert resumed["checkpoint"]["next_step"] == "Confirm result"
    assert call("status")["all"]["started"] == 1
    assert sum(e["kind"] == "TurnObserved" for e in call("history")["events"]) == 2


def test_summary_uses_the_same_committed_scan(connect):
    state = command("scan")
    assert state["summary"]["as_of"] == state["scanned"]
    assert state["summary"]["all"]["started"] == 0
    assert state["summary"]["members"] == []
    assert "summary" not in rpc_call(connect("--observer"), "mp_snapshot")
