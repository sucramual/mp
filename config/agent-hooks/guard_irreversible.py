#!/usr/bin/env python3
"""guard_irreversible: a Claude Code and Codex PreToolUse hook that blocks irreversible agent mistakes.

It reads the hook JSON on stdin and checks each simple command in a Bash tool call:

  - `gh pr merge` must pin the reviewed head with a literal `--match-head-commit <40-hex SHA>`.
    `--admin` and `--auto` are always blocked.
  - `gh api` to `repos/<owner>/<repo>/pulls/<n>/merge` or `.../merge-async` with a method other than GET
    needs `-f sha=<40-hex SHA>`. `bypass_rules` is always blocked.
  - `gh api graphql` with `mergePullRequest` or `enqueuePullRequest` needs `expectedHeadOid`.
    `enablePullRequestAutoMerge` is always blocked.
  - `spacectl` may run only read commands (READ_ONLY_SPACECTL).

It also blocks one mistake that is not irreversible but that agents repeat: when the agent's shell is zsh
(SHELL ends in `zsh`), a `$NAME:` before a zsh modifier letter, as in `git show $R:libs/x`. zsh reads `:l` as a
modifier of `$R`, so the command gets a wrong value. Single quotes, heredoc bodies, comments, and `${NAME}:` pass.

Allow: exit 0 with no output. Block: exit 2 with the reason on stderr; both agents read this as a block.
A heredoc body is input, so its quoting is not checked, unless a body names gh, spacectl, graphql, or a merge mutation.
Then, when a shell or a guarded command reads the body, the whole call is checked as written, and bad quoting fails
closed. When another command reads it, such as `cat > file`, only the body lines that may hold a guarded command
are checked, so a prose line such as "Don't run `gh pr merge`" does not block the call.
A wrapper that runs the next command, such as timeout, env, nice, or perl -e 'exec @ARGV', is skipped,
so the guard checks the command behind it.
`command -v` and `command -V` only look a name up, so the guard does not check the name as a command.
It fails closed: bad input or any error blocks the call.
It is a guardrail against mistakes, not a security boundary: shell tricks such as eval or variables get past it.
Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from pathlib import Path

PREFIX = "Blocked by the guard_irreversible hook: "
SHELL_TOOLS = frozenset({"Bash", "exec_command", "shell"})
SHA = re.compile(r"[0-9a-fA-F]{40}")
PUNCTUATION = "();<>|&`\n"
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
# Commands that run the command after their own words. Each maps to (flags that take a separate value,
# operands before the command): `timeout 60 cmd` has one operand, the duration. perl counts as a wrapper
# because `perl -e 'alarm N; exec @ARGV' cmd` runs cmd. env -S splits its value into words.
WRAPPERS: dict[str, tuple[frozenset[str], int]] = {
    "command": (frozenset(), 0),
    "env": (frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}), 0),
    "exec": (frozenset({"-a"}), 0),
    "nice": (frozenset({"-n", "--adjustment"}), 0),
    "nohup": (frozenset(), 0),
    "perl": (frozenset({"-e", "-E"}), 0),
    "sudo": (frozenset({"-u", "--user", "-g", "--group", "-h", "--host", "-p", "--prompt", "-C", "-D"}), 0),
    "time": (frozenset({"-f", "--format", "-o", "--output"}), 0),
    "timeout": (frozenset({"-s", "--signal", "-k", "--kill-after"}), 1),
}  # fmt: skip
RESERVED_WORDS = frozenset({"if", "then", "else", "elif", "do", "while", "until", "!", "{", "time"})
SHELLS = frozenset({"bash", "sh", "zsh"})
# A heredoc operator: << or <<-, then the delimiter, bare or quoted. <<< is a here-string, not a heredoc.
HEREDOC = re.compile(r"(?<!<)<<(-?)(?!<)[ \t]*\\?(['\"]?)([A-Za-z0-9_.-]+)\2")
# Shell quoting that joins a word, as in g\h or g''h, so the match runs on the body without it.
UNQUOTE = re.compile(r"[\\'\"]")
# A heredoc body with one of these words may hold a command, so the guard keeps the whole call.
GUARDED_WORD = re.compile(r"\b(gh|spacectl|graphql|mergePullRequest|enqueuePullRequest|enablePullRequestAutoMerge)\b")
# A command that may run a heredoc body as shell code. With one of these, the guard keeps the whole call.
# A dot or a dash before or after the name means a file name, such as run.sh, not the command.
SHELL_READER = re.compile(r"(?<![\w.-])(bash|sh|zsh|ssh|eval|source|xargs)(?![\w.-])")
# `$NAME:` before a letter that zsh 5.9 reads as a modifier of an unbraced variable, such as :l, :h, :t, :s, or :A.
# zsh leaves every other letter alone: `$HOST:file` stays `host:file`.
ZSH_MODIFIER = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*):([acehlqrstuAPQ][A-Za-z0-9_.-]*)")
MERGE_ENDPOINT = re.compile(r"(?:https://api\.github\.com)?/?repos/[^/]+/[^/]+/pulls/[^/]+/merge(?:-async)?/?")
# gh api flags that take a value. Every other flag is a switch.
GH_API_VALUE_FLAGS = {
    "-X": "method", "--method": "method",
    "-f": "field", "-F": "field", "--field": "field", "--raw-field": "field",
    "--input": "input",
    "-H": None, "--header": None, "-q": None, "--jq": None, "-t": None, "--template": None,
    "--hostname": None, "--cache": None, "-p": None, "--preview": None,
}  # fmt: skip
# spacectl subcommand paths that only read. A command is allowed when one of these is a prefix of its path.
READ_ONLY_SPACECTL = (
    ("version",), ("whoami",), ("profile",), ("completion",),
    ("stack", "list"), ("stack", "show"), ("stack", "logs"), ("stack", "outputs"), ("stack", "changes"),
    ("stack", "open"), ("stack", "run", "list"), ("stack", "run", "show"), ("stack", "run", "changes"),
    ("stack", "run", "logs"), ("stack", "environment", "list"), ("stack", "task", "list"),
    ("stack", "resources", "list"), ("stack", "state", "pull"),
)  # fmt: skip

PIN_HINT = (
    "pin the head you reviewed: gh pr merge <number> --squash --match-head-commit "
    "<full 40-character head SHA you reviewed>. A shell variable is not accepted, so the reviewed SHA stays visible."
)


class Blocked(Exception):
    """The reason a command is blocked."""


class BadInput(Exception):
    """The hook input is not what Claude Code or Codex sends."""


def heredoc_reader(kept: list[str], lines: list[str], index: int) -> str:
    """Return the command line that holds a heredoc operator, with the lines before and after that it continues.

    kept ends with the operator line, and lines[index] is the line after it.
    """
    reader = [kept[-1]]
    for line in reversed(kept[:-1]):
        if not line.endswith("\\"):
            break
        reader.insert(0, line)
    while reader[-1].endswith("\\") and index < len(lines):
        reader.append(lines[index])
        index += 1
    return "\n".join(reader)


def guarded_body_lines(body: list[str], expands: bool) -> list[str]:
    """Return the body lines that may hold a guarded command, for a body that only a non-shell command reads.

    A line that names no guarded word is data. A line that names one is kept, so a script written now and run
    later is still checked. A kept line that shlex cannot split is prose, such as "Don't run `gh pr merge`",
    unless it starts with a guarded word: then it stays, and bad quoting fails closed.
    In an unquoted heredoc (expands is true) the shell runs `$(...)` and backticks in the body,
    so a line with either one stays too, and bad quoting fails closed.
    A body that shlex splits as one unit is a script, since its quotes balance across lines. The whole body stays,
    so a quote that spans lines cannot hide a command on its last line.
    """
    try:
        split_segments("\n".join(body))
    except ValueError:
        pass
    else:
        return list(body)
    lines: list[str] = []
    for line in body:
        if not GUARDED_WORD.search(UNQUOTE.sub("", line)):
            continue
        try:
            split_segments(line)
        except ValueError:
            runs_code = expands and ("$(" in line or "`" in line)
            if not runs_code and not GUARDED_WORD.match(UNQUOTE.sub("", line.lstrip())):
                continue
        lines.append(line)
    return lines


def strip_heredocs(command: str) -> str:
    """Remove each heredoc body and its end line, except the body lines that may hold a guarded command.

    A body is input, not shell syntax, so an apostrophe in a PR comment must not break the split.
    When a shell, or a command that names gh, spacectl, or graphql, reads a body with a guarded word,
    the command is returned unchanged, so the whole call is checked and bad quoting fails closed.
    So is a command with a delimiter that has no end line.
    Another reader, such as `cat > file`, keeps only the body lines that guarded_body_lines returns.
    """
    lines = command.split("\n")
    kept: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        kept.append(line)
        index += 1
        for match in HEREDOC.finditer(line):
            strip_tabs, delimiter = match.group(1) == "-", match.group(3)
            start = index
            while index < len(lines) and (lines[index].lstrip("\t") if strip_tabs else lines[index]) != delimiter:
                index += 1
            if index == len(lines):
                return command
            body = lines[start:index]
            if GUARDED_WORD.search(UNQUOTE.sub("", "\n".join(body))):
                reader = UNQUOTE.sub("", heredoc_reader(kept, lines, start))
                if SHELL_READER.search(reader) or GUARDED_WORD.search(reader):
                    return command
                kept.extend(guarded_body_lines(body, expands=not match.group(2)))
            index += 1
    return "\n".join(kept)


def split_segments(command: str) -> list[list[str]]:
    """Split a shell command into simple commands at ;, &&, ||, |, &, backticks, parentheses, and newlines."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=PUNCTUATION)
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""  # A comment would swallow the newline that ends the command before it.
    segments: list[list[str]] = [[]]
    for token in lexer:
        if not token.strip(PUNCTUATION):  # An operator: a redirect such as > or 2>&1 is dropped, the rest split.
            if "<" not in token and ">" not in token:
                segments.append([])
        else:
            segments[-1].append(token)
    return [segment for segment in segments if segment]


