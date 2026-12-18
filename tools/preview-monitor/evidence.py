"""Read narrowly scoped evidence. Never store raw comments or job logs."""

import json
import re
import subprocess

import ledger
from settings import settings

MISMATCH = "GitHub evidence mismatch"


def read(path, *, log=False):
    flags = ["--allow-escape-sequences"] if log else []
    try:
        # Capture raw log bytes privately. Never write terminal controls to stdout.
        reply = subprocess.run(
            [
                "gh",
                "api",
                "--hostname",
                "github.com",
                "--method",
                "GET",
                *flags,
                f"repos/{settings().repository}/{path}",
            ],
            check=True,
            capture_output=True,
            timeout=30,
            stdin=subprocess.DEVNULL,
        )
        return reply.stdout.decode("utf-8", "replace") if log else json.loads(reply.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise ValueError("GitHub evidence unavailable. Keep the case open.") from None


def jobs(run, attempt):
    page = read(f"actions/runs/{run}/attempts/{attempt}/jobs?per_page=100")
    rows = page["jobs"]
    if len(rows) != page["total_count"] or any(j["run_id"] != run or j["run_attempt"] != attempt for j in rows):
        raise ValueError(MISMATCH)
    return rows


def refusal(body):
    """Return the requested commit and a short explanation without copying the comment."""
    head = re.search(r"The head is `([0-9a-f]{40})`\.", body)
    if not head:
        return
    if body.startswith("This `/preview` names no full commit SHA."):
        return head[1], "The gate refused a command without a full reviewed commit SHA."
    named = re.match(r"This `/preview` names `([0-9a-f]{40})`", body)
    if not named or named[1] == head[1]:
        return
    requested, current = named[1], head[1]
    if " ".join(body.split()) == (
        f"This `/preview` names `{requested}`, which is not the head of this pull request. "
        f"Review the new commits first: {settings().repo_url}/compare/{requested}...{current}. "
        f"The head is `{current}`. "
        "If you reviewed that commit, comment `/preview <sha>` with its SHA and any pages after it."
    ):
        return requested, "The preview gate refused a commit that was no longer the PR head."


def bot_comment(job, cid, pr, sha, *, ready):
    comment = read(f"issues/comments/{cid}")
    if (
        comment["id"] != cid
        or comment["issue_url"] != f"https://api.github.com/repos/{settings().repository}/issues/{pr}"
        or comment["user"]["login"] != "github-actions[bot]"
        or not job["started_at"] <= comment["created_at"] <= job["completed_at"]
    ):
        raise ValueError(MISMATCH)
    body = comment["body"]
    if ready:
        prefix = f"Preview for `{sha}`: https://pr-{pr}.{settings().preview_host}/"
        if not any(line.startswith(prefix) for line in body.splitlines()) or "\nReady after " not in body:
            raise ValueError(MISMATCH)
    elif not (request := refusal(body)) or request[0] != sha:
        raise ValueError(MISMATCH)
    # Several GitHub Actions workflows can report on the same PR and commit. Bind this exact comment to its job.
    log = read(f"actions/jobs/{job['id']}/logs", log=True)
    values = {line.partition(" ")[2].strip() for line in log.splitlines()}
    if f"{settings().repo_url}/pull/{pr}#issuecomment-{cid}" not in values or (ready and f"SHA: {sha}" not in values):
        raise ValueError(MISMATCH)


def finding(data):
    rows = jobs(data["run"], data["attempt"])
    failed = [
        j
        for j in rows
        if j["id"] == data["job"]
        and j["status"] == "completed"
        and j["conclusion"] in ("failure", "timed_out", "action_required", "startup_failure", "stale", "neutral")
    ]
    if len(failed) != 1:
        raise ValueError(MISMATCH)
    if data["kind"] == "rejected":
        if failed[0]["name"] != "gate":
            raise ValueError(MISMATCH)
        bot_comment(failed[0], data["refusal_comment"], data["pr"], data["sha"], ready=False)


def recovery(data):
    rows = jobs(data["success"], data["success_attempt"])
    passed = {j["name"]: j for j in rows if j["status"] == "completed" and j["conclusion"] == "success"}
    if (
        passed.get("publish", {}).get("id") != data["published_job"]
        or passed.get("preview-url-check", {}).get("id") != data["checked_job"]
        or "report" not in passed
    ):
        raise ValueError(MISMATCH)
    bot_comment(passed["report"], data["ready_comment"], data["pr"], data["sha"], ready=True)


def reported_comment(job):
    log = read(f"actions/jobs/{job['id']}/logs", log=True)
    pattern = re.compile(re.escape(settings().repo_url) + r"/pull/([1-9][0-9]*)#issuecomment-([1-9][0-9]*)")
    matches = [m.groups() for line in log.splitlines() if (m := pattern.fullmatch(line.partition(" ")[2].strip()))]
    if len(matches) == 1:
        return tuple(map(int, matches[0]))


def discover_refusal(item):
    run, attempt = item["run"], item["attempt"]
    gates = [j for j in jobs(run, attempt) if j["name"] == "gate" and j["conclusion"] == "failure"]
    if len(gates) != 1 or item.get("job") not in (None, gates[0]["id"]):
        return
    if not (ref := reported_comment(gates[0])):
        return
    pr, cid = ref
    if item.get("pr") not in (None, pr) or item.get("refusal_comment") not in (None, cid):
        return
    request = refusal(read(f"issues/comments/{cid}")["body"])
    if not request or item.get("sha") not in (None, request[0]):
        return
    return ledger.Finding(
        run=run,
        attempt=attempt,
        pr=pr,
        sha=request[0],
        job=gates[0]["id"],
        refusal_comment=cid,
        kind="rejected",
        evidence=request[1],
        next_step="Verify a later preview for the same PR and commit.",
    ).model_dump()


def discover_success(r):
    passed = {j["name"]: j for j in jobs(r["id"], r["attempt"]) if j["conclusion"] == "success"}
    if not {"publish", "preview-url-check", "report"} <= passed.keys():
        return
    if ref := reported_comment(passed["report"]):
        pr, cid = ref
        body = read(f"issues/comments/{cid}")["body"]
        commits = set(re.findall(r"Preview for `([a-f0-9]{40})`:", body))
        if len(commits) == 1:
            return dict(
                pr=pr,
                sha=commits.pop(),
                success=r["id"],
                success_attempt=r["attempt"],
                published_job=passed["publish"]["id"],
                checked_job=passed["preview-url-check"]["id"],
                ready_comment=cid,
            )


def reconcile(monitor):
    runs, items = monitor.observations()
    waiting, errors = [], set()
    for item in items:
        if item["kind"] == "rejected":
            waiting.append(item)
        elif item["kind"] in ("unreviewed", "unknown"):
            try:
                if f := discover_refusal(item):
                    monitor.execute("finding", f, verify=finding)
                    waiting.append(f)
            except (KeyError, ValueError, TypeError):
                errors.add(item["run"])
    for r in sorted(runs.values(), key=lambda r: (r["created"], r["id"])):
        if not waiting:
            break
        eligible = [f for f in waiting if r["created"] >= runs[f["run"]]["created"]]
        if not eligible or r["state"] != "success":
            continue
        try:
            candidate = discover_success(r)
            if not candidate:
                continue
            for f in eligible:
                if (f["pr"], f["sha"]) != (candidate["pr"], candidate["sha"]):
                    continue
                proof = ledger.Proof(run=f["run"], attempt=f["attempt"], **candidate)
                monitor.execute("recover", proof.model_dump(), verify=recovery)
                waiting.remove(f)
        except (KeyError, ValueError, TypeError):
            errors.add(r["id"])
    return monitor.execute("status") | {"evidence_gaps": sorted(errors)}
