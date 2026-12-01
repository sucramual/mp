#!/usr/bin/env python3
"""Save retro reports to the report store, and find patterns across the newest ones.

Usage:
  python3 reports.py [--dir DIR] check <file>
  python3 reports.py [--dir DIR] save <file>
  python3 reports.py [--dir DIR] patterns [--last N] [--json]
  python3 reports.py [--dir DIR] unreviewed [--since YYYY-MM-DD] [--projects-dir DIR] [--json]

The store is `--dir`, else `$RETRO_DIR`, else `.retro/` in the dotfiles main checkout (gitignored).
`patterns` also reads the other machine's reports that agent-runs-sync copied to $AGENT_RUNS_DIR/remotes/*/retro.
`unreviewed` lists run sessions (they invoke /neo or /matrix) that no saved report names, newest first, with the date
of the newest report ("last retro"). It reads ~/.claude/projects/*/*.jsonl and the copied
$AGENT_RUNS_DIR/remotes/*/claude-projects. `--since` defaults to the newest report's date minus one day.
references/report-format.md gives the format. Exits 1 on a malformed report and names it.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

FRONTMATTER_KEYS = ("created", "topic", "skills", "tickets", "sessions")
LIST_KEYS = {"skills", "tickets", "sessions"}
MAY_BE_EMPTY = {"tickets"}
FINDING_KEYS = ("target", "kind", "cost", "evidence", "fix")
TARGET_TYPES = ("skill", "tool", "guide", "intake", "harness", "brief", "repo")
KINDS = (
    "failure",
    "stall",
    "loop",
    "permission-wait",
    "no-action",
    "unproven-check",
    "rework",
    "unpassable-check",
)
TARGET = re.compile(rf"^({'|'.join(TARGET_TYPES)}):[a-z0-9][a-z0-9._/-]*$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
FINDING_HEADING = re.compile(r"^### (\d+)\. (.+)$")
FIELD = re.compile(r"^- ([a-z]+): (.*)$")
DEFAULT_LAST = 10


def parse_report(text: str) -> dict[str, Any]:
    """Return the frontmatter fields and findings of one report. Raise ValueError when it breaks the format."""
    lines = text.splitlines()
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        raise ValueError("report must start with a --- frontmatter block")
    end = lines.index("---", 1)

    report: dict[str, Any] = {}
    for line in lines[1:end]:
        key, separator, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if not separator or key not in FRONTMATTER_KEYS:
            raise ValueError(f"unknown frontmatter line: {line!r}")
        report[key] = [item.strip() for item in value.split(",") if item.strip()] if key in LIST_KEYS else value
    for key in FRONTMATTER_KEYS:
        if key not in report:
            raise ValueError(f"missing frontmatter key: {key}")
        if not report[key] and key not in MAY_BE_EMPTY:
            raise ValueError(f"empty frontmatter key: {key}")
    if not DATE.match(report["created"]):
        raise ValueError("created must be YYYY-MM-DD")

    sections = _sections(lines[end + 1 :])
    table = [row for row in sections.get("Sessions", []) if row.startswith("|")]
    # The first two table lines are the header and the --- separator.
    if len(table) < 3:
        raise ValueError("Sessions table has no rows")
    report["findings"] = _findings(sections.get("Findings", []))
    if not report["findings"]:
        raise ValueError("report has no findings")
    return report


def _sections(lines: list[str]) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in lines:
        if line.startswith("## "):
            current = sections.setdefault(line[3:].strip(), [])
        elif current is not None:
            current.append(line)
    return sections


def _findings(lines: list[str]) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for line in lines:
        if heading := FINDING_HEADING.match(line):
            findings.append({"number": int(heading.group(1)), "title": heading.group(2).strip()})
        elif findings and (field := FIELD.match(line)) and field.group(1) in FINDING_KEYS:
            findings[-1][field.group(1)] = field.group(2).strip()
    for finding in findings:
        label = f"finding {finding['number']}"
        for key in FINDING_KEYS:
            if not finding.get(key):
                raise ValueError(f"{label}: missing key: {key}")
        if not TARGET.match(finding["target"]):
            raise ValueError(f"{label}: target must be <type>:<name>, type one of {', '.join(TARGET_TYPES)}")
        if finding["kind"] not in KINDS:
            raise ValueError(f"{label}: unknown kind: {finding['kind']}")
    return findings


def store_dir(override: str | None) -> Path:
    """Return the report store: the override, else $RETRO_DIR, else .retro/ in the main checkout."""
    if override:
        return Path(override).expanduser()
    if env := os.environ.get("RETRO_DIR"):
        return Path(env).expanduser()
    here = Path(__file__).resolve().parent
    # The common dir is the main checkout's .git, so a run from a linked worktree still writes to one store.
    common = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=here,
        capture_output=True,
        text=True,
        check=False,
    )
    root = Path(common.stdout.strip()).parent if common.returncode == 0 else here.parents[2]
    return root / ".retro"


def save(source: Path, store: Path) -> Path:
    text = source.read_text(encoding="utf-8")
    report = parse_report(text)
    slug = re.sub(r"[^a-z0-9]+", "-", report["topic"].lower()).strip("-")
    store.mkdir(parents=True, exist_ok=True)
    number = 1
    while True:
        suffix = "" if number == 1 else f"-{number}"
        target = store / f"{report['created']}-{slug}{suffix}.md"
        try:
            # Exclusive create reserves the name, so two concurrent saves cannot share a path.
            with target.open("x", encoding="utf-8") as handle:
                handle.write(text)
        except FileExistsError:
            number += 1
            continue
        break
    return target


def remote_stores() -> list[tuple[str, Path]]:
    """The copies of other machines' report stores that agent-runs-sync wrote, as (machine, folder)."""
    value = os.environ.get("AGENT_RUNS_DIR")
    base = Path(value).expanduser() if value else Path.home() / ".local" / "state" / "agent-runs"
    remotes = base / "remotes"
    return [(machine.name, machine / "retro") for machine in sorted(remotes.iterdir())] if remotes.is_dir() else []