def strip_wrappers(words: list[str]) -> list[str]:
    """Drop leading VAR=value assignments and wrappers such as timeout or env, with their flags and operands."""
    while words:
        name = os.path.basename(words[0])
        if ASSIGNMENT.match(words[0]) or words[0] in RESERVED_WORDS:
            words = words[1:]
        elif name == "command" and any(word.startswith("-") and ("v" in word or "V" in word) for word in words[1:2]):
            return []  # command -v NAME looks NAME up and runs nothing.
        elif name in WRAPPERS:
            value_flags, operands = WRAPPERS[name]
            words = words[1:]
            while words and words[0].startswith("-"):
                flag, words = words[0], words[1:]
                if flag == "--":
                    break
                if flag in value_flags and words:
                    value, words = words[0], words[1:]
                    if flag in ("-S", "--split-string"):
                        words = shlex.split(value) + words
                elif flag.startswith(("-S", "--split-string=")) and name == "env":
                    words = shlex.split(flag.split("=", 1)[1] if "=" in flag else flag[2:]) + words
            words = words[operands:]
        else:
            break
    return words


def strip_gh_repo_flag(args: list[str]) -> list[str]:
    """Drop leading `-R <repo>`, `--repo <repo>`, and `--repo=<repo>` so the subcommand comes first."""
    while args and (args[0] in ("-R", "--repo") or args[0].startswith("--repo=")):
        args = args[1:] if "=" in args[0] else args[2:]
    return args


