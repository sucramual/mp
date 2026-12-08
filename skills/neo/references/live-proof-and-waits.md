# Live proof and waits

Rules from run retros. Each line names the retro finding that it came from.

## Live proof

- When a PR adds something that a live system reads or admits, such as a Signadot plugin, a log-based metric, or a pod spec, prove one live creation or one matching live entry on the target before merge. When that is impossible, put it in the PR brief as a post-merge check and run that check first after the merge. A schema or spec check does not prove admission. (Retro 2026-11-05, finding 1: four fix PRs.)

## Waits

- To wait for an external state, such as a Spacelift run or a deploy, use a background wait script or Monitor with an until-loop. Never use `sleep N; cmd`: the harness blocks it. (Retro 2026-11-05, finding 13.)
- To wait for a ChatOps result, such as a preview build, wait for the bot's reply that names your head SHA. Do not wait for the newest workflow run of the comment event: the bot's own comments start skipped runs, and a skipped run can match first. (Retro 2026-11-20, finding 5: a result was read 49 minutes late.)
- Close a throwaway PR only after every check that reads it or its preview has passed, including checks that Marcus or another worker runs. Closing it starts the cleanup that deletes the preview. (Retro 2026-11-20, finding 3.)

## Long waits under /matrix

A session holds only the work that it waits for. When your next step depends on an event that you cannot make happen, hand off the wait to `/matrix` and end. (Run of 2026-12-07: two workers stayed open about 57 hours each after their last merge, for one read-only query.)

Classify a wait by its kind, not by its length:

- **Short wait: stay in the session.** CI, review, the merge queue, a dependency PR, a park, a guarded change, and each other wait on Marcus. Marcus answers in your session, and you act on the result at once.
- **Long wait: hand off.** A production rollout, a proof window, or a dated check, when every PR of your chain has merged and nothing else in the chain can start.

This rule applies only when `/matrix` started you, because `/matrix` holds the wake. In a standalone run, keep the one-shot wake that the Turn end section of `SKILL.md` gives.

To hand off a long wait:

1. Run each check that can pass now, and tick those items as Close step 4 says.
2. Do Close steps 1 and 2 for your own sessions. End each open `agent-trace` span, and open no span for the long wait.
3. Write the hand-off note to the path that the PR brief names, in the format below. A new session with no other context must be able to run the proof from it.
4. Stop your heartbeat, each PR watcher, and each interim check that you scheduled: a read before `Earliest` proves nothing. Keep the outbox watch until step 6, so an answer from `/matrix` still wakes you.
5. Send `/matrix` the path of the note and your close draft for the items that you ticked.
6. When `/matrix` confirms the note, run `python3 <matrix skill dir>/scripts/handoff.py accept <note> <chain status file> --wake-at <the Earliest time of the note> --note "<few words>"`. It writes the state `accepted` with `wake_at` and `handoff`, and it refuses a time with no zone. Never write `accepted` by hand. This is your last write, and it ends the outbox watch with `event: chain-accepted`. Never start the watch again after that event.
7. End the turn and start no wait. `/matrix` closes your session.

Never run `accept` before `/matrix` confirms the note: no worker is open after that write, so a note with a gap can no longer be fixed by the session that knows the answer.

### Hand-off note

```markdown
# Hand-off: <work ID> <chain ID>

## Event
- Waits for: <the event, and what starts it>
- Earliest: <UTC ISO time at which the command can first give a final answer>
- Command: <the exact read-only command or query>
- Runs with: <the tool, the login, and the project or dataset that the command needs>
- Pass when: <the condition on its output>
- On fail: <what the next worker does first>

## Items
- <item ID> | red: <link> | evidence so far: <link>, `live` or `unit only` | ticked, or open until the event

## PRs
- #<number> | reviewed <SHA> | merged <SHA> | rollout: <the rollout that contains it, as a link or ID>

## Traps
- <each trap that you found, such as a table that fills late or a filter that the query needs>
```

- Give the command in full, with each ID and time bound filled in. `/matrix` runs it as written. Put it on the `Command:` line, or in a code block under that line.
- `Earliest` is the first time at which the command can give a final answer, not the end of the proof window. Data often lands late: a row for a long run exists only when that run ends. Add the longest such delay that the baseline shows, and say in Traps how you measured it. When no baseline exists, write `delay not measured` in Traps. A read before that time can pass falsely.
- Give `Earliest` as a UTC ISO time with its zone, such as `2026-12-09T08:45:00Z`, and pass the same time to `--wake-at`.
- In `Runs with`, name what `/matrix` needs to run the command, such as a connector tool and its project ID. Test the command with that tool before you write the note.
- Write only a read-only command. A check that changes state stays with a worker.
- Put no secret in the note.
