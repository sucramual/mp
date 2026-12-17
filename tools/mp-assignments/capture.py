"""Read local client histories. Keep references and hashes, never conversation bodies."""

import json
import re
import sqlite3
import sys
from collections import defaultdict
from contextlib import closing
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

READ_ERRORS = (OSError, ValueError, EOFError, ImportError)
if sys.version_info >= (3, 14):
    from compression import zstd

    READ_ERRORS += (zstd.ZstdError,)

MARKER = "mp-metrics-observer-"
EVIDENCE_EVENTS = ("task_complete", "turn_aborted", "raw_response_completed")
CONTEXT = (
    "# AGENTS.md instructions",
    "<environment_context>",
    "<subagent_notification",
    "<task-notification",
    "<teammate-message",
    "<turn_aborted>",
    "<system-reminder>",
    "<local-command",
    "<command-stdout",
    "<bash-stdout",
    "<ide_",
    "<permissions instructions",
    "This session is being continued",
    "Base directory for this skill",
    "[Request interrupted",
)
SCHEDULE = re.compile(r'<automation_id>\s*([^<\s]+)|<scheduled-task[^>]* name="([^"]+)"')


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def utc(value: str) -> str:
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("ambiguous time")
    return stamp.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def logs(path: Path):
    if path.suffix != ".zst":
        return path.open("rb")
    if sys.version_info < (3, 14):
        raise ImportError("compressed history requires Python 3.14")
    return zstd.open(path, "rb")


def body(message):
    content = message.get("content", "")
    if isinstance(content, list):
        content = " ".join(
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and part.get("type") in ("input_text", "text", "output_text")
        )
    return re.sub(r"<system-reminder>.*?</system-reminder>", "", content, flags=re.S).strip()


def signal(row, codex):
    """Return a signal kind and transient text for local inspection."""
    if codex:
        if row.get("type") != "response_item":
            return None
        message = row["payload"]
        if message.get("type") == "function_call_output" and message.get("name") == "automation_run":
            return "scheduled", str(message["output"])
        if message.get("role") != "user":
            return None
    else:
        if row.get("type") != "user" or row.get("isSidechain"):
            return None
        message = row["message"]
        origin = row.get("origin") or {}
        if isinstance(origin, dict) and origin.get("subkind") == "scheduled-trigger":
            return "scheduled", body(message)
        if row.get("isMeta"):
            return None
    text = body(message)
    if text.startswith(("<heartbeat>", "<scheduled-task", "Automation:", "<automation_run>")):
        return "scheduled", text
    if not text:
        for part in message.get("content", []):
            if isinstance(part, dict) and part.get("type") in ("input_image", "image", "document", "input_file"):
                return "request", "[attachment]"
        return None
    if text.startswith(CONTEXT):
        return None
    return ("reply" if text.startswith("<send_user_message_question_reply>") else "request"), text