def option_value(args: list[str], name: str) -> str | None:
    """The value of `--name value` or `--name=value`, or None."""
    for index, arg in enumerate(args):
        if arg == name:
            return args[index + 1] if index + 1 < len(args) else ""
        if arg.startswith(name + "="):
            return arg[len(name) + 1 :]
    return None


def check_pr_merge(args: list[str]) -> None:
    for flag, why in (
        ("--admin", "--admin bypasses branch protection. Ask Marcus to merge it, or"),
        ("--auto", "--auto merges later, at a head nobody reviewed. Wait for the checks, then"),
    ):
        if any(arg == flag or arg.startswith(flag + "=") for arg in args):
            raise Blocked(f"gh pr merge {why} {PIN_HINT}")
    if "--disable-auto" in args or "--help" in args or "-h" in args:
        return
    pin = option_value(args, "--match-head-commit")
    if pin is None or not SHA.fullmatch(pin):
        raise Blocked(f"gh pr merge without a literal --match-head-commit SHA. {PIN_HINT}")


def parse_gh_api(args: list[str]) -> tuple[str, str | None, list[tuple[str, str]], list[str]]:
    """Return (endpoint, explicit method, fields as (key, value), --input files) for `gh api` args."""
    positionals: list[str] = []
    method: str | None = None
    fields: list[tuple[str, str]] = []
    inputs: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if not arg.startswith("-") or arg == "-":
            positionals.append(arg)
            continue
        if arg == "--":
            positionals += args[index:]
            break
        name, value = arg, None
        if arg.startswith("--") and "=" in arg:
            name, value = arg.split("=", 1)
        elif not arg.startswith("--") and len(arg) > 2:
            name, value = arg[:2], arg[2:]
        if name not in GH_API_VALUE_FLAGS:
            continue
        if value is None:
            value = args[index] if index < len(args) else ""
            index += 1
        kind = GH_API_VALUE_FLAGS[name]
        if kind == "method":
            method = value.upper()
        elif kind == "field":
            key, _, field_value = value.partition("=")
            fields.append((key, field_value))
        elif kind == "input":
            inputs.append(value)
    return (positionals[0] if positionals else ""), method, fields, inputs


