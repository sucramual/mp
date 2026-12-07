"""Runs the PR watcher, `skills/review-pr/scripts/watch-pr.sh`, against a fake `gh`.

The watcher is the one wait for an open PR. It must end the wait on each state change that needs the
worker, and print which one: a required check fails, every required check has passed, the review
decision changes, a comment, review, or reaction arrives, the head moves, a merge conflict appears, the PR
becomes ready, or it merges or closes. A single passing check while others still run needs no worker.
It must not end the wait on comments from bots that never need action. A failed read ends the wait with an
error, so the agent reads again and stops on the failure instead of waiting blind.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

from conftest import REPO_ROOT

SCRIPT = REPO_ROOT / "skills" / "review-pr" / "scripts" / "watch-pr.sh"

# The fake gh answers each endpoint from a JSON file: REST paths by their path, GraphQL by `graphql`.
# From poll CHANGE_AT on, it answers from the "after" file when one exists. It counts polls by the
# GraphQL reads, which the watcher makes once per poll.
# It fails the first FAIL_TIMES reads of the endpoint FAIL_KEY with FAIL_MESSAGE, as a network error does.
FAKE_GH = r"""#!/bin/bash
set -u
endpoint="" jq=""
while [ $# -gt 0 ]; do
  case "$1" in
    api|--paginate) ;;
    -f|-F) shift ;;
    --jq) jq="$2"; shift ;;
    *) endpoint="$1" ;;
  esac
  shift
done
key=$(printf '%s' "${endpoint%%\?*}" | tr '/' '_')
if [ "$key" = "${FAIL_KEY:-}" ]; then
  echo x >> "$FAKE_DIR/failures"
  if [ "$(wc -l < "$FAKE_DIR/failures" | tr -d ' ')" -le "${FAIL_TIMES:-0}" ]; then
    echo "${FAIL_MESSAGE:-HTTP 502: Bad Gateway}" >&2
    exit 1
  fi
fi
if [ "$key" = "graphql" ]; then
  echo x >> "$FAKE_DIR/polls"
fi
polls=$(wc -l < "$FAKE_DIR/polls" | tr -d ' ')
file="$FAKE_DIR/$key.json"
if [ "$polls" -ge "${CHANGE_AT:-999}" ] && [ -f "$FAKE_DIR/$key.after.json" ]; then
  file="$FAKE_DIR/$key.after.json"
