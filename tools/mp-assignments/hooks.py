"""Opt in with 'python hooks.py install'. The background commands only report session activity."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT = Path(__file__).resolve()
SETTINGS = {"Claude": ".claude/settings.json", "Codex": ".codex/hooks.json"}
EVENTS = ("UserPromptSubmit", "Stop")


def unique_settings(pairs: list[tuple[str, object]]) -> dict:
    settings = dict(pairs)
    if len(settings) != len(pairs):
        raise ValueError("duplicate key in settings")
    return settings


def prepare(path: Path, provider: str) -> str | None:
    if path.is_symlink():
        raise ValueError("refusing to replace a settings symlink")
    settings = json.loads(path.read_text(), object_pairs_hook=unique_settings) if path.exists() else {}
    if not isinstance(settings, dict) or not isinstance(settings.setdefault("hooks", {}), dict):
        raise ValueError("expected a settings object with a hooks object")
    command = shlex.join([sys.executable, "-B", str(SCRIPT), provider])
    entry = {"type": "command", "command": command, "async": True, "timeout": 15}
    changed = False
    for event in EVENTS:
        groups = settings["hooks"].setdefault(event, [])
        if not isinstance(groups, list):
            raise ValueError(f"expected an array at hooks.{event}")
        for group in groups:
            handlers = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(handlers, list) or not all(isinstance(handler, dict) for handler in handlers):
                raise ValueError(f"invalid hook group at hooks.{event}")
        if not any(handler.get("command") == command for group in groups for handler in group["hooks"]):
            groups.append({"hooks": [entry]})
            changed = True
    return json.dumps(settings, indent=2, ensure_ascii=False, allow_nan=False) + "\n" if changed else None


def install() -> int:
    changes = {}
    try:
        # Check both files before changing either one. Do not grant trust or enable disabled hooks.
        for provider, relative in SETTINGS.items():
            path = Path.home() / relative
            content = prepare(path, provider)
            if content is not None:
                changes[path] = content
        for path, content in changes.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(dir=path.parent)
            try:
                with os.fdopen(fd, "w") as output:
                    output.write(content)
                if path.exists():
                    os.chmod(temporary, path.stat().st_mode & 0o777)
                os.replace(temporary, path)
            finally:
                Path(temporary).unlink(missing_ok=True)
    except (OSError, ValueError) as error:
        print(f"Cannot install mp hooks in {path.name}: {error}", file=sys.stderr)
        return 1
    return 0


def observe(provider: str) -> None:
    try:
        data = json.load(sys.stdin)
        if not isinstance(data, dict):
            raise ValueError
        event = data.get("hook_event_name")
        if event not in EVENTS or data.get("agent_id"):
            return
        session = data.get("session_id")
        if not isinstance(session, str) or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,160}", session):
            raise ValueError
        # Without an ID, even two identical prompts can be separate turns.
        turn = data.get("turn_id") or data.get("prompt_id")
        if isinstance(turn, str) and turn.strip():
            key = hashlib.sha256(json.dumps([provider, session, event, turn]).encode()).hexdigest()
        else:
            key = secrets.token_hex(32)
        record = {"provider": provider, "session": session, "phase": event, "key": key}
        subprocess.run(
            [sys.executable, "-B", SCRIPT.with_name("client.py"), "observe"],
            input=json.dumps(record).encode(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=12,
        )
    except (ValueError, RecursionError):
        print("mp: invalid hook input", file=sys.stderr)
    except (OSError, subprocess.SubprocessError):
        print("mp: session observation failed", file=sys.stderr)


if __name__ == "__main__":
    if sys.argv[1:] == ["install"]:
        sys.exit(install())
    if len(sys.argv) != 2 or sys.argv[1] not in SETTINGS:
        sys.exit("Usage: python hooks.py install|Claude|Codex")
    observe(sys.argv[1])