def _identifier(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("invalid identifier")
    return value


def _worker_parent(meta):
    source = meta.get("source")
    if isinstance(source, dict) and "subagent" in source:
        worker = source["subagent"]
        if isinstance(worker, dict):
            spawn = worker.get("thread_spawn") or {}
            if spawn.get("parent_thread_id"):
                return _identifier(spawn["parent_thread_id"])
        return "unlinked"
    return None


def read_source(path, provider, after):
    codex = provider == "Codex"
    name = path.name.split(".jsonl")[0]
    session = name[-36:] if codex else name
    parent = path.parent.parent.name if path.parent.name == "subagents" else None
    if not codex and name.startswith("agent-") and not parent:
        parent = "unlinked"
    inputs = {}
    earlier = skipping = False
    bad, unmatched = [], []
    fingerprint, last = sha256(), None
    scheduled = before = None
    number = 0
    with logs(path) as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                payload = row.get("payload") or {}
                if codex and row.get("type") == "session_meta":
                    # A broken worker link must not turn a delegated brief into a new request.
                    parent = "unlinked"
                    session = _identifier(payload["id"])
                    parent = _worker_parent(payload)
                    continue
                event = payload.get("type") if codex and row.get("type") == "event_msg" else None
                candidate = signal(row, codex)
                if not row.get("timestamp"):
                    if candidate or event == "task_started":
                        bad.append(number)
                    continue
                stamp = utc(row["timestamp"])
                if stamp <= after:
                    earlier |= bool(candidate)
                    continue

                if event == "task_started":
                    if scheduled:
                        unmatched.append(scheduled)
                    skipping = False
                    trigger = (payload.get("turn_attribution") or {}).get("turn_trigger")
                    automatic = not parent and re.search("automation|cron|scheduled", str(trigger))
                    scheduled = (number, stamp) if automatic else None
                    before = (fingerprint.copy(), last) if scheduled else None
                if candidate and not parent:
                    kind, text = candidate
                    if scheduled and kind != "reply":
                        kind = "scheduled"
                    if kind == "scheduled" and MARKER in text:
                        # Codex emits context before the heartbeat. Exclude the whole observer turn.
                        if scheduled and before:
                            fingerprint, last = before
                        skipping = True
                        scheduled = None
                        continue
                    skipping = False
                    task = None
                    if kind == "scheduled":
                        scheduled = None
                        if match := SCHEDULE.search(text):
                            task = match[1] or match[2]
                    # A copied Claude message retains its original session and UUID.
                    identity = session if codex else _identifier(row.get("sessionId") or session)
                    uid = payload.get("id") if codex else row.get("uuid")
                    uid = _identifier(uid) if uid else stamp + digest(text.encode())
                    key = digest(f"{provider}/{identity}/{uid}".encode())[:16]
                    if key in inputs:
                        continue
                    inputs[key] = dict(
                        id=key,
                        provider=provider,
                        session=identity,
                        at=stamp,
                        signal=kind,
                        line=number,
                        earlier_thread=earlier,
                        source_hash=digest(line),
                        task=task,
                    )
                if skipping:
                    continue
                if codex and row.get("type") != "response_item" and event not in EVIDENCE_EVENTS:
                    continue
                last = stamp
                fingerprint.update(line)
            except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
                bad.append(number)
    if scheduled:
        unmatched.append(scheduled)
    return dict(
        provider=provider,
        session=session,
        parent=parent,
        inputs=list(inputs.values()),
        last=last,
        lines=number,
        fingerprint=fingerprint.hexdigest(),
        bad=bad[:10],
        unmatched=unmatched,
    )


def _index(sources):
    """Attach worker evidence to the original session. Ignore repeated copies of the same transcript."""
    parents = {source["session"]: source["parent"] for source in sources if source["parent"]}
    groups = defaultdict(set)
    records = {}
    for source in sources:
        owner = source["session"]
        walked = set()
        while owner in parents and owner not in walked:
            walked.add(owner)
            owner = parents[owner]
        if source["last"]:
            groups[owner].add(source["fingerprint"])
        for item in source["inputs"]:
            if item["id"] not in records or item["session"] == source["session"]:
                records[item["id"]] = item
            if item["session"] != source["session"]:
                groups[item["session"]].add(source["fingerprint"])
    versions = {sid: digest(" ".join(sorted(hashes)).encode()) for sid, hashes in groups.items()}
    return records, versions


def discover(home: Path, after: str, cache: dict):
    """Read active and archived histories, including SSH work saved on this host."""
    codex = ("**/rollout-*.jsonl", "**/rollout-*.jsonl.zst")
    roots = (
        ("Claude", home / ".claude/projects", ("*/*.jsonl", "*/*/subagents/*.jsonl")),
        ("Codex", home / ".codex/sessions", codex),
        ("Codex", home / ".codex/archived_sessions", codex),
    )
    after = utc(after)
    cutoff = datetime.fromisoformat(after).timestamp()
    sources, gaps = {}, []
    files = {"Claude": set(), "Codex": set()}
    for provider, base, patterns in roots:
        if not base.is_dir():
            gaps.append(f"Unavailable {base}")
            continue
        for pattern in patterns:
            files[provider].update(path.resolve() for path in base.glob(pattern))
    for provider, paths in files.items():
        for path in sorted(paths):
            try:
                stat = path.stat()
                if stat.st_mtime < cutoff and stat.st_ctime < cutoff:
                    continue
                key = str(path)
                token = [3, after, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size]
                info = cache.get(key)
                if not info or info.get("stat") != token:
                    info = read_source(path, provider, after)
                    info["stat"] = token
                sources[key] = info
                if info["bad"]:
                    gaps.append(f"{path.name} unreadable lines {info['bad']}")
                for line, _ in info["unmatched"]:
                    gaps.append(f"{path.name} scheduled turn needs inspection at line {line}")
            except READ_ERRORS as exc:
                gaps.append(f"{path.name} {type(exc).__name__}")
    records, versions = _index(sources.values())
    return sources, records, versions, gaps, {provider: len(paths) for provider, paths in files.items()}


def schedules(home: Path):
    """Check for due tasks even when no session appeared. Read IDs and timing only."""
    tasks, missing = [], []
    db = home / ".codex/sqlite/codex.db"
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as connection:
            query = """
                SELECT id, last_run_at, next_run_at, rrule FROM automations
                WHERE status = 'ACTIVE' AND instr(prompt, ?) = 0
            """
            for key, last, following, rule in connection.execute(query, (MARKER,)):
                tasks.append(dict(provider="Codex", task=_identifier(key), last=last, next=following, rule=rule))
    except (sqlite3.Error, ValueError):
        missing.append("Codex schedule unavailable")

    catalogs = list(home.glob("Library/Application Support/Claude/claude-code-sessions/*/*/scheduled-tasks.json"))
    if not catalogs:
        missing.append("Claude schedule unavailable")
    for path in catalogs:
        try:
            for item in json.loads(path.read_text())["scheduledTasks"]:
                if item.get("enabled"):
                    tasks.append(
                        dict(
                            provider="Claude",
                            task=_identifier(item["id"]),
                            last=item.get("lastRunAt"),
                            due=item.get("lastScheduledFor"),
                            rule=item.get("cronExpression", item.get("fireAt")),
                        )
                    )
        except (KeyError, ValueError, OSError, AttributeError, TypeError):
            missing.append("Claude schedule unavailable")
    return sorted(tasks, key=lambda task: (task["provider"], task["task"])), missing
