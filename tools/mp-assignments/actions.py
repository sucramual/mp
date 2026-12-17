"""Fixed, read-only operations. A login check never grants access to a target."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from measurements import require

PROVIDERS = {"gh", "gcloud", "gcloud-adc", "spacelift", "signadot", "okta"}
STATUSES = {"ok", "expiring", "expired", "missing", "manual", "error"}
ROOT = Path(__file__).resolve().parent


def settings():
    path = Path.home() / ".config/mp/assignments.json"
    if not path.exists():
        return {}
    require(not path.stat().st_mode & 0o077 and not path.is_symlink(), "private configuration required")
    data = json.loads(path.read_bytes())
    require(isinstance(data, dict) and isinstance(data.get("repositories", []), list), "invalid local settings")
    return data


def run(argv):
    return subprocess.run(
        argv,
        cwd=Path.home(),
        env={**os.environ, "GH_PROMPT_DISABLED": "1", "CLOUDSDK_CORE_DISABLE_PROMPTS": "1"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def credentials(required, horizon):
    require(isinstance(required, list) and required and set(required) <= PROVIDERS, "unknown login")
    require(isinstance(horizon, str) and re.fullmatch(r"([0-9]{1,4}[dhms]){1,4}", horizon), "invalid horizon")
    helper = ROOT.parent / "auth-helper/bin/auth-helper"
    blocked = {"ok": False, "providers": dict.fromkeys(required, "error")}
    try:
        result = run(
            [
                sys.executable,
                str(helper),
                "check",
                "--only-required",
                "--require",
                ",".join(sorted(set(required))),
                "--horizon",
                horizon,
                "--json",
            ]
        )
        report = json.loads(result.stdout)
        rows = report["providers"]
        statuses = {r["name"]: r["status"] for r in rows}
        if (
            result.returncode not in (0, 1)
            or len(rows) != len(statuses)
            or set(statuses) != set(required)
            or not set(statuses.values()) <= STATUSES
        ):
            return blocked
        ok = result.returncode == 0 and report["ok"] is True and set(statuses.values()) == {"ok"}
        uncertain = sorted(
            r["name"] for r in rows if r.get("warning") or r.get("expires_source", "unknown") == "unknown"
        )
        return dict(ok=ok, providers=statuses, uncertain=uncertain)
    except (OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired):
        return blocked


def permitted(req):
    repo = req.get("repository", "")
    if not isinstance(repo, str) or not re.fullmatch(r"[a-zA-Z0-9][\w-]*/[a-zA-Z0-9_][\w.-]*", repo, re.ASCII):
        return False
    if repo not in settings().get("repositories", []):
        return False
    if req.get("action") == "github_repository":
        return req.get("number") is None
    return req.get("action") == "github_pull_request" and type(req.get("number")) is int and req["number"] > 0


def read(req):
    repo = req["repository"]
    number = req.get("number")
    endpoint = f"repos/{repo}" + (f"/pulls/{number}" if number else "")
    result = run(["gh", "api", "--hostname", "github.com", "--method", "GET", endpoint])
    if result.returncode:
        # A masked 404, network outage or quota failure does not prove an expired session.
        err = result.stderr
        cause = "unavailable"
        if "HTTP 401" in err:
            cause = "authentication"
        elif "rate limit" in err.lower() or "HTTP 429" in err:
            cause = "quota"
        elif "HTTP 403" in err:
            cause = "authorization"
        return dict(state="blocked", reason=cause)
    body = json.loads(result.stdout)
    if number:
        require(body["number"] == number and body["base"]["repo"]["full_name"] == repo, "wrong pull request")
        sha = body["head"]["sha"]
        require(
            re.fullmatch("[0-9a-f]{40}", sha) and body["state"] in ("open", "closed") and type(body["merged"]) is bool,
            "incomplete pull request evidence",
        )
        return dict(state="verified", sha=sha, merged=body["merged"], pr_state=body["state"])
    require(body["full_name"] == repo and type(body["id"]) is int and body["id"] > 0, "wrong repository")
    require(body["permissions"]["pull"] is True, "repository read permission missing")
    return dict(state="verified", repository_id=body["id"])