def read_text(path: str, cwd: Path) -> str:
    """A file's text, relative to cwd, or "" when it cannot be read."""
    try:
        return (cwd / path).read_text(errors="replace")
    except (OSError, ValueError):
        return ""


def check_gh_api(args: list[str], command: str, cwd: Path) -> None:
    endpoint, method, fields, inputs = parse_gh_api(args)
    if endpoint == "graphql":
        files = [path for path in inputs if path != "-"]
        files += [value[1:] for key, value in fields if key == "query" and value.startswith("@") and value != "@-"]
        text = "\n".join([command, *(read_text(path, cwd) for path in files)])
        if "enablePullRequestAutoMerge" in text:
            raise Blocked(
                "enablePullRequestAutoMerge merges later, at a head nobody reviewed. Wait for the checks, then "
                'run mergePullRequest with expectedHeadOid: "<sha>" set to the head you reviewed.'
            )
        if ("mergePullRequest" in text or "enqueuePullRequest" in text) and (
            "expectedHeadOid" not in text or re.search(r"expectedHeadOid\s*:\s*null", text)
        ):
            raise Blocked(
                'a GraphQL merge must pin the head you reviewed: add expectedHeadOid: "<sha>" with the full '
                "40-character head SHA to the mergePullRequest or enqueuePullRequest input."
            )
        return
    if not MERGE_ENDPOINT.fullmatch(endpoint.split("?", 1)[0]):
        return
    method = method or ("POST" if fields or inputs else "GET")
    if method == "GET":
        return
    if "?" in endpoint:
        raise Blocked(
            f"gh api {method} {endpoint} carries a query string, which can hold merge options the guard cannot "
            "check. Pass each option as an -f field."
        )
    if any(key.startswith("bypass_rules") and value.lower() != "false" for key, value in fields):
        raise Blocked(
            f"gh api {method} {endpoint} with bypass_rules skips the repository rules that review the merge. "
            "Drop bypass_rules, and ask Marcus when a rule blocks the merge."
        )
    # With --input, gh sends the file as the body, so an inline sha does not prove what GitHub reads.
    if inputs:
        raise Blocked(
            "a REST merge from an --input file cannot show the pinned head: pass -f sha=<sha> inline "
            "with the full 40-character head SHA you reviewed."
        )
    if any(key == "sha" and SHA.fullmatch(value) for key, value in fields):
        return
    raise Blocked(
        f"gh api {method} {endpoint} must pin the head you reviewed: "
        "add -f sha=<full 40-character head SHA you reviewed>."
    )


def check_spacectl(args: list[str]) -> None:
    if any(arg in ("--help", "-h", "help") for arg in args):
        return
    while args and args[0].startswith("-"):
        args = args[1:]
    path: list[str] = []
    for arg in args:
        if arg.startswith("-"):
            break
        path.append(arg)
    if not path or any(tuple(path[: len(allowed)]) == allowed for allowed in READ_ONLY_SPACECTL):
        return
    raise Blocked(
        f"spacectl {' '.join(path)} can change infrastructure. Spacelift is read-only for agents: "
        "use a read command such as `spacectl stack show`, and ask Marcus to run this one."
    )


