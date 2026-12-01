"""Tests that agent-trace and auth-helper run on the old system Python, and that the hooks report a broken start.

On macOS, `python3` on PATH can be the system Python 3.9. A 3.11-only import once made the PostToolUse hook
record nothing and still exit 0, so a run lost every PR record without a sign. These tests run the tools under a
3.9 interpreter when one exists, and check that an import failure reaches stderr with a non-blocking exit code.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import REPO_ROOT, IsolatedEnv
from test_agent_trace_support import base_env, recorder

TOOLS = REPO_ROOT / "tools"
MODULES = ["cli", "collect", "emit", "gate", "hook", "otlp", "show", "store"]


def find_old_python() -> str | None:
    """A Python older than 3.10 (the system 3.9 on macOS), or None."""
    for candidate in ("/usr/bin/python3", shutil.which("python3.9"), shutil.which("python3.8")):
        if not candidate or not Path(candidate).exists():
            continue
        probe = subprocess.run(
            [candidate, "-c", "import sys; print(int(sys.version_info < (3, 10)))"], capture_output=True, text=True
        )
        if probe.stdout.strip() == "1":
            return candidate
    return None


@pytest.fixture
def old_python() -> str:
    found = find_old_python()
    if found is None:
        pytest.skip("no Python older than 3.10 found (looked for /usr/bin/python3, python3.9, and python3.8)")
    return found


PR_PAYLOAD = {
    "session_id": "s1",
    "tool_name": "Bash",
    "tool_input": {"command": "gh pr create --fill"},
    "tool_response": {"stdout": "https://github.com/acme/widgets/pull/42\n", "stderr": ""},
}


def test_hook_records_a_pr_under_python_39(old_python: str, isolated_env: IsolatedEnv, tmp_path: Path) -> None:
    state = tmp_path / "state"
    (state / "sessions").mkdir(parents=True)
    (state / "sessions" / "s1.ticket").write_text("RUN-1\n")
    tool = TOOLS / "agent-trace" / "bin" / "agent-trace"
    with recorder() as server:
        result = subprocess.run(
            [old_python, str(tool), "hook"],
            env=base_env(isolated_env.env, state, server.url),
            input=json.dumps(PR_PAYLOAD),
            text=True,
            capture_output=True,
            timeout=60,
        )
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    [span] = server.spans()
    assert span["name"] == "agent_trace.pr"


@pytest.mark.parametrize("module", MODULES)
def test_agent_trace_modules_import_under_python_39(old_python: str, module: str) -> None:
    result = subprocess.run(
        [old_python, "-c", f"import sys; sys.path.insert(0, sys.argv[1]); import agent_trace.{module}"]
        + [str(TOOLS / "agent-trace")],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr


def test_auth_helper_runs_under_python_39(old_python: str) -> None:
    result = subprocess.run(
        [old_python, str(TOOLS / "auth-helper" / "bin" / "auth-helper"), "--help"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    probe = subprocess.run(
        [old_python, str(TOOLS / "auth-helper" / "libexec" / "monitoring-probe")],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert probe.returncode == 2 and "usage:" in probe.stderr, probe.stderr


@pytest.mark.parametrize("command", ["hook", "gate"])
def test_import_failure_reaches_stderr_with_a_non_blocking_exit(
    isolated_env: IsolatedEnv, tmp_path: Path, command: str
) -> None:
    """A broken start must not look like success. Exit 2 would block the tool call, so the code is 1."""
    copy = tmp_path / "agent-trace"
    shutil.copytree(TOOLS / "agent-trace", copy, ignore=shutil.ignore_patterns("__pycache__"))
    store = copy / "agent_trace" / "store.py"
    store.write_text(store.read_text() + '\nraise ImportError("cannot import name BROKEN")\n')
    result = subprocess.run(
        [sys.executable, str(copy / "bin" / "agent-trace"), command],
        env=base_env(isolated_env.env, tmp_path / "state", "http://127.0.0.1:9"),
        input=json.dumps(PR_PAYLOAD),
        text=True,
        capture_output=True,
        timeout=60,
    )
    assert result.returncode == 1
    assert "agent-trace" in result.stderr and "cannot import name BROKEN" in result.stderr


def test_auth_helper_reads_rfc3339_times_under_python_39(old_python: str) -> None:
    """Python 3.9 fromisoformat rejects "Z" and a fraction that is not 3 or 6 digits. Both are valid RFC 3339."""
    code = (
        "import sys; from importlib.machinery import SourceFileLoader as L\n"
        "m = L('auth_helper', sys.argv[1]).load_module()\n"
        "for text in ('2099-01-01T00:00:00Z', '2099-01-01T00:00:00.5Z', '2099-01-01T00:00:00.1234567+00:00'):\n"
        "    assert m.parse_time(text) is not None, text\n"
    )
    result = subprocess.run(
        [old_python, "-W", "ignore", "-c", code, str(TOOLS / "auth-helper" / "bin" / "auth-helper")],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr


def test_show_reads_iso_times_with_any_fraction_under_python_39(old_python: str) -> None:
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); from agent_trace import show\n"
        "for text in ('2026-01-01T00:00:00Z', '2026-01-01T00:00:00.5Z', '2026-01-01T00:00:00.1234567Z'):\n"
        "    assert show.iso_ns(text) is not None, text\n"
    )
    result = subprocess.run(
        [old_python, "-c", code, str(TOOLS / "agent-trace")], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
