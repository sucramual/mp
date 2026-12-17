"""Exercise the installed hooks with a recording client and an isolated home."""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import REPO_ROOT

SCRIPT = REPO_ROOT / "tools" / "mp-assignments" / "hooks.py"
CLAUDE = ".claude/settings.json"
CODEX = ".codex/hooks.json"
PROMPT = {"hook_event_name": "UserPromptSubmit", "session_id": "s-1", "prompt": "private prompt"}


@pytest.fixture
def hook(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    folder = tmp_path / "mp's hooks"
    folder.mkdir()
    (folder / "client.py").write_text(
        """import json, sys
from pathlib import Path
assert sys.argv[1:] == ["observe"] and sys.dont_write_bytecode
with (Path.home() / "observations").open("a") as log:
    print(json.dumps(json.load(sys.stdin)), file=log)
print("private client output")
print("private client error", file=sys.stderr)
"""
    )
    return Path(shutil.copy(SCRIPT, folder / "hooks.py"))


def run(hook: Path, action: str, data: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, hook, action], input=data, capture_output=True, text=True, timeout=20)


def observations(home: Path) -> list[dict]:
    return [json.loads(line) for line in (home / "observations").read_text().splitlines()]


def test_installed_commands_run_once_and_keep_existing_settings(hook: Path, tmp_path: Path) -> None:
    claude = tmp_path / CLAUDE
    claude.parent.mkdir()
    other = {"hooks": [{"type": "command", "command": "my-helper hooks.py Claude"}]}
    permissions = {"deny": ["Bash(curl *)"]}
    claude.write_text(json.dumps({"permissions": permissions, "hooks": {"Stop": [other], "SessionStart": [other]}}))
    claude.chmod(0o600)
    first = run(hook, "install")
    assert first.returncode == 0, first.stderr
    paths = {claude: "Claude", tmp_path / CODEX: "Codex"}
    original = {path: path.stat().st_mtime_ns for path in paths}
    second = run(hook, "install")
    assert second.returncode == 0, second.stderr
    assert {path: path.stat().st_mtime_ns for path in paths} == original
    assert claude.stat().st_mode & 0o777 == 0o600
    assert not (tmp_path / ".codex/config.toml").exists()
    for path, provider in paths.items():
        settings = json.loads(path.read_text())
        hooks = settings.pop("hooks")
        if path == claude:
            assert settings == {"permissions": permissions}
            assert hooks.pop("SessionStart") == [other]
            assert hooks["Stop"].pop(0) == other
        else:
            assert settings == {}
        assert set(hooks) == {"UserPromptSubmit", "Stop"}
        for event, groups in hooks.items():
            [group] = groups
            [entry] = group["hooks"]
            assert entry["type"] == "command" and entry["async"] is True and 0 < entry["timeout"] <= 20
            payload = {**PROMPT, "hook_event_name": event, "cwd": "/private/path", "last_assistant_message": "private"}
            result = subprocess.run(
                entry["command"], shell=True, cwd=tmp_path, input=json.dumps(payload), capture_output=True, text=True
            )
            assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
            record = observations(tmp_path)[-1]
            assert re.fullmatch("[0-9a-f]{64}", record.pop("key"))
            assert record == {"provider": provider, "phase": event, "session": "s-1"}
    assert len(observations(tmp_path)) == 4


@pytest.mark.parametrize(
    "bad", ["{", "[]", '{"hooks": []}', '{"hooks":{"Stop":[{"hooks":{}}]}}', '{"hooks":{"Stop":[]},"hooks":{}}']
)
def test_invalid_second_file_leaves_both_untouched(hook: Path, tmp_path: Path, bad: str) -> None:
    codex = tmp_path / CODEX
    codex.parent.mkdir()
    codex.write_text(bad)
    result = run(hook, "install")
    assert result.returncode != 0 and "hooks.json" in result.stderr
    assert codex.read_text() == bad
    assert not (tmp_path / CLAUDE).exists()


@pytest.mark.parametrize(("provider", "field"), [("Claude", "prompt_id"), ("Codex", "turn_id")])
def test_keys_distinguish_phases_and_turns_without_using_prompt_text(
    hook: Path, tmp_path: Path, provider: str, field: str
) -> None:
    data = {**PROMPT, field: "turn-1"}
    variants = [data, {**data, "prompt": "edited"}, {**data, "hook_event_name": "Stop"}, {**data, field: "turn-2"}]
    for payload in [*variants, PROMPT, PROMPT]:
        result = run(hook, provider, json.dumps(payload))
        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    first, again, stop, other, missing, missing_again = [record["key"] for record in observations(tmp_path)]
    assert first == again
    assert len({first, stop, other, missing, missing_again}) == 5


def test_skips_subagents_and_unrelated_events(hook: Path, tmp_path: Path) -> None:
    for change in ({"agent_id": "worker"}, {"hook_event_name": "SubagentStop"}, {"hook_event_name": "PreToolUse"}):
        result = run(hook, "Claude", json.dumps({**PROMPT, **change}))
        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert not (tmp_path / "observations").exists()


@pytest.mark.parametrize("bad", ["private", "[]", json.dumps({**PROMPT, "session_id": "/private/path"})])
def test_malformed_input_warns_without_forwarding_or_blocking(hook: Path, tmp_path: Path, bad: str) -> None:
    result = run(hook, "Codex", bad)
    assert result.returncode == 0 and result.stdout == ""
    assert "invalid" in result.stderr and "private" not in result.stderr
    assert not (tmp_path / "observations").exists()


def test_client_failure_cannot_block_the_prompt_or_leak_diagnostics(hook: Path) -> None:
    hook.with_name("client.py").write_text('print("private")\nraise SystemExit("private")\n')
    result = run(hook, "Claude", json.dumps(PROMPT))
    assert result.returncode == 0 and result.stdout == ""
    assert "failed" in result.stderr and "private" not in result.stderr
