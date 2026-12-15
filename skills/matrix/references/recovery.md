# Recover a matrix run

Use the same local folder across restarts. Keep the plan, inbox and outbox on durable storage. Record their paths and the original run ID in the brief. For each new run, generate a unique run ID with `uuidgen`. Record the target session or thread ID separately. Never change the run ID on resume.
For runs started before this helper existed, finish with the original plan, owner checks and native waits. Do not initialize over an existing run.

Each command below follows this prefix. Use the installed matrix directory. Pass the actual host as `claude` or `codex`.

```sh
python3 "$matrix/scripts/recovery.py" "$folder" "$provider" "$run"
```

- Before first dispatch, create the empty status folder `${XDG_STATE_HOME:-$HOME/.local/state}/matrix/$run`. Run `init CH-1 CH-2` with the actual chain IDs. This creates `.run` beside the status files.
- On every wake and before any resumed work, run `recover`. Compare the result with the plan, inbox, outbox, live workers and current PRs. Restore each missing wait through the adapter. Use [Long waits](long-waits.md) for `waiting` and `due`. Report `invalid` with its problem. Leave closed chains closed. A missing status (`pending`) alone never proves a worker stopped.
- On a refusal, stop the affected action and report the error. Never initialize again to repair missing state. Keep one router in charge. No result grants permission or proves a merge or a check.

## Dispatch and resume

Use the chain ID as KEY. For a Codex router timer only, use `heartbeat`. Check all live matches for the run and key through the adapter. On a partial or failed lookup, hold dispatch.

1. Run `inspect KEY [LIVE_ID ...]` with every match. For `keep`, use that owner. For `verify-stop`, verify termination independently. For `reconcile`, check the original start request and its token. If one verified match belongs to this reservation, bind it as below. If uncertain, hold and report. Never infer failure from silence.
2. Only for `free` and planned work, run `reserve KEY`. Only the caller that receives `start` may make one native start. Include the token and run ID in the request. Start a worker with instructions to wait for assignment before writing.
3. Run `bind KEY TOKEN OWNER_ID` with the returned identity. Confirm `inspect` gives `keep` before assigning work. On interruption, return to step 1. Never repeat a start from a saved token.
4. Only after confirmed termination, run `release KEY TOKEN OWNER_ID` with the matching record. For an unbound request, use `unstarted` as the ID only after proving the caller stopped and the start never took effect or can no longer complete. A timeout alone is insufficient. Return to step 1 for a permitted replacement.

Do not reopen an accepted chain unless its proof failed and a worker can fix it. Record that failure as `failed` in its status before reserving again. Preserve the note and PR details.
