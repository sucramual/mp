"""Check both hook payloads against fresh MCP processes with an isolated home."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class Transport(unittest.TestCase):
    def test_resume_across_clients(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            root = Path(__file__).resolve().parent

            def call(command, data=None, *args, tool="client.py"):
                p = subprocess.run(
                    [sys.executable, "-B", str(root / tool), command, *args],
                    input=json.dumps(data),
                    env={**os.environ, "HOME": str(home)},
                    cwd=home,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(p.returncode, 0, p.stderr)
                return json.loads(p.stdout) if tool == "client.py" else None

            call("init", None, "--after", "2026-01-01T00:00:00Z")
            self.assertEqual(
                set(call("tools")),
                {"mp_status", "mp_history", "mp_resume", "mp_checkpoint", "mp_preflight", "mp_execute", "mp_reconcile"},
            )
            for folder in [".claude/projects/p", ".codex/sessions/2026/01/03", ".codex/archived_sessions"]:
                (home / folder).mkdir(parents=True)
            message = dict(role="user", content=[dict(type="text", text="private task body")])
            record = dict(sessionId="c", uuid="m", timestamp="2026-01-02T00:00:00Z", type="user", message=message)
            (home / ".claude/projects/p/c.jsonl").write_text(json.dumps(record) + "\n")
            call("Claude", dict(session_id="c", hook_event_name="UserPromptSubmit"), tool="hooks.py")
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
            call("Codex", dict(session_id="two", hook_event_name="Stop"), tool="hooks.py")
            view = call("snapshot")
            self.assertEqual(len(view["signals"]), 2)
            self.assertNotIn("private task body", json.dumps(view))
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
            self.assertEqual(resumed["assignment"], key)
            self.assertEqual(resumed["checkpoint"]["next_step"], "Confirm result")
            self.assertEqual(call("status")["all"]["started"], 1)
            self.assertEqual(sum(e["kind"] == "TurnObserved" for e in call("history")["events"]), 2)
