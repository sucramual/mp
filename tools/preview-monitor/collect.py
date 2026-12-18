"""Read one inclusive UTC window of preview runs. Print JSON only after verification."""

import json
import subprocess
import sys
from datetime import datetime, timedelta

from settings import settings

PENDING = {"queued", "requested", "pending", "waiting", "in_progress"}
OTHER = {"timed_out", "neutral", "stale", "action_required", "startup_failure"}
SECOND = timedelta(seconds=1)


def utc(text):
    try:
        instant = datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
        if instant.isoformat() + "Z" == text:
            return instant
    except (ValueError, TypeError):
        pass
    raise ValueError("Expected UTC timestamp YYYY-MM-DDTHH:MM:SSZ")


def fetch(start, end, page):
    cfg = settings()
    endpoint = f"repos/{cfg.repository}/actions/workflows/{cfg.workflow}/runs"
    query = f"{endpoint}?created={start}..{end}&per_page=100&page={page}"
    try:
        reply = subprocess.run(
            ["gh", "api", "--hostname", "github.com", "--method", "GET", query],
            check=True,
            capture_output=True,
            timeout=30,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        raise ValueError("gh failed to read preview runs") from None
    data = json.loads(reply.stdout)
    count, rows = data["total_count"], data["workflow_runs"]
    if type(count) is not int or count < 0 or not isinstance(rows, list):
        raise ValueError("Invalid GitHub page")
    return count, rows


def record(row, start, end, seen):
    if row["path"] != f".github/workflows/{settings().workflow}":
        raise ValueError("Unexpected GitHub Actions workflow path")
    run_id, attempt = row["id"], row["run_attempt"]
    if type(run_id) is not int or run_id < 1 or type(attempt) is not int or attempt < 1:
        raise ValueError("Invalid run id or attempt")
    if run_id in seen:
        raise ValueError("Found duplicate run id")
    created, updated = row["created_at"], row["updated_at"]
    if utc(created) > utc(updated) or not start <= created <= end:
        raise ValueError("Invalid run time or outside requested window")

    status, outcome = row["status"], row["conclusion"]
    if status in PENDING and outcome is None:
        state = "pending"
    elif status == "completed" and outcome in OTHER:
        state = "other"
    elif status == "completed" and outcome in {"success", "failure", "cancelled", "skipped"}:
        state = outcome
    else:
        raise ValueError("Invalid run status or conclusion")
    seen[run_id] = dict(id=run_id, attempt=attempt, created=created, updated=updated, state=state)


def scan(start, end, seen):
    total, rows = fetch(start, end, 1)
    if total >= 1000:
        # GitHub limits each filtered search to 1,000 results. Split on whole seconds.
        first, last = utc(start), utc(end)
        if first == last:
            raise ValueError("GitHub search cap reached within one second")
        middle = first + SECOND * (((last - first) // SECOND) // 2)
        before = len(seen)
        scan(start, middle.isoformat() + "Z", seen)
        scan((middle + SECOND).isoformat() + "Z", end, seen)
        actual = len(seen) - before
        # GitHub can also cap total_count at 2,500 even when the children contain more.
        if actual < total or (total not in {1000, 2500} and actual != total):
            raise ValueError("Run count changed across search windows")
        return

    for offset in range(0, max(1, total), 100):
        if offset:
            count, rows = fetch(start, end, offset // 100 + 1)
            if count != total:
                raise ValueError("Run count changed between pages")
        if len(rows) != min(100, total - offset):
            raise ValueError("Received incomplete GitHub page")
        for row in rows:
            record(row, start, end, seen)


def window(start, end, tracked=()):
    """Keep explicit skipped outcomes for previously pending run IDs."""
    if utc(start) > utc(end):
        raise ValueError("Reversed time window")
    seen = {}
    try:
        scan(start, end, seen)
    except (KeyError, json.JSONDecodeError, UnicodeError, TypeError):
        raise ValueError("Malformed GitHub response") from None
    runs = [row for i, row in seen.items() if row["state"] != "skipped" or i in tracked]
    return dict(start=start, end=end, total=len(seen), skipped=len(seen) - len(runs), runs=runs)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: python collect.py START_ISO_UTC END_ISO_UTC")
    try:
        print(json.dumps(window(*sys.argv[1:])))
    except ValueError as error:
        raise SystemExit(str(error)) from None
