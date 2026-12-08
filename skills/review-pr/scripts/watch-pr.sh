#!/bin/bash
# watch-pr.sh [--timeout SECONDS] OWNER/REPO PR — the one wait for an open PR, for a local agent.
#
# Polls the PR every 30 seconds (WATCH_PR_POLL_SECONDS) and exits 0 on the first change that needs the
# agent. It prints one `event: <kind> [detail]` line for each change it saw in that poll:
#   check-finished fail <name>        a required check failed on the current head
#   checks-passed                     every required check on the current head has passed
#   review-decision APPROVED|CHANGES_REQUESTED
#   comment | review | reaction       a new or edited comment, a review, or a reaction
#   head <sha>                        the head moved
#   conflict | ready | merged | closed
#   timeout                           --timeout SECONDS passed with no change
# A passing check does not end the wait while another required check still runs: the worker has nothing to
# do until the last one passes. A failure ends it at once.
# "ready" means open, approved or no review required, every required check passed, and mergeable.
# A mergeable UNKNOWN read, which GitHub gives while it recomputes after the base moves, counts as no
# change: the watcher keeps the last known mergeable and ready values until GitHub decides.
#
# A required context that has no run yet counts as pending, so checks-passed and ready wait for every context
# that the base branch requires, not only for the runs that exist so far. The required contexts come from the
# branch protection rule and from the rulesets of the base branch, which the watcher reads once at its start.
#
# It ignores comments from the bots in IGNORED_AUTHORS, whose status comments never need action, CodeRabbit
# status issue comments (progress, rate limit, walkthrough; its findings arrive as reviews or inline comments,
# which still wake it), the agent's own comments, reviews, and reactions (the `gh` login), and the "eyes" reaction that a reviewer adds when it starts. Edits count, because the Codex reviewer reports "done" by editing its summary comment.
#
# It records the last PR state that it read in WATCH_PR_STATE_DIR. The next run compares with that record,
# so a check, approval, comment, or review that arrived between two runs ends the next run at once, and a
# state that the last run already reported, such as a parked ready PR, does not. The head compares with
# the start of each run, so the agent's own push does not wake it. With no record, the first read reports
# the PR conditions that it finds, and takes the current comments, reviews, and reactions as seen.
#
# A read that fails runs again up to 3 times, after 5, 10, and 20 seconds (WATCH_PR_RETRY_SECONDS sets the
# first wait), because one GitHub request in a long wait often times out. A read that still fails exits 1, so
# the agent reads again and stops on the failure. The script lives in a file because Claude Code's worktree
# guard refuses an inline loop in a worktree-isolated agent.
set -uo pipefail

usage() {
  echo "usage: watch-pr.sh [--timeout SECONDS] OWNER/REPO PR" >&2
  exit 2
}
# Options may come before or after OWNER/REPO PR.
timeout=""
positional=()
while [ $# -gt 0 ]; do
  case $1 in
    --timeout)
      [ $# -ge 2 ] || usage
      timeout=$2
      shift 2
      ;;
    -*) usage ;;
    *)
      positional+=("$1")
      shift
      ;;
  esac
done
[ ${#positional[@]} -eq 2 ] || usage
case $timeout in '' | *[!0-9]*) [ -z "$timeout" ] || usage ;; esac
repo=${positional[0]}
pr=${positional[1]}

# REST logins keep the [bot] suffix. github-actions[bot] posts the bundle-size report and review triggers.
IGNORED_AUTHORS='"nx-cloud[bot]", "github-actions[bot]", "linear[bot]"'
# Review bots whose status issue comments never need action. The body decides, so a finding still wakes.
# The Codex summary comment is not filtered: its edit to "done" is how the watcher sees the review finish.
STATUS_COMMENT='(.user.login == "coderabbitai[bot]" and ((.body // "") | test("auto-generated comment|rate limit"; "i")))'

state_dir=${WATCH_PR_STATE_DIR:-${TMPDIR:-/tmp}/watch-pr}
state_file="$state_dir/$(printf '%s' "$repo" | tr '/' '_')_$pr"

QUERY='query($owner: String!, $name: String!, $pr: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $pr) {
      state mergeable reviewDecision headRefOid
      baseRef { branchProtectionRule { requiredStatusCheckContexts } }
      commits(last: 1) { nodes { commit { statusCheckRollup { contexts(first: 100) { nodes {
        __typename
        ... on CheckRun { name status conclusion isRequired(pullRequestNumber: $pr) }
        ... on StatusContext { context state isRequired(pullRequestNumber: $pr) }
      } } } } } }
    }
  }
}'