def check_command(command: str, cwd: Path) -> None:
    command = strip_heredocs(command)
    try:
        segments = split_segments(command)
    except ValueError as error:
        if re.search(r"\b(gh|spacectl)\b", command):
            raise Blocked(f"could not split the command ({error}); fix the quoting and try again.") from None
        return
    for words in segments:
        words = strip_wrappers(words)
        if not words:
            continue
        program, args = os.path.basename(words[0]), words[1:]
        if program == "gh":
            args = strip_gh_repo_flag(args)
        if program in SHELLS and "-c" in args and args.index("-c") + 1 < len(args):
            check_command(args[args.index("-c") + 1], cwd)
        elif program == "gh" and args[:2] == ["pr", "merge"]:
            check_pr_merge(args[2:])
        elif program == "gh" and args[:1] == ["api"]:
            check_gh_api(args[1:], command, cwd)
        elif program == "spacectl":
            check_spacectl(args)


def without_heredoc_bodies(command: str) -> str:
    """Remove each heredoc body and its end line. A body with no end line runs to the end of the command."""
    lines = command.split("\n")
    kept: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        kept.append(line)
        index += 1
        for match in HEREDOC.finditer(line):
            strip_tabs, delimiter = match.group(1) == "-", match.group(3)
            while index < len(lines) and (lines[index].lstrip("\t") if strip_tabs else lines[index]) != delimiter:
                index += 1
            index += 1
    return "\n".join(kept)


def check_zsh_modifier(command: str) -> None:
    """Block `$NAME:` before a zsh modifier letter, outside single quotes, heredoc bodies, and comments."""
    text = without_heredoc_bodies(command)
    index, double = 0, False
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
        elif char == "'" and not double:
            end = text.find("'", index + 1)
            index = len(text) if end < 0 else end + 1
        elif char == "#" and not double and (index == 0 or text[index - 1] in " \t\n;"):
            end = text.find("\n", index)
            index = len(text) if end < 0 else end
        else:
            match = ZSH_MODIFIER.match(text, index) if char == "$" else None
            if match:
                name, rest = match.groups()
                raise Blocked(
                    f"zsh reads `${name}:{rest[0]}` as the variable {name} with the modifier `:{rest[0]}`, so "
                    f"`${name}:{rest}` gets a wrong value. Write `${{{name}}}:{rest}`."
                )
            double = double != (char == '"')
            index += 1


def read_input(raw: str) -> tuple[str, str | None, Path]:
    """Return (tool name, command or None, cwd) from the hook JSON."""
    try:
        data = json.loads(raw)
    except ValueError as error:
        raise BadInput(f"stdin is not JSON: {error}") from None
    if not isinstance(data, dict):
        raise BadInput("stdin is not a JSON object")
    tool = data.get("tool_name")
    if not isinstance(tool, str):
        raise BadInput("tool_name is not a string")
    if tool not in SHELL_TOOLS:
        return tool, None, Path.cwd()
    tool_input = data.get("tool_input")
    if not isinstance(tool_input, dict):
        raise BadInput("tool_input is not an object")
    command = tool_input.get("command")
    if isinstance(command, list) and all(isinstance(word, str) for word in command):
        command = shlex.join(command)
    if not isinstance(command, str):
        raise BadInput("tool_input.command is not a string or a list of strings")
    cwd = data.get("cwd", os.getcwd())
    if not isinstance(cwd, str):
        raise BadInput("cwd is not a string")
    return tool, command, Path(cwd)


def main() -> int:
    try:
        _, command, cwd = read_input(sys.stdin.read())
        if command is not None:
            check_command(command, cwd)
            if os.path.basename(os.environ.get("SHELL", "")) == "zsh":
                check_zsh_modifier(command)
    except BadInput as error:
        print(f"{PREFIX}the hook could not parse its input ({error}), so it blocks the call.", file=sys.stderr)
        return 2
    except Blocked as reason:
        print(f"{PREFIX}{reason}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException as error:  # Fail closed: an exit code other than 2 lets the call through.
        print(f"{PREFIX}the hook failed ({type(error).__name__}: {error}), so it blocks the call.", file=sys.stderr)
        sys.exit(2)