def load_reports(store: Path) -> list[tuple[str, dict[str, Any]]]:
    """Every report in the store and in the remote copies, newest first, as (label, report)."""
    loaded = []
    seen: set[str] = set()
    for machine, folder in [("", store), *remote_stores()]:
        for path in sorted(folder.glob("*.md")) if folder.is_dir() else []:
            if path.name in seen:
                continue
            seen.add(path.name)
            label = f"{machine}:{path.name}" if machine else path.name
            try:
                loaded.append((label, parse_report(path.read_text(encoding="utf-8"))))
            except ValueError as exc:
                raise ValueError(f"{label}: {exc}") from exc
    loaded.sort(key=lambda item: (item[1]["created"], item[0]), reverse=True)
    return loaded


def patterns(store: Path, last: int) -> list[dict[str, Any]]:
    """Group the findings of the newest `last` reports by target and kind, most-repeated first.

    Reports copied from another machine count too, labelled `<machine>:<file>`. A local report wins over a copy
    with the same file name, so one report never counts twice.
    """
    loaded = load_reports(store)

    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for label, report in loaded[:last]:
        for finding in report["findings"]:
            key = (finding["target"], finding["kind"])
            group = groups.setdefault(key, {"target": key[0], "kind": key[1], "reports": [], "findings": []})
            if label not in group["reports"]:
                group["reports"].append(label)
            group["findings"].append({"report": label, "created": report["created"], **finding})
    result = []
    for group in groups.values():
        group["runs"] = len(group["reports"])
        group["seen_once"] = group["runs"] == 1
        result.append(group)
    result.sort(key=lambda g: (-g["runs"], -len(g["findings"]), g["target"], g["kind"]))
    return result


RUN_SKILLS = "neo|matrix"
RUN_COMMAND = re.compile(rf"<command-name>/({RUN_SKILLS})</command-name>")
RUN_BASE_DIR = re.compile(rf"^Base directory for this skill: .*/skills/({RUN_SKILLS})\s*$")
RUN_PROMPT = re.compile(r"^Run /neo with the PR brief")
TIMESTAMP = re.compile(r'"timestamp":"([^"]+)"')
MIN_ID_PREFIX = 8


def _user_texts(line: str) -> list[str]:
    """The text of a user turn. Tool results are not user turns, so they give nothing."""
    try:
        entry = json.loads(line)
    except ValueError:
        return []
    if not isinstance(entry, dict) or entry.get("type") != "user" or entry.get("isSidechain"):
        return []
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return [content]
    if isinstance(content, list):
        return [
            b["text"]
            for b in content
            if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
        ]
    return []


def _is_run_turn(text: str) -> bool:
    first = text.lstrip().split("\n", 1)[0]
    return bool(RUN_COMMAND.search(text) or RUN_BASE_DIR.match(first) or RUN_PROMPT.match(first))


def scan_session(path: Path) -> dict[str, Any] | None:
    """Stream one transcript. Return its first and last timestamp and whether a user turn starts a run."""
    first = last = None
    is_run = False
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if match := TIMESTAMP.search(line):
                first = first or match.group(1)
                last = match.group(1)
            # Cheap test before the JSON parse: only user lines that name a run skill can start a run.
            if not is_run and '"type":"user"' in line and ("neo" in line or "matrix" in line):
                is_run = any(_is_run_turn(text) for text in _user_texts(line))
    return {"first": first, "last": last} if is_run and last else None