# One line for each field, then one `check <head> <bucket> <name>` line for each required check.
# conditions() sets $ruleset, the list from ruleset_contexts().
CONDITIONS_JQ='.data.repository.pullRequest as $p
| [ $p.commits.nodes[0].commit.statusCheckRollup.contexts.nodes[]? | select(.isRequired)
    | { name: (.name // .context),
        bucket: (if .__typename == "CheckRun" then
                   (if .status != "COMPLETED" then "pending"
                    elif (.conclusion | IN("SUCCESS", "NEUTRAL", "SKIPPED")) then "pass" else "fail" end)
                 elif .state == "SUCCESS" then "pass"
                 elif (.state | IN("PENDING", "EXPECTED")) then "pending" else "fail" end) } ] as $seen
| [ $p.commits.nodes[0].commit.statusCheckRollup.contexts.nodes[]? | (.name // .context) ] as $names
| [ (($p.baseRef.branchProtectionRule.requiredStatusCheckContexts // []) + $ruleset | unique)[]
    | select(. as $n | $names | index($n) | not)
    | { name: ., bucket: "pending" } ] as $missing
| ($seen + $missing) as $checks
| "state \($p.state)",
  "mergeable \($p.mergeable)",
  "review \($p.reviewDecision // "NONE")",
  "head \($p.headRefOid)",
  "ready \(if $p.state == "OPEN" and (($p.reviewDecision // "APPROVED") == "APPROVED")
               and all($checks[]; .bucket == "pass")
             then (if $p.mergeable == "MERGEABLE" then "yes" elif $p.mergeable == "UNKNOWN" then "unknown" else "no" end)
             else "no" end)",
  ($checks[] | "check \($p.headRefOid) \(.bucket) \(.name)")'

# Runs a read, and runs it again after a failure, up to 4 times. Prints the output of the successful run only,
# so a read of several requests that fails part way leaves no half answer.
retry() {
  local attempt out wait=${WATCH_PR_RETRY_SECONDS:-5}
  for attempt in 1 2 3 4; do
    if out=$("$@"); then
      printf '%s\n' "$out"
      return 0
    fi
    [ "$attempt" -lt 4 ] && sleep "$wait"
    wait=$((wait * 2))
  done
  return 1
}

# Prints a JSON list of the check contexts that the rulesets of the base branch require. Branch protection
# does not list them, and the rollup lists only the runs that exist.
ruleset_contexts() {
  local base out
  base=$(gh api "repos/$repo/pulls/$pr" --jq .base.ref) || return 1
  if out=$(gh api "repos/$repo/rules/branches/$base" \
    --jq '[.[] | select(.type == "required_status_checks") | .parameters.required_status_checks[].context] | @json' 2>&1); then
    printf '%s\n' "$out"
  elif printf '%s' "$out" | grep -q 'to enable this feature'; then
    # A private repository on a plan without rulesets answers 403. It has no ruleset.
    echo '[]'
  else
    printf '%s\n' "$out" >&2
    return 1
  fi
}

conditions() {
  gh api graphql -f query="$QUERY" -F owner="${repo%%/*}" -F name="${repo#*/}" -F pr="$pr" \
    --jq "$ruleset_contexts as \$ruleset | $CONDITIONS_JQ"
}

activity() {
  local people="select(.user.login | IN($IGNORED_AUTHORS, \"$me\") | not)"
  gh api --paginate "repos/$repo/issues/$pr/comments?per_page=100" \
    --jq ".[] | $people | select($STATUS_COMMENT | not) | \"comment \(.id) \(.updated_at)\"" &&
    gh api --paginate "repos/$repo/pulls/$pr/comments?per_page=100" \
      --jq ".[] | $people | \"comment \(.id) \(.updated_at)\"" &&
    gh api --paginate "repos/$repo/pulls/$pr/reviews?per_page=100" --jq ".[] | $people | \"review \(.id) \(.state)\"" &&
    gh api --paginate "repos/$repo/issues/$pr/reactions?per_page=100" \
      --jq ".[] | $people | select(.content != \"eyes\") | \"reaction \(.id)\""
}

field() { printf '%s\n' "$1" | sed -n "s/^$2 //p" | head -n 1; }

# Prints the PR state $2 with an undecided mergeable UNKNOWN replaced by the last known values in $1.
settle() {
  local before=$1 now=$2 mergeable ready
  if [ "$(field "$now" mergeable)" != UNKNOWN ]; then
    printf '%s\n' "$now"
    return
  fi
  mergeable=$(field "$before" mergeable)
  ready=$(field "$now" ready)
  if [ "$ready" = unknown ]; then
    ready=$(field "$before" ready)
  fi
  printf '%s\n' "$now" | sed -e "s/^mergeable .*/mergeable ${mergeable:-UNKNOWN}/" -e "s/^ready .*/ready ${ready:-no}/"
}

# Prints an event line for each change in the PR state from $1 (before) to $2 (now).
condition_events() {
  local before=$1 now=$2 state review
  state=$(field "$now" state)
  if [ "$state" != "$(field "$before" state)" ]; then
    case $state in
      MERGED) echo "event: merged" ;;
      CLOSED) echo "event: closed" ;;
    esac
  fi
  if [ "$(field "$now" mergeable)" = CONFLICTING ] && [ "$(field "$before" mergeable)" != CONFLICTING ]; then
    echo "event: conflict"
  fi
  review=$(field "$now" review)
  if [ "$review" != "$(field "$before" review)" ]; then
    case $review in
      APPROVED | CHANGES_REQUESTED) echo "event: review-decision $review" ;;
    esac
  fi
  if [ "$(field "$now" ready)" = yes ] && [ "$(field "$before" ready)" != yes ]; then
    echo "event: ready"
  fi
  printf '%s\n' "$now" | grep -E '^check [^ ]+ fail ' | grep -Fxv -f <(printf '%s\n' "$before") |
    sed -E 's/^check [^ ]+ fail (.*)$/event: check-finished fail \1/'
  if [ "$(checks "$now")" = passed ] &&
    { [ "$(checks "$before")" != passed ] || [ "$(field "$now" head)" != "$(field "$before" head)" ]; }; then
    echo "event: checks-passed"
  fi
}

# Prints "passed" when the PR state $1 has required checks on its head and every one passed.
checks() {
  local head lines
  head=$(field "$1" head)
  lines=$(printf '%s\n' "$1" | grep -E "^check $head " || true)
  if [ -n "$lines" ] && ! printf '%s\n' "$lines" | grep -qvE "^check $head pass "; then
    echo passed
  fi
}

# Prints an event line for each kind of new or edited item from $1 (start) to $2 (now).
activity_events() {
  printf '%s\n' "$2" | grep -v '^$' | grep -Fxv -f <(printf '%s\n' "$1") | cut -d ' ' -f 1 | sort -u |
    sed 's/^/event: /'
}

record() {
  mkdir -p "$state_dir" && printf '%s\n' "$1" >"$state_file.tmp" && mv "$state_file.tmp" "$state_file"
}

read_failed() {
  echo "read failed" >&2
  exit 1
}

me=$(retry gh api user --jq .login) || read_failed
ruleset_contexts=$(retry ruleset_contexts) || read_failed
before=$(cat "$state_file" 2>/dev/null || true)
now=$(retry conditions) || read_failed
now=$(settle "$before" "$now")
activity_now=$(retry activity) || read_failed
start_head=$(field "$now" head)
activity_before=$(printf '%s\n' "$before" | grep -E '^(comment|review|reaction) ' || true)
if [ -z "$before" ]; then
  activity_before=$activity_now
fi

events=$(
  condition_events "$before" "$now"
  activity_events "$activity_before" "$activity_now"
)
record "$now
$activity_now" || { echo "state write failed" >&2; exit 1; }
if [ -n "$events" ]; then
  printf '%s\n' "$events"
  exit 0
fi

deadline=""
[ -n "$timeout" ] && deadline=$(($(date +%s) + timeout))
while sleep "${WATCH_PR_POLL_SECONDS:-30}"; do
  before=$now
  activity_before=$activity_now
  now=$(retry conditions) || read_failed
  now=$(settle "$before" "$now")
  activity_now=$(retry activity) || read_failed
  events=$(
    condition_events "$before" "$now"
    activity_events "$activity_before" "$activity_now"
    head=$(field "$now" head)
    [ "$head" != "$start_head" ] && echo "event: head $head"
  )
    record "$now
$activity_now" || { echo "state write failed" >&2; exit 1; }
  if [ -n "$events" ]; then
    printf '%s\n' "$events"
    exit 0
  fi
  if [ -n "$deadline" ] && [ "$(date +%s)" -ge "$deadline" ]; then
    echo "event: timeout"
    exit 0
  fi
done