fi
[ -f "$file" ] || { echo "HTTP 404: Not Found" >&2; exit 1; }
jq -r "$jq" "$file"
"""

SHA = "abc"


def check(name: str, conclusion: str | None, required: bool = True) -> dict[str, object]:
    """One check run in the GraphQL rollup. A None conclusion means the run is still in progress."""
    return {
        "__typename": "CheckRun",
        "name": name,
        "status": "IN_PROGRESS" if conclusion is None else "COMPLETED",
        "conclusion": conclusion,
        "isRequired": required,
    }


def pr(
    *,
    state: str = "OPEN",
    mergeable: str = "MERGEABLE",
    review: str | None = "REVIEW_REQUIRED",
    head: str = SHA,
    checks: Sequence[Mapping[str, object]] = (check("backend", None),),
    protected: Sequence[str] | None = (),
) -> dict[str, object]:
    """The GraphQL answer for the PR: its state, mergeability, review decision, head, and checks."""
    rollup = {"contexts": {"nodes": list(checks)}}
    node = {"commit": {"statusCheckRollup": rollup}}
    pull = {
        "state": state,
        "mergeable": mergeable,
        "reviewDecision": review,
        "headRefOid": head,
        "commits": {"nodes": [node]},
        # A repository that uses rulesets has no branch protection rule: GitHub answers null.
        "baseRef": {
            "branchProtectionRule": None if protected is None else {"requiredStatusCheckContexts": list(protected)}
        },
    }
    return {"data": {"repository": {"pullRequest": pull}}}


BASE: dict[str, object] = {
    "graphql": pr(),
    "user": {"login": "agent"},
    "repos_o_r_pulls_7": {"base": {"ref": "main"}},
    "repos_o_r_rules_branches_main": [],
    "repos_o_r_issues_7_comments": [
        {"id": 1, "updated_at": "2026-11-02T10:00:00Z", "user": {"login": "chatgpt-codex-connector[bot]"}},
        {"id": 2, "updated_at": "2026-11-02T10:00:00Z", "user": {"login": "nx-cloud[bot]"}},
    ],
    "repos_o_r_pulls_7_comments": [],
    "repos_o_r_pulls_7_reviews": [],
    "repos_o_r_issues_7_reactions": [],
}


BASE_COMMENTS = BASE["repos_o_r_issues_7_comments"]


def _run(
    tmp_path: Path,
    after: Mapping[str, object],
    change_at: int,
    *,
    base: Mapping[str, object] | None = None,
    drop: str | None = None,
    timeout: int | None = None,
    state_dir: Path | None = None,
    options_last: bool = False,
    fail: tuple[str, int] | None = None,
    fail_message: str | None = None,
):
    fake = tmp_path / "fake"
    fake.mkdir(parents=True)
    (fake / "polls").write_text("")
    for key, value in {**BASE, **(base or {})}.items():
        if key != drop:
            (fake / f"{key}.json").write_text(json.dumps(value))
    for key, value in after.items():
        (fake / f"{key}.after.json").write_text(json.dumps(value))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_DIR": str(fake),
        "CHANGE_AT": str(change_at),
        "WATCH_PR_POLL_SECONDS": "0",
        "WATCH_PR_RETRY_SECONDS": "0",
        "WATCH_PR_STATE_DIR": str(state_dir or tmp_path / "state"),
    }
    if fail is not None:
        env |= {"FAIL_KEY": fail[0], "FAIL_TIMES": str(fail[1])}
    if fail_message is not None:
        env["FAIL_MESSAGE"] = fail_message
    options: list[str] = []
    if timeout is not None:
        options += ["--timeout", str(timeout)]
    args = ["bash", str(SCRIPT), "o/r", "7", *options] if options_last else ["bash", str(SCRIPT), *options, "o/r", "7"]
    result = subprocess.run(args, env=env, capture_output=True, text=True, timeout=20, check=False)
    polls = len((fake / "polls").read_text().splitlines())
    return result, polls


def _events(result: subprocess.CompletedProcess[str]) -> list[str]:
    assert result.returncode == 0, result.stderr
    return [line for line in result.stdout.splitlines() if line.startswith("event: ")]


def test_an_edited_reviewer_comment_ends_the_wait(tmp_path: Path) -> None:
    # Bug: a fingerprint of comment counts never changes when the Codex bot edits "running" to "completed".
    edited = [
        {"id": 1, "updated_at": "2026-11-02T10:05:00Z", "user": {"login": "chatgpt-codex-connector[bot]"}},
        {"id": 2, "updated_at": "2026-11-02T10:00:00Z", "user": {"login": "nx-cloud[bot]"}},
    ]
    result, polls = _run(tmp_path, {"repos_o_r_issues_7_comments": edited}, change_at=3)
    assert _events(result) == ["event: comment"]
    assert polls == 3, "the wait should go on through the unchanged polls and end on the first changed one"


def test_a_new_head_or_review_ends_the_wait(tmp_path: Path) -> None:
    result, _ = _run(tmp_path, {"graphql": pr(head="def")}, change_at=2)
    assert _events(result) == ["event: head def"]

    review = [{"id": 9, "state": "COMMENTED", "user": {"login": "someone"}}]
    result, _ = _run(tmp_path / "second", {"repos_o_r_pulls_7_reviews": review}, change_at=2)
    assert _events(result) == ["event: review"]


def test_a_failed_read_ends_the_wait_with_an_error(tmp_path: Path) -> None:
    # Bug: a loop that hides read errors waits forever on a PR it cannot read.
    result, polls = _run(tmp_path, {}, change_at=999, drop="repos_o_r_pulls_7_reviews")
    assert result.returncode != 0
    assert "read failed" in result.stderr
    assert "event:" not in result.stdout
    assert polls == 1, "the wait should stop at the first read"


def test_a_failed_required_check_ends_the_wait_at_once(tmp_path: Path) -> None:
    # Bug: a watcher that waits for every check to finish leaves a red PR unfixed while slow checks run.
    base = {"graphql": pr(checks=[check("backend", None), check("e2e", None)])}
    failed = pr(checks=[check("backend", "FAILURE"), check("e2e", None)])
    result, polls = _run(tmp_path, {"graphql": failed}, change_at=3, base=base)
    assert _events(result) == ["event: check-finished fail backend"]
    assert polls == 3


def test_a_pass_while_other_required_checks_run_does_not_end_the_wait(tmp_path: Path) -> None:
    # Bug (/matrix run, 2026-11-19): the watcher woke a /neo worker on each of 22 passing checks. Each wake
    # cost a turn, and Claude Code posted a "waiting on its own background work" notice to the coordinator.
    base = {"graphql": pr(checks=[check("backend", None), check("e2e", None)])}
    one_passed = pr(checks=[check("backend", "SUCCESS"), check("e2e", None)])
    result, polls = _run(tmp_path, {"graphql": one_passed}, change_at=2, base=base, timeout=1)
    assert _events(result) == ["event: timeout"]
    assert polls >= 2, "the wait should have seen the passed check before it timed out"


def test_the_last_required_check_passing_ends_the_wait(tmp_path: Path) -> None:
    # Bug: Auto-fix wakes the run on a failure, not on a pass, so a green PR waited with nothing awake.
    base = {"graphql": pr(checks=[check("backend", "SUCCESS"), check("e2e", None)])}
    all_passed = pr(checks=[check("backend", "SUCCESS"), check("e2e", "SUCCESS")])
    result, polls = _run(tmp_path, {"graphql": all_passed}, change_at=3, base=base)
    assert _events(result) == ["event: checks-passed"]
    assert polls == 3, "the first read sees e2e still running, so the wait goes on until it passes"


def test_a_check_that_is_not_required_does_not_end_the_wait(tmp_path: Path) -> None:
    # Bug: a watcher that wakes on every one of a monorepo's 60 checks spends a turn on each.
    base = {"graphql": pr(checks=[check("backend", None), check("lint-extra", None, required=False)])}
    after = {"graphql": pr(checks=[check("backend", None), check("lint-extra", "FAILURE", required=False)])}
    result, polls = _run(tmp_path, after, change_at=2, base=base, timeout=1)
    assert _events(result) == ["event: timeout"]
    assert polls >= 2, "the wait should have seen the changed check before it timed out"


def test_a_review_decision_change_ends_the_wait(tmp_path: Path) -> None:
    after = {"graphql": pr(review="CHANGES_REQUESTED")}
    result, _ = _run(tmp_path, after, change_at=2)
    assert _events(result) == ["event: review-decision CHANGES_REQUESTED"]


def test_a_merge_conflict_ends_the_wait(tmp_path: Path) -> None:
    result, _ = _run(tmp_path, {"graphql": pr(mergeable="CONFLICTING")}, change_at=2)
    assert _events(result) == ["event: conflict"]


def test_a_pr_that_becomes_ready_ends_the_wait(tmp_path: Path) -> None:
    # Bug (2026-11-03): an approved PR with green checks waited 7.5 hours, because nothing woke the worker
    # when GitHub finished computing that it could merge.
    green = [check("backend", "SUCCESS")]
    base = {"graphql": pr(review="APPROVED", mergeable="UNKNOWN", checks=green)}
    after = {"graphql": pr(review="APPROVED", mergeable="MERGEABLE", checks=green)}
    result, _ = _run(tmp_path, after, change_at=2, base=base, state_dir=tmp_path / "seeded")
    # The first run has no record, so it reports what it found: the approval and the green check.
    first = _events(result)
    assert "event: ready" not in first
    assert "event: review-decision APPROVED" in first

    result, _ = _run(tmp_path / "second", after, change_at=2, base=base, state_dir=tmp_path / "seeded")
    assert _events(result) == ["event: ready"]


def test_a_merged_or_closed_pr_ends_the_wait(tmp_path: Path) -> None:
    result, _ = _run(tmp_path, {"graphql": pr(state="MERGED")}, change_at=2)
    assert _events(result) == ["event: merged"]

    result, _ = _run(tmp_path / "second", {"graphql": pr(state="CLOSED")}, change_at=2)
    assert _events(result) == ["event: closed"]


def test_bot_status_comments_and_review_start_marks_do_not_end_the_wait(tmp_path: Path) -> None:
    # Bug (2026-11-03): edits to the Nx Cloud status comment woke the worker 6 times with nothing to do.
    comments = [
        {"id": 1, "updated_at": "2026-11-02T10:00:00Z", "user": {"login": "chatgpt-codex-connector[bot]"}},
        {"id": 2, "updated_at": "2026-11-02T10:09:00Z", "user": {"login": "nx-cloud[bot]"}},
        {"id": 3, "updated_at": "2026-11-02T10:09:00Z", "user": {"login": "github-actions[bot]"}},
    ]
    eyes = [{"id": 5, "content": "eyes", "user": {"login": "codex"}}]
    after = {"repos_o_r_issues_7_comments": comments, "repos_o_r_issues_7_reactions": eyes}
    result, polls = _run(tmp_path, after, change_at=2, timeout=1)
    assert _events(result) == ["event: timeout"]
    assert polls >= 2, "the wait should have seen the bot comments before it timed out"

    # The same kind of change from a reviewer still ends the wait.
    thumbs = [{"id": 6, "content": "+1", "user": {"login": "codex"}}]
    result, _ = _run(tmp_path / "second", {"repos_o_r_issues_7_reactions": thumbs}, change_at=2)
    assert _events(result) == ["event: reaction"]


def test_a_change_between_two_runs_ends_the_next_run_at_once(tmp_path: Path) -> None:
    # Bug: a watcher that takes its baseline at start misses a check that finished while the worker was
    # busy, so the worker waits for a change that already happened.
    state = tmp_path / "state"
    review = [{"id": 9, "state": "COMMENTED", "user": {"login": "someone"}}]
    result, _ = _run(tmp_path / "first", {"repos_o_r_pulls_7_reviews": review}, change_at=2, state_dir=state)
    assert _events(result) == ["event: review"]

    finished = {"graphql": pr(checks=[check("backend", "SUCCESS")])}
    result, polls = _run(tmp_path / "second", {}, change_at=999, base=finished, state_dir=state)
    assert _events(result) == ["event: checks-passed"]
    assert polls == 1, "the run should end on its first read"


def test_checks_that_pass_on_a_new_head_between_two_runs_end_the_next_run(tmp_path: Path) -> None:
    # Bug a careless fix makes: comparing only "all passed" before and now hides a new head whose checks
    # all passed while the worker was busy, because the old head had also passed.
    state = tmp_path / "state"
    green_old = {"graphql": pr(checks=[check("backend", "SUCCESS")])}
    result, _ = _run(tmp_path / "first", {}, change_at=999, base=green_old, state_dir=state)
    assert _events(result) == ["event: checks-passed"]

    green_new = {"graphql": pr(head="def", checks=[check("backend", "SUCCESS")])}
    result, polls = _run(tmp_path / "second", {}, change_at=999, base=green_new, state_dir=state, timeout=1)
    assert _events(result) == ["event: checks-passed"]
    assert polls == 1, "the run should end on its first read"


def test_a_state_that_the_last_run_saw_does_not_end_the_next_run(tmp_path: Path) -> None:
    # Bug: a watcher that reports any ready PR at start wakes a parked PR at once, again and again.
    state = tmp_path / "state"
    ready = {"graphql": pr(review="APPROVED", checks=[check("backend", "SUCCESS")])}
    result, _ = _run(tmp_path / "first", {}, change_at=999, base=ready, state_dir=state)
    assert "event: ready" in _events(result)

    result, _ = _run(tmp_path / "second", {}, change_at=999, base=ready, state_dir=state, timeout=1)
    assert _events(result) == ["event: timeout"]


def test_a_comment_between_two_runs_ends_the_next_run_at_once(tmp_path: Path) -> None:
    # Bug: a watcher that takes its comment baseline at start hides a review that arrived while the worker
    # was fixing the last round, so nothing wakes the worker for it.
    state = tmp_path / "state"
    result, _ = _run(tmp_path / "first", {"graphql": pr(state="MERGED")}, change_at=2, state_dir=state)
    assert _events(result) == ["event: merged"]

    review = [{"id": 9, "state": "CHANGES_REQUESTED", "user": {"login": "someone"}}]
    base = {"graphql": pr(state="MERGED"), "repos_o_r_pulls_7_reviews": review}
    result, polls = _run(tmp_path / "second", {}, change_at=999, base=base, state_dir=state)
    assert _events(result) == ["event: review"]
    assert polls == 1, "the run should end on its first read"


def test_the_agents_own_posts_do_not_end_the_wait(tmp_path: Path) -> None:
    # Bug: once comments carry over between runs, the worker's own thread replies would wake it each round.
    state = tmp_path / "state"
    result, _ = _run(tmp_path / "first", {"graphql": pr(state="MERGED")}, change_at=2, state_dir=state)
    assert _events(result) == ["event: merged"]

    reply = [{"id": 8, "updated_at": "2026-11-02T10:10:00Z", "user": {"login": "agent"}}]
    thumbs = [{"id": 6, "content": "+1", "user": {"login": "agent"}}]
    base = {"graphql": pr(state="MERGED"), "repos_o_r_pulls_7_comments": reply, "repos_o_r_issues_7_reactions": thumbs}
    result, _ = _run(tmp_path / "second", {}, change_at=999, base=base, state_dir=state, timeout=1)
    assert _events(result) == ["event: timeout"]


def test_mergeable_going_unknown_and_back_does_not_report_ready_again(tmp_path: Path) -> None:
    # Bug (/matrix run retro, 2026-11-05): when main moved, GitHub set a parked ready PR to mergeable UNKNOWN
    # while it recomputed. The watcher counted that as "not ready", so the next MERGEABLE read fired "ready"
    # again on an unchanged PR, and the worker restarted the watcher in a loop.
    state = tmp_path / "state"
    green = [check("backend", "SUCCESS")]
    ready = {"graphql": pr(review="APPROVED", checks=green)}
    unknown = {"graphql": pr(review="APPROVED", mergeable="UNKNOWN", checks=green)}
    result, _ = _run(tmp_path / "first", {}, change_at=999, base=ready, state_dir=state)
    assert "event: ready" in _events(result)

    result, _ = _run(tmp_path / "second", {}, change_at=999, base=unknown, state_dir=state, timeout=1)
    assert _events(result) == ["event: timeout"]

    result, polls = _run(tmp_path / "third", {}, change_at=999, base=ready, state_dir=state, timeout=1)
    assert _events(result) == ["event: timeout"]
    assert polls >= 2, "the run should have read the PR more than once before it timed out"


def test_mergeable_unknown_then_conflicting_still_reports_the_conflict(tmp_path: Path) -> None:
    # Bug a careless fix makes: carrying the old mergeable value forward forever would hide a real conflict.
    green = [check("backend", "SUCCESS")]
    base = {"graphql": pr(review="APPROVED", mergeable="UNKNOWN", checks=green)}
    after = {"graphql": pr(review="APPROVED", mergeable="CONFLICTING", checks=green)}
    result, _ = _run(tmp_path, after, change_at=2, base=base, state_dir=tmp_path / "seeded")
    assert "event: conflict" not in _events(result), "the first read sees no conflict yet"
    result, _ = _run(tmp_path / "second", after, change_at=2, base=base, state_dir=tmp_path / "seeded")
    assert _events(result) == ["event: conflict"]


def test_options_after_the_pr_arguments_work(tmp_path: Path) -> None:
    # Bug (/matrix run retro, 2026-11-05): the /neo example put --timeout after OWNER/REPO PR, and the watcher
    # exited with its usage line, so the worker had no wake source.
    result, polls = _run(tmp_path, {}, change_at=999, timeout=1, options_last=True)
    assert _events(result) == ["event: timeout"]
    assert polls >= 2, "the run should have read the PR more than once before it timed out"


def test_a_required_check_with_no_run_yet_is_not_a_pass(tmp_path: Path) -> None:
    # Bug (agent run): the rollup lists only runs that exist. Two of four required checks had passed and two
    # had not started, so the watcher fired "checks-passed" and then waited hours with nothing awake.
    required = ["backend", "e2e"]
    base = {"graphql": pr(checks=[check("backend", "SUCCESS")], protected=required)}
    started = pr(checks=[check("backend", "SUCCESS"), check("e2e", None)], protected=required)
    result, polls = _run(tmp_path, {"graphql": started}, change_at=2, base=base, timeout=1)
    assert _events(result) == ["event: timeout"]
    assert polls >= 2, "the wait should have seen the new run before it timed out"

    done = pr(checks=[check("backend", "SUCCESS"), check("e2e", "SUCCESS")], protected=required)
    result, _ = _run(tmp_path / "second", {"graphql": done}, change_at=3, base=base)
    assert _events(result) == ["event: checks-passed"]


def test_bot_status_comments_do_not_end_the_wait_but_findings_do(tmp_path: Path) -> None:
    # Bug (agent run): backlink, progress, and rate-limit comments from bots woke the worker
    # with nothing to do. The rule must stay narrow: a comment that holds findings still wakes it.
    def comment(cid: int, login: str, body: str) -> dict[str, object]:
        return {"id": cid, "updated_at": "2026-11-02T10:09:00Z", "user": {"login": login}, "body": body}

    status = [
        comment(11, "linear[bot]", "[PROJ-1](https://linear.app/x) issue backlink"),
        comment(12, "coderabbitai[bot]", "<!-- This is an auto-generated comment: review in progress -->\nReviewing"),
        comment(13, "coderabbitai[bot]", "Rate limit exceeded. Please wait 5 minutes."),
    ]
    result, polls = _run(tmp_path, {"repos_o_r_issues_7_comments": [*BASE_COMMENTS, *status]}, 2, timeout=1)
    assert _events(result) == ["event: timeout"]
    assert polls >= 2, "the wait should have seen the bot comments before it timed out"

    # The Codex summary still wakes the watcher: its edit to "done" is the review-finished signal.
    finding = comment(16, "chatgpt-codex-connector[bot]", "<!-- codex-pull-request-review-summary -->\nDone.")
    result, _ = _run(tmp_path / "second", {"repos_o_r_issues_7_comments": [*BASE_COMMENTS, finding]}, 2)
    assert _events(result) == ["event: comment"]

    inline = [comment(17, "coderabbitai[bot]", "Rate limit handling is wrong here.")]
    result, _ = _run(tmp_path / "third", {"repos_o_r_pulls_7_comments": inline}, 2)
    assert _events(result) == ["event: comment"]


def ruleset(*contexts: str) -> list[dict[str, object]]:
    """The REST answer for the rules of a branch: other rule types, and one rule that requires these checks."""
    required = [{"context": context} for context in contexts]
    return [
        {"type": "pull_request", "parameters": {"required_approving_review_count": 1}},
        {"type": "required_status_checks", "parameters": {"required_status_checks": required}},
    ]


def test_a_check_that_a_ruleset_requires_with_no_run_yet_is_not_a_pass(tmp_path: Path) -> None:
    # Bug (agent run, 2026-12-03): the repository required its checks through a ruleset, so it had no branch
    # protection rule. The watcher saw one required run that had passed, and printed "checks-passed" and "ready"
    # before the second required check was created.
    rules = {"repos_o_r_rules_branches_main": ruleset("backend", "e2e")}
    base = {"graphql": pr(checks=[check("backend", "SUCCESS")], review="APPROVED", protected=None), **rules}
    started = pr(checks=[check("backend", "SUCCESS"), check("e2e", None)], review="APPROVED", protected=None)
    state = tmp_path / "state"
    # The first run has no record, so it reports what it found: the approval, and no check event.
    result, _ = _run(tmp_path, {}, change_at=999, base=base, state_dir=state)
    assert _events(result) == ["event: review-decision APPROVED"]

    result, polls = _run(tmp_path / "second", {"graphql": started}, change_at=2, base=base, timeout=1, state_dir=state)
    assert _events(result) == ["event: timeout"]
    assert polls >= 2, "the wait should have seen the new run before it timed out"

    done = pr(checks=[check("backend", "SUCCESS"), check("e2e", "SUCCESS")], review="APPROVED", protected=None)
    result, _ = _run(tmp_path / "third", {"graphql": done}, change_at=2, base=base, state_dir=state)
    assert _events(result) == ["event: ready", "event: checks-passed"]


def test_a_repository_whose_plan_has_no_rulesets_is_still_watched(tmp_path: Path) -> None:
    # Bug a careless fix makes: GitHub answers 403 for the rules of a private repository on a plan without
    # rulesets. Such a repository has no ruleset, so the watcher must go on with no ruleset checks, not exit.
    message = "gh: Upgrade to GitHub Pro or make this repository public to enable this feature. (HTTP 403)"
    after = {"graphql": pr(checks=[check("backend", "SUCCESS")])}
    result, _ = _run(tmp_path, after, change_at=2, fail=("repos_o_r_rules_branches_main", 99), fail_message=message)
    assert _events(result) == ["event: checks-passed"]


def test_a_read_that_fails_and_then_works_does_not_end_the_wait(tmp_path: Path) -> None:
    # Bug (agent runs, 5 retros to 2026-12-07): one GitHub request in a poll timed out, the watcher exited 1,
    # and the worker spent a turn to start it again, 6 times in one run. A single read worked each time.
    review = [{"id": 9, "state": "COMMENTED", "user": {"login": "someone"}}]
    for name, key in (("rest", "repos_o_r_pulls_7_comments"), ("graphql", "graphql")):
        result, _ = _run(tmp_path / name, {"repos_o_r_pulls_7_reviews": review}, change_at=3, fail=(key, 2))
        assert _events(result) == ["event: review"], f"a {name} read failed twice and then worked"
        assert "read failed" not in result.stderr


def test_a_failed_read_does_not_leave_part_of_its_answer_behind(tmp_path: Path) -> None:
    # Bug a careless fix makes: the activity read is four requests. A retry that keeps the output of the failed
    # attempt reads each earlier comment twice, or takes a half answer as the PR state.
    state = tmp_path / "state"
    _run(tmp_path, {}, change_at=999, timeout=1, state_dir=state, fail=("repos_o_r_issues_7_reactions", 2))
    recorded = (state / "o_r_7").read_text().splitlines()
    assert [line for line in recorded if line.startswith("comment ")] == ["comment 1 2026-11-02T10:00:00Z"]