def run_sessions(projects_dirs: list[tuple[str, Path]]) -> list[dict[str, Any]]:
    """Run sessions from top-level transcripts, one per session ID, newest first. Subagent files sit deeper."""
    found: dict[str, dict[str, Any]] = {}
    for machine, base in projects_dirs:
        for path in sorted(base.glob("*/*.jsonl")) if base.is_dir() else []:
            info = scan_session(path)
            if info is None:
                continue
            session = {"session": path.stem, "project": path.parent.name, "machine": machine, **info}
            # The same session can sit in several project folders. Keep the copy that ran longest.
            if path.stem not in found or session["last"] > found[path.stem]["last"]:
                found[path.stem] = session
    return sorted(found.values(), key=lambda s: (s["last"], s["session"]), reverse=True)


def unreviewed(store: Path, projects_dir: Path | None, since: str | None) -> dict[str, Any]:
    """Run sessions that no saved report names, newer than `since` (default: newest report date minus one day)."""
    reports_found = load_reports(store)
    last_retro = reports_found[0][1]["created"] if reports_found else None
    reviewed = {sid for _, report in reports_found for sid in report["sessions"]}
    if since is None and last_retro:
        since = (datetime.date.fromisoformat(last_retro) - datetime.timedelta(days=1)).isoformat()

    local = projects_dir if projects_dir else Path.home() / ".claude" / "projects"
    folders = [("", local)] + [(m, d.parent / "claude-projects") for m, d in remote_stores()]
    sessions = [
        s
        for s in run_sessions(folders)
        if not any(
            s["session"] == sid or (len(sid) >= MIN_ID_PREFIX and s["session"].startswith(sid)) for sid in reviewed
        )
        and (since is None or s["last"][:10] >= since)
    ]
    return {"last_retro": last_retro, "since": since, "sessions": sessions}


def _unreviewed_text(result: dict[str, Any]) -> str:
    lines = [f"last retro: {result['last_retro'] or 'none'}; since: {result['since'] or 'all'}"]
    if not result["sessions"]:
        return "\n".join([*lines, "no unreviewed run sessions"])
    lines += ["| Session | Machine | First | Last | Project |", "| --- | --- | --- | --- | --- |"]
    for s in result["sessions"]:
        lines.append(f"| {s['session']} | {s['machine'] or 'local'} | {s['first']} | {s['last']} | {s['project']} |")
    return "\n".join(lines)


def _table(groups: list[dict[str, Any]]) -> str:
    rows = ["| Target | Kind | Runs | Findings |", "| --- | --- | --- | --- |"]
    for group in groups:
        runs = f"{group['runs']} (seen once)" if group["seen_once"] else str(group["runs"])
        titles = "; ".join(f"{f['title']} ({f['report']})" for f in group["findings"])
        rows.append(f"| {group['target']} | {group['kind']} | {runs} | {titles} |")
    return "\n".join(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dir", help="report store (default: $RETRO_DIR or .retro/ in the dotfiles checkout)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check").add_argument("file", type=Path)
    commands.add_parser("save").add_argument("file", type=Path)
    find = commands.add_parser("patterns")
    find.add_argument("--last", type=int, default=DEFAULT_LAST)
    find.add_argument("--json", action="store_true")
    new = commands.add_parser("unreviewed")
    new.add_argument("--since", help="YYYY-MM-DD (default: the newest report's date minus one day)")
    new.add_argument("--projects-dir", type=Path, help="Claude Code projects folder (default: ~/.claude/projects)")
    new.add_argument("--json", action="store_true")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    store = store_dir(args.dir)

    try:
        if args.command == "check":
            parse_report(args.file.read_text(encoding="utf-8"))
            print(f"ok: {args.file}")
        elif args.command == "save":
            print(save(args.file, store))
        elif args.command == "unreviewed":
            if args.since and not DATE.match(args.since):
                raise ValueError("--since must be YYYY-MM-DD")
            result = unreviewed(store, args.projects_dir, args.since)
            print(json.dumps(result, indent=2) if args.json else _unreviewed_text(result))
        else:
            groups = patterns(store, args.last)
            if args.json:
                print(json.dumps(groups, indent=2))
            elif not groups:
                print(f"no retro reports in {store}")
            else:
                print(_table(groups))
    except ValueError as exc:
        name = args.file if args.command in ("check", "save") else store
        print(f"error: {name}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
