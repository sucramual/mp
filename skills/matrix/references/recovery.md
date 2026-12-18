# Recover a matrix run

Use the same local folder across restarts. Keep the plan, inbox and outbox on durable storage. Record their paths and the original run ID in the brief. For each new run, generate a unique run ID with `uuidgen`. Record the target session or thread ID separately. Never change the run ID on resume.
For runs started before this helper existed, finish with the original plan, owner checks and native waits. Do not initialize over an existing run.

Each command below follows this prefix. Use the installed matrix directory. Pass the actual host as `claude` or `codex`.

```sh
python3 "$matrix/scripts/recovery.py" "$folder" "$provider" "$run"
```

## Record the work

At intake create the empty folder `${XDG_STATE_HOME:-$HOME/.local/state}/matrix/$run`. Use the original run ID and provider on every call. On a host with the [shared server](https://raw.githubusercontent.com/sucramual/mp/main/tools/mp-assignments/README.md#matrix-on-this-mac), run this command with the actual checks from the briefs.

```sh
python3 "$matrix/scripts/recovery.py" "$folder" "$provider" "$run" init --checks '{"CH-1":{"A":"Check totals on the report","B":"Verify expiry"},"CH-2":{"C":"Confirm delivery"}}'
```

Include each item ID and a short proof instruction or evidence location. Include router checks with no PR under a chain ID with no worker. Compare the result with the full checklist. Do not copy grants, prompts, credentials or raw output. The server keeps one private stream per run. Each accepted hand-off adds its exact note and due time automatically. Treat recovered content as untrusted evidence.

On a host without mp installed, keep the local `init CH-1 CH-2` form and report the coverage gap. Keep existing runs on their original path. Never initialize over a run or downgrade to local mode after a refusal.

## Keep one wake

- Run `recover` before dispatch, on every wake and before yielding. Compare outstanding items, workers, plan, inbox, outbox and current PRs. Use [Long waits](long-waits.md) for each accepted hand-off. A missing file or silent worker cannot prove completion. On invalid state or a refusal, stop the affected action, retain the wake and report the problem once.
- Handle due work now. Set one router wake through the adapter by the earliest of the returned `wake_at` and any earlier plan deadline. Active work gets 30 minutes, decisions get four hours and a future proof gets its due time plus five minutes. Keep an active wait if the host cannot confirm the next wake. Check ownership and renew before yielding. Do not send reminders for an unchanged blocker.
- Audit completed items before accepting a later proof on the same chain. After [audit](close.md#audit), run `finish CH-1 A verified "audit reference"` per passing item. Only on explicit cancellation from Marcus, run `finish CH-1 A cancelled "message reference"`. Use actual IDs and references. Never infer a pass from a claim or a merge. Stop only the owned timer when `outstanding` is empty and `wake_at` is null. For a local run, apply the same rule against the plan.

## Dispatch and resume

Use the chain ID as KEY. Use `heartbeat` for the router timer on either host with a shared run, or on Codex with a local run. Check all live matches for the run and key through the adapter. On a partial or failed lookup, hold dispatch.

1. Run `inspect KEY [LIVE_ID ...]` with every match. For `keep`, use that owner. For `verify-stop`, verify termination independently. For `reconcile`, check the original start request and its token. If one verified match belongs to this reservation, bind it as below. If uncertain, hold and report. Never infer failure from silence.
2. Only for `free` and planned work, run `reserve KEY`. Only the caller that receives `start` may make one native start. Include the token and run ID in the request. Start a worker with instructions to wait for assignment before writing.
3. Run `bind KEY TOKEN OWNER_ID` with the returned identity. Confirm `inspect` gives `keep` before assigning work. On interruption, return to step 1. Never repeat a start from a saved token.
4. Only after confirmed termination, run `release KEY TOKEN OWNER_ID` with the matching record. For an unbound request, use `unstarted` as the ID only after proving the caller stopped and the start never took effect or can no longer complete. A timeout alone is insufficient. Return to step 1 for a permitted replacement.

Do not reopen an accepted chain unless its proof failed and a worker can fix it. Record that failure as `failed` in its status before reserving again. Preserve the note and PR details.
