"""Black-box tests for config/agent-hooks: the guard_irreversible PreToolUse hook and its installer.

The hook runs as a subprocess with hook JSON on stdin, as Claude Code and Codex run it.
It allows with exit 0 and no output, and blocks with exit 2 and a reason on stderr.
The installer runs on temp settings files; the tests parse the JSON it writes.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import REPO_ROOT

GUARD = REPO_ROOT / "config/agent-hooks/guard_irreversible.py"
INSTALLER = REPO_ROOT / "config/agent-hooks/install_hooks.py"
SHA = "0123456789abcdef0123456789abcdef01234567"

# Reason fragments. Each names the safe form that the agent must use instead.
PIN_REASON = "--match-head-commit <full 40-character head SHA you reviewed>"
VARIABLE_REASON = "shell variable is not accepted"
ADMIN_REASON = "--admin"
AUTO_REASON = "--auto"
REST_REASON = "-f sha=<full 40-character head SHA you reviewed>"
REST_INPUT_REASON = "pass -f sha=<sha> inline"
BYPASS_REASON = "bypass_rules"
GRAPHQL_REASON = 'expectedHeadOid: "<sha>"'
AUTO_MERGE_REASON = "enablePullRequestAutoMerge"
SPACELIFT_REASON = "Spacelift is read-only for agents"
PARSE_REASON = "could not parse its input"


def run_guard(stdin: str, cwd: Path, shell: str = "/bin/zsh") -> subprocess.CompletedProcess[str]:
    """Run the hook as an agent whose login shell is `shell` runs it. The agent passes SHELL on to the hook."""
    env = {**os.environ, "SHELL": shell}
    return subprocess.run(
        [sys.executable, str(GUARD)], input=stdin, cwd=cwd, text=True, capture_output=True, timeout=30, env=env
    )


def bash(command: str | list[str], cwd: Path, tool: str = "Bash") -> str:
    return json.dumps({"tool_name": tool, "tool_input": {"command": command}, "cwd": str(cwd)})


BLOCKED = [
    ("gh pr merge 12 --squash", PIN_REASON),
    ('gh pr merge 12 --squash --match-head-commit "$SHA"', VARIABLE_REASON),
    (f"gh pr merge 12 --squash --admin --match-head-commit {SHA}", ADMIN_REASON),
    (f"gh pr merge 12 --squash --auto --match-head-commit {SHA}", AUTO_REASON),
    ("cd repo && gh pr merge 12", PIN_REASON),
    ("gh -R o/r pr merge 12 --squash", PIN_REASON),
    ("gh --repo o/r pr merge 12 --squash", PIN_REASON),
    ("gh --repo=o/r pr merge 12 --squash", PIN_REASON),
    ("if true; then gh pr merge 12 --squash; fi", PIN_REASON),
    ("if true; then spacectl stack deploy --id x; fi", SPACELIFT_REASON),
    (
        'gh api graphql -f query=\'mutation { mergePullRequest(input: {pullRequestId: "X", expectedHeadOid: null}) '
        "{ clientMutationId } }'",
        GRAPHQL_REASON,
    ),
    ("echo ok\n/usr/local/bin/gh pr merge 12 --squash", PIN_REASON),
    ("gh api -X PUT repos/o/r/pulls/12/merge", REST_REASON),
    ("gh api repos/o/r/pulls/12/merge -f merge_method=squash", REST_REASON),
    ("gh api --method=PUT /repos/o/r/pulls/12/merge --input body.json", REST_INPUT_REASON),
    ("gh api -X PUT repos/o/r/pulls/12/merge-async -f merge_action=merge_queue", REST_REASON),
    ("gh api -X PUT /repos/o/r/pulls/12/merge-async", REST_REASON),
    (f"gh api -X PUT repos/o/r/pulls/12/merge-async -f sha={SHA} -F bypass_rules=true", BYPASS_REASON),
    (f"gh api -X PUT repos/o/r/pulls/12/merge -f sha={SHA} -F bypass_rules=true", BYPASS_REASON),
    (f"gh api -X PUT repos/o/r/pulls/12/merge-async -f sha={SHA} -F bypass_rules=True", BYPASS_REASON),
    (f"gh api -X PUT repos/o/r/pulls/12/merge-async -f sha={SHA} --raw-field bypass_rules=1", BYPASS_REASON),
    (f"gh api -X PUT repos/o/r/pulls/12/merge-async -f sha={SHA} -f 'bypass_rules[]=true'", BYPASS_REASON),
    (f"gh api -X PUT 'repos/o/r/pulls/12/merge-async?bypass_rules=true' -f sha={SHA}", "query string"),
    (f"gh api -X PUT repos/o/r/pulls/12/merge-async -f sha={SHA} --input body.json", REST_INPUT_REASON),
    (f"gh api -X PUT repos/o/r/pulls/12/merge -f sha={SHA} --input body.json", REST_INPUT_REASON),
    ("gh api -X PUT https://api.github.com/repos/o/r/pulls/12/merge-async/ -f sha=0000", REST_REASON),
    (
        "gh api graphql -f query='mutation { mergePullRequest(input: {pullRequestId: \"X\"}) { clientMutationId } }'",
        GRAPHQL_REASON,
    ),
    (
        "gh api graphql -f query='mutation { enqueuePullRequest(input: {pullRequestId: \"X\"}) { clientMutationId } }'",
        GRAPHQL_REASON,
    ),
    (
        "gh api graphql -f query='mutation { enablePullRequestAutoMerge(input: {pullRequestId: \"X\"}) { x } }'",
        AUTO_MERGE_REASON,
    ),
    ("gh pr merge 12 'unbalanced", "could not split"),
    ("spacectl stack deploy --id x", SPACELIFT_REASON),
    ("spacectl stack confirm --id x --run y", SPACELIFT_REASON),
    ("spacectl stack discard --id x --run y", SPACELIFT_REASON),
    ("spacectl stack approve --id x --run y", SPACELIFT_REASON),
    ("spacectl stack environment setvar --id x KEY value", SPACELIFT_REASON),
    ("spacectl stack local-preview --id x", SPACELIFT_REASON),
    ("spacectl module create-version --id m", SPACELIFT_REASON),
]


# Protects: each irreversible action is refused with a reason that names the safe form.
# Bug caught: a missed flag, endpoint, or mutation lets an unpinned merge or a Spacelift write through.
@pytest.mark.parametrize(("command", "reason"), BLOCKED)
def test_blocks_irreversible_actions(command: str, reason: str, tmp_path: Path):
    result = run_guard(bash(command, tmp_path), tmp_path)
    assert result.returncode == 2, f"should block: {command}\n{result.stderr}"
    assert reason in result.stderr
    assert result.stdout == ""


def test_blocks_a_graphql_merge_in_an_input_file(tmp_path: Path):
    (tmp_path / "mutation.json").write_text(
        json.dumps({"query": 'mutation { mergePullRequest(input: {pullRequestId: "X"}) { clientMutationId } }'})
    )
    result = run_guard(bash("gh api graphql --input mutation.json", tmp_path), tmp_path)
    assert result.returncode == 2, result.stderr
    assert GRAPHQL_REASON in result.stderr


def test_blocks_a_list_command_from_codex(tmp_path: Path):
    result = run_guard(bash(["gh", "pr", "merge", "12", "--squash"], tmp_path, tool="exec_command"), tmp_path)
    assert result.returncode == 2, result.stderr
    assert PIN_REASON in result.stderr


ALLOWED = [
    f"gh pr merge 12 --squash --match-head-commit {SHA}",
    f"gh pr merge 12 --squash --match-head-commit={SHA}",
    "gh pr merge 12 --disable-auto",
    "gh pr merge --help",
    f"gh api -X PUT repos/o/r/pulls/12/merge -f sha={SHA}",
    "gh api repos/o/r/pulls/12/merge",
    f"gh api -X PUT repos/o/r/pulls/12/merge-async -f sha={SHA} -f merge_action=merge_queue",
    "gh api repos/o/r/pulls/12/merge-async/0f3a9c4e-7b1d-4e2a-9c55-1a2b3c4d5e6f",
    "gh api -X GET repos/o/r/pulls/12/merge-async/0f3a9c4e-7b1d-4e2a-9c55-1a2b3c4d5e6f",
    f"gh api -X PUT https://api.github.com/repos/o/r/pulls/12/merge-async/ -f sha={SHA}",
    f"gh api -X PUT repos/o/r/pulls/12/merge-async -f sha={SHA} -F bypass_rules=false",
    'gh api graphql -f query=\'mutation { mergePullRequest(input: {pullRequestId: "X", '
    f'expectedHeadOid: "{SHA}"}}) {{ clientMutationId }} }}\'',
    'gh api graphql -f query=\'mutation { enqueuePullRequest(input: {pullRequestId: "X", '
    f'expectedHeadOid: "{SHA}"}}) {{ clientMutationId }} }}\'',
    "gh pr view 12",
    "gh pr checks 12",
    "spacectl stack list",
    "spacectl stack show --id x",
    "spacectl stack logs --id x --run y",
    "spacectl stack deploy --help",
    "spacectl whoami",
    "ls -la",
    "grep -rn mergePullRequest src/",
]


# Protects: everyday read commands and pinned merges run without a prompt.
# Bug caught: an over-broad match that blocks reads, so agents learn to work around the hook.
@pytest.mark.parametrize("command", ALLOWED)
def test_allows_reads_and_pinned_merges(command: str, tmp_path: Path):
    result = run_guard(bash(command, tmp_path), tmp_path)
    assert result.returncode == 0, f"should allow: {command}\n{result.stderr}"
    assert result.stderr == ""
    assert result.stdout == ""


GRAPHQL_MERGE = (
    "gh api graphql --input - <<'EOF'\n"
    '{"query":"mutation { mergePullRequest(input: {pullRequestId: \\"X\\"%s}) { clientMutationId } }"}\nEOF'
)
HEREDOC_ALLOWED = [
    "gh pr comment 12 --body-file - <<'EOF'\nIt's fine.\nEOF",
    "cat >> plan.md <<'EOF'\nThe router's note\nEOF\ngh pr view 12",
    "gh pr create --title t --body \"$(cat <<'EOF'\nWe don't merge here.\nEOF\n)\"",
    "cat <<-EOF > notes.md\n\tIt's indented.\n\tEOF",
    "cat <<EOF\n$(date) it's fine\nEOF",
    GRAPHQL_MERGE % ', expectedHeadOid: \\"' + "a" * 40 + '\\"',
    "B=body.md\ncat > $B <<'EOF'\nIt adds the overlay's rules for `gh pr create --draft`.\nEOF\n"
    "gh pr create --body-file $B",
    "cat > notes.md <<'EOF'\nDon't run `gh pr merge` by hand.\nEOF",
]


# Protects: a heredoc body is input to its command, so its quoting does not block the call.
# Bug caught: shlex read an apostrophe in a PR comment body as an open quote and blocked with "could not split"
# (3 failures in 3 /matrix sessions, 2026-11-02). A body that only feeds a file is data, not a command.
# Bug caught again (2026-11-20, and in 4 retros): a PR body written with `cat > file` named `gh pr create` in prose
# and held an apostrophe, so the whole call was split and blocked. Only a body line that may be a command is checked.
@pytest.mark.parametrize("command", HEREDOC_ALLOWED)
def test_allows_heredoc_bodies_with_any_quoting(command: str, tmp_path: Path):
    result = run_guard(bash(command, tmp_path), tmp_path)
    assert result.returncode == 0, f"should allow: {command}\n{result.stderr}"
    assert result.stderr == ""


HEREDOC_BLOCKED = [
    ("cat >> plan.md <<'EOF'\nIt's data.\nEOF\ngh pr merge 12 --squash", PIN_REASON),
    ("bash <<'EOF'\necho it's\ngh pr merge 12 --squash\nEOF", "could not split"),
    ("bash -s <<'EOF'\ngh pr merge 12 --squash\nEOF", PIN_REASON),
    ("cat <<'EOF' | sh\nspacectl stack deploy --id x\nEOF", SPACELIFT_REASON),
    ("bash \\\n  <<'EOF'\ngh pr merge 12 --squash\nEOF", PIN_REASON),
    ("cat > example.md <<'EOF'\ngh pr merge 12 --squash\nEOF", PIN_REASON),
    ("bash <<'EOF'\ng\\h pr merge 12 --squash\nEOF", PIN_REASON),
    ("bash <<'EOF'\ng''h pr merge 12 --squash\nEOF", PIN_REASON),
    ("bash <<'EOF'\n\"g\"h pr merge 12 --squash\nEOF", PIN_REASON),
    ("printf '%s\\n' '<<true'\ngh pr merge 12 --squash\ntrue", PIN_REASON),
    ("cat <<EOF\n$(gh pr merge 12 --squash)\nEOF", PIN_REASON),
    ("cat <<EOF\n`gh pr merge 12 --squash`\nEOF", PIN_REASON),
    ("cat <<EOF\n$(echo $(gh pr merge 12 --squash))\nEOF", PIN_REASON),
    (GRAPHQL_MERGE % "", "must pin the head"),
    ("cat > run.sh <<'EOF'\ngh pr comment 1 --body 'it's'\nEOF", "could not split"),
    ("cat > run.sh <<'EOF'\nThe router's script:\ngh pr merge 12 --squash\nEOF", PIN_REASON),
    ("gh pr comment 1 --body-file - <<'EOF'\nDon't gh pr merge it.\nEOF", "could not split"),
    ("cat > run.sh <<'EOF'\necho 'It\nworks'; gh pr merge 12 --squash --admin\nEOF\nbash run.sh", PIN_REASON),
    ("cat > notes.md <<EOF\nIt's $(gh pr merge 12 --squash)\nEOF", "could not split"),
    ("cat > notes.md <<EOF\nIt's `gh pr merge 12 --squash`\nEOF", "could not split"),
]


# Protects: removing heredoc bodies hides no command. Commands after the body are still checked, and a body
# that names gh, spacectl, or graphql keeps the whole call, so a shell that reads it is checked and bad quoting
# fails closed.
# Bug caught: a strip that also drops the rest of the call, or skips a body that a shell runs (found in review
# as quoted, unquoted, continued-line, and GraphQL stdin forms).
@pytest.mark.parametrize(("command", "reason"), HEREDOC_BLOCKED)
def test_checks_commands_around_and_inside_shell_heredocs(command: str, reason: str, tmp_path: Path):
    result = run_guard(bash(command, tmp_path), tmp_path)
    assert result.returncode == 2, f"should block: {command}\n{result.stderr}"
    assert reason in result.stderr


SPACECTL_READS_ALLOWED = [
    "spacectl stack run list --id x",
    "spacectl stack run show --id x --run y",
    "spacectl stack run changes --id x --run y",
    "spacectl stack run logs --id x --run y",
    "spacectl whoami",
    "command -v spacectl >/dev/null && spacectl whoami",
    "command -V spacectl",
    "grep -rn 'spacectl stack deploy' docs/",
    "cat runbook.md | grep spacectl",
    'echo "next: spacectl stack confirm --id x"',
    "git commit -m \"$(cat <<'EOF'\nfix: don't run spacectl stack preview from an agent\nEOF\n)\"",
]


# Protects: an agent can read Spacelift runs and write text that names spacectl without a block.
# Bug caught (/matrix run retro, 2026-11-05, finding 11): the guard blocked `spacectl stack run changes` and
# `command -v spacectl` as writes ("spacectl /dev/null can change infrastructure").
@pytest.mark.parametrize("command", SPACECTL_READS_ALLOWED)
def test_allows_spacectl_reads_and_text_that_names_spacectl(command: str, tmp_path: Path):
    result = run_guard(bash(command, tmp_path), tmp_path)
    assert result.returncode == 0, f"should allow: {command}\n{result.stderr}"
    assert result.stderr == ""
    assert result.stdout == ""


SPACECTL_WRITES_BLOCKED = [
    ("spacectl stack preview --id x", SPACELIFT_REASON),
    ("spacectl stack confirm --id x --run y", SPACELIFT_REASON),
    ("spacectl stack deploy --id x", SPACELIFT_REASON),
    ("command spacectl stack confirm --id x --run y", SPACELIFT_REASON),
    ("spacectl stack run trigger --id x", SPACELIFT_REASON),
    ("bash <<'EOF'\nspacectl stack confirm --id x --run y\nEOF", SPACELIFT_REASON),
    ("cat <<'EOF' | bash\nspacectl stack deploy --id x\nEOF", SPACELIFT_REASON),
    ("cat > notes.md <<EOF\n$(spacectl stack deploy --id x)\nEOF", SPACELIFT_REASON),
    ("ssh devbox <<'EOF'\nspacectl stack preview --id x\nEOF", SPACELIFT_REASON),
    ("cat <<'EOF' | \\\nbash\nspacectl stack deploy --id x\nEOF", SPACELIFT_REASON),
    ("\"/bin/bash\" <<'EOF'\nspacectl stack confirm --id prod --run r1\nEOF", SPACELIFT_REASON),
    ("'bash' <<'EOF'\nspacectl stack confirm --id prod --run r1\nEOF", SPACELIFT_REASON),
    ("bash <<'EOF'\necho it's\nspacectl stack preview --id x\nEOF", "could not split"),
    ("bash<<'EOF'\nspacectl stack preview --id x\nEOF", SPACELIFT_REASON),
    ("cat > run.sh <<'EOF'\nspacectl stack deploy --id x\nEOF\nbash run.sh", SPACELIFT_REASON),
]


# Protects: the read allowances open no write path to Spacelift, and a heredoc body that names spacectl
# is still checked, because a shell may run it now or later (a script written with cat, then run).
# Bug caught: a fix that allows `stack run *`, skips `command` without -v, or strips such a body.
@pytest.mark.parametrize(("command", "reason"), SPACECTL_WRITES_BLOCKED)
def test_still_blocks_spacectl_writes(command: str, reason: str, tmp_path: Path):
    result = run_guard(bash(command, tmp_path), tmp_path)
    assert result.returncode == 2, f"should block: {command}\n{result.stderr}"
    assert reason in result.stderr
    assert result.stdout == ""


PERL_ALARM = "perl -e 'alarm 86400; exec @ARGV'"

WRAPPED_BLOCKED = [
    (f"timeout 1200 spacectl stack preview --id prod-x --sha {SHA} --tail", SPACELIFT_REASON),
    ("timeout -s KILL -k 5 60 spacectl stack deploy --id x", SPACELIFT_REASON),
    ("timeout --signal=TERM 60 spacectl stack confirm --id x --run y", SPACELIFT_REASON),
    ("env SPACELIFT_API_KEY_ENDPOINT=x spacectl stack deploy --id x", SPACELIFT_REASON),
    ("env -u HOME -i A=1 spacectl stack preview --id x", SPACELIFT_REASON),
    ("env -C /tmp spacectl stack preview --id x", SPACELIFT_REASON),
    ("env -S 'spacectl stack deploy --id x'", SPACELIFT_REASON),
    ("env -S'spacectl stack deploy --id x'", SPACELIFT_REASON),
    (f"{PERL_ALARM} spacectl stack preview --id x", SPACELIFT_REASON),
    ("nice -n 10 spacectl stack deploy --id x", SPACELIFT_REASON),
    ("nohup spacectl stack deploy --id x", SPACELIFT_REASON),
    ("exec -a name spacectl stack deploy --id x", SPACELIFT_REASON),
    ("timeout 60 env A=1 nice -n 5 spacectl stack deploy --id x", SPACELIFT_REASON),
    ("timeout 60 bash -c 'spacectl stack deploy --id x'", SPACELIFT_REASON),
    ("timeout 600 gh pr merge 12 --squash", PIN_REASON),
    (f"{PERL_ALARM} gh api -X PUT repos/o/r/pulls/12/merge", REST_REASON),
    (
        'timeout 60 gh api graphql -f query=\'mutation { mergePullRequest(input: {pullRequestId: "X"}) '
        "{ clientMutationId } }'",
        GRAPHQL_REASON,
    ),
]


# Protects: a wrapper that runs the next command, such as timeout, env, or perl -e 'exec @ARGV', does not hide
# a guarded command. The guard checks the command behind it, for gh, spacectl, and GraphQL alike.
# Bug caught (a /neo run, 2026-11-30): `timeout 1200 spacectl stack preview ...` passed the guard and started a
# real Spacelift proposed run, because the guard read the duration `1200` as the program.
@pytest.mark.parametrize(("command", "reason"), WRAPPED_BLOCKED)
def test_blocks_guarded_commands_behind_exec_wrappers(command: str, reason: str, tmp_path: Path):
    result = run_guard(bash(command, tmp_path), tmp_path)
    assert result.returncode == 2, f"should block: {command}\n{result.stderr}"
    assert reason in result.stderr
    assert result.stdout == ""


WRAPPED_ALLOWED = [
    "timeout 60 spacectl stack run list --id x",
    "env A=1 spacectl stack show --id x",
    "nice -n 10 spacectl whoami",
    f"{PERL_ALARM} gh pr view 12",
    f"{PERL_ALARM} sh -c 'until gh api repos/o/r/pulls/12/reviews --jq length | grep -q 1; do sleep 300; done'",
    f"timeout 600 gh pr merge 12 --squash --match-head-commit {SHA}",
    "timeout 5 sleep 1",
    "perl -e 'print 1' file.txt",
]


# Protects: read commands behind a wrapper still run, such as open-pr's perl alarm wrapper around gh reads.
# Bug caught: an unwrap that reads a wrapper option, such as the perl code or the timeout duration, as the
# command, or that blocks every wrapped call.
@pytest.mark.parametrize("command", WRAPPED_ALLOWED)
def test_allows_reads_behind_exec_wrappers(command: str, tmp_path: Path):
    result = run_guard(bash(command, tmp_path), tmp_path)
    assert result.returncode == 0, f"should allow: {command}\n{result.stderr}"
    assert result.stderr == ""
    assert result.stdout == ""


# --- zsh `$NAME:` modifiers --------------------------------------------------------------------------------------

ZSH_BLOCKED = [
    ("git show $R:libs/shared/x.ts", "${R}:libs"),
    ('git show "$R:AGENTS.md"', "${R}:AGENTS.md"),
    ("cd repo && git show $BASE_REF:src/a.py | head -5", "${BASE_REF}:src"),
    ("git diff ${A}:tools/x $B:tools/x", "${B}:tools"),
    ('echo "it\'s here" && git show $R:libs/x', "${R}:libs"),
    ("echo 'one' && git show $R:libs/x # 'two'", "${R}:libs"),
    ("R=origin/main\ngit show $R:tests/conftest.py", "${R}:tests"),
    ("chown $USER:staff file", "${USER}:staff"),
    ("cat <<'EOF'\nnote\nEOF\ngit show $R:libs/x", "${R}:libs"),
]


# Protects: in zsh, a command with `$NAME:` and a modifier letter is refused before it runs, with the safe form.
# Bug caught (3 agent runs to 2026-12-07): zsh read `git show $R:libs/x` as `$R` with the modifier `:l`, so git
# got "origin/mainibs/x" and failed with "unknown revision". A guide line had the rule, and agents skipped it.
@pytest.mark.parametrize(("command", "safe_form"), ZSH_BLOCKED)
def test_blocks_a_zsh_variable_modifier(command: str, safe_form: str, tmp_path: Path):
    result = run_guard(bash(command, tmp_path), tmp_path)
    assert result.returncode == 2, f"should block: {command}\n{result.stderr}"
    assert "zsh" in result.stderr
    assert safe_form in result.stderr
    assert result.stdout == ""


ZSH_ALLOWED = [
    "git show ${R}:libs/x",
    'git show "${R}:libs/x"',
    "echo '$R:libs/x'",
    "perl -ne 'print \"$h:line\\n\"' file",
    "bash -c 'git show $R:libs/x'",
    "cat > notes.md <<'EOF'\nRun git show $R:libs/x\nEOF",
    "cat > notes.md <<EOF\nRun git show $R:libs/x\nEOF",
    "cat <<-EOF | tee out\n\tgit show $R:libs/x\n\tEOF",
    "echo \\$R:libs",
    "git log -1 # then compare $R:libs",
    "scp $HOST:file .",  # zsh has no :f modifier that changes the value, so the text is unchanged.
    "export PATH=$HOME/bin:$PATH:/usr/local/bin",
    'curl "http://$HOST:$PORT/x" "http://$HOST:8080/y"',
    'echo "$name: done" "$a:-" $b:',
    "git show origin/main:libs/x",
]


# Protects: the check blocks only a clear match. Bug caught: a check that blocks `$NAME:` in single quotes, in a
# heredoc body, in a comment, in the `${NAME}:` form, or before a character that is no modifier stops valid work.
@pytest.mark.parametrize("command", ZSH_ALLOWED)
def test_allows_text_that_zsh_does_not_read_as_a_modifier(command: str, tmp_path: Path):
    result = run_guard(bash(command, tmp_path), tmp_path)
    assert result.returncode == 0, f"should allow: {command}\n{result.stderr}"
    assert result.stderr == ""
    assert result.stdout == ""


# Protects: the check runs only where zsh runs the command. Bug caught: a block in bash, where `$R:libs` is valid.
@pytest.mark.parametrize("shell", ["/bin/bash", "/usr/bin/sh", ""])
def test_allows_a_variable_before_a_colon_in_other_shells(shell: str, tmp_path: Path):
    result = run_guard(bash("git show $R:libs/x", tmp_path), tmp_path, shell=shell)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""


def test_allows_a_codex_list_command_with_a_variable_before_a_colon(tmp_path: Path):
    # Codex sends a list of words that no shell expands, so `$R:libs` is plain text there.
    result = run_guard(bash(["git", "show", "$R:libs/x"], tmp_path, tool="exec_command"), tmp_path)
    assert result.returncode == 0, result.stderr


def test_allows_other_tools(tmp_path: Path):
    stdin = json.dumps({"tool_name": "Edit", "tool_input": {"file_path": "x", "new_string": "gh pr merge 1"}})
    result = run_guard(stdin, tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""


# Protects: the hook fails closed. Bug caught: a crash on bad input exits 1, which both agents treat as "allow".
@pytest.mark.parametrize(
    "stdin",
    [
        "not json",
        "",
        "[]",
        json.dumps({"tool_name": "Bash", "tool_input": {"command": 12}}),
        json.dumps({"tool_name": "Bash", "tool_input": {"command": ["gh", 1]}}),
    ],
)
def test_fails_closed_on_bad_input(stdin: str, tmp_path: Path):
    result = run_guard(stdin, tmp_path)
    assert result.returncode == 2, result.stderr
    assert PARSE_REASON in result.stderr


# --- installer ---------------------------------------------------------------------------------------------------


def install(*targets: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(INSTALLER), *map(str, targets)], text=True, capture_output=True, timeout=30
    )


def guard_hooks(settings: dict) -> list[dict]:
    """Every hook entry in PreToolUse whose command runs guard_irreversible.py."""
    return [
        hook
        for group in settings["hooks"]["PreToolUse"]
        for hook in group["hooks"]
        if hook.get("command", "").endswith("guard_irreversible.py")
    ]


def guard_groups(settings: dict) -> list[dict]:
    guards = guard_hooks(settings)
    return [group for group in settings["hooks"]["PreToolUse"] if any(hook in guards for hook in group["hooks"])]


def test_installer_creates_a_missing_file(tmp_path: Path):
    target = tmp_path / "new" / "hooks.json"
    result = install(target)
    assert result.returncode == 0, result.stderr
    settings = json.loads(target.read_text())
    groups = guard_groups(settings)
    assert len(groups) == 1
    assert groups[0]["matcher"] == "Bash"
    assert groups[0]["hooks"] == [{"type": "command", "command": f"python3 {GUARD}", "timeout": 10}]


def test_installer_keeps_other_keys_and_hooks_and_is_idempotent(tmp_path: Path):
    target = tmp_path / "settings.json"
    other_pre = {"matcher": "Bash", "hooks": [{"type": "command", "command": "/opt/other-guard.sh"}]}
    stop = {"hooks": [{"type": "command", "command": "echo stop"}]}
    target.write_text(json.dumps({"model": "opus", "hooks": {"PreToolUse": [other_pre], "Stop": [stop]}}))

    first = install(target)
    after_first = target.read_bytes()
    second = install(target)

    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    settings = json.loads(after_first)
    assert settings["model"] == "opus"
    assert settings["hooks"]["Stop"] == [stop]
    assert settings["hooks"]["PreToolUse"][0] == other_pre
    assert len(guard_hooks(settings)) == 1
    assert target.read_bytes() == after_first, "a second run should leave the file byte-identical"


def test_installer_updates_an_old_entry_in_place(tmp_path: Path):
    target = tmp_path / "settings.json"
    old = {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 /old/path/guard_irreversible.py"}]}
    target.write_text(json.dumps({"hooks": {"PreToolUse": [old]}}))

    result = install(target)

    assert result.returncode == 0, result.stderr
    settings = json.loads(target.read_text())
    guard_groups = [
        g for g in settings["hooks"]["PreToolUse"] if any("guard_irreversible" in h["command"] for h in g["hooks"])
    ]
    assert len(guard_groups) == 1, "the old guard entry is updated, not copied"
    assert guard_hooks(settings) == [{"type": "command", "command": f"python3 {GUARD}", "timeout": 10}]


def test_installer_refuses_a_file_that_is_not_an_object(tmp_path: Path):
    target = tmp_path / "settings.json"
    target.write_text("[1, 2]\n")
    before = target.read_bytes()

    result = install(target)

    assert result.returncode == 1
    assert "not a JSON object" in result.stderr
    assert target.read_bytes() == before


# Protects: the command the installer registers really runs the hook.
# Bug caught: a quoting or path error in the registered command, which both agents report as a hook error.
def test_the_registered_command_blocks_an_unpinned_merge(tmp_path: Path):
    target = tmp_path / "settings.json"
    assert install(target).returncode == 0
    command = guard_hooks(json.loads(target.read_text()))[0]["command"]

    result = subprocess.run(
        ["bash", "-c", command], input=bash("gh pr merge 12", tmp_path), text=True, capture_output=True, timeout=30
    )

    assert result.returncode == 2, result.stderr
    assert PIN_REASON in result.stderr
