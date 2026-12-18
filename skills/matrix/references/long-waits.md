# Long waits

The `matrix` router reads this file when a worker sends a hand-off note, and before it runs the proof of an `accepted` chain.

A session holds only the work that it waits for: an idle worker keeps a session, an outbox watch, and its MCP servers running, and each heartbeat for it has nothing to check.

A long wait is a production rollout, a proof window, or a dated check, after the last merge of a chain. The worker's side of the rule is the Long waits under /matrix section of the `neo` skill's `references/live-proof-and-waits.md`.

## Hand-off

1. Read the note while the worker is still open. No script checks its content. Check that a session with no other context can run the proof from it: the event, its earliest time, the full read-only command, what the command runs with, the pass condition, and the first step on a fail. `Earliest` is the first time at which the command can give a final answer. It is often later than the end of the proof window, because data lands late, so ask the worker how it measured the delay. A note with no measured delay says `delay not measured` under Traps. In the router session, test read access to the same target with the named tool. Record that small read in the plan. Keep the proof for its due time. Confirm the router wake before releasing the worker. Send each gap back to the worker. You may add a line under Traps yourself, and nothing else.
2. When the note is complete, tell the worker so. The worker then runs `handoff.py accept`, which writes `accepted`, `wake_at`, and `handoff` to its chain status file, and ends its turn. Run `python3 <skill dir>/scripts/handoff.py due <chain status folder>` and check that it lists the chain as `waiting` or `due`, with a `wake_at` that equals the `Earliest` time of the note.
3. Retire the worker through the adapter. Confirm that it stopped.
4. Write the chain, the note path, and `wake_at` in the plan file. Update the [one router wake](recovery.md#keep-one-wake) to cover this proof. In one run the proof ran 9 seconds after the event, so an event that was a few seconds late would have read as missing. `due` still decides from `wake_at`.

On every wake, [recover](recovery.md) all waits. The helper uses the same validation as `handoff.py due`. The status line also shows the chain as overdue.

## Proof

For a recovered `due` verdict, repeat the [target read](intake.md#logins) in this session. Use the [recovery prefix](recovery.md) with the actual chain ID.

- On success, run `take CH-1 --access ok`. For a local run without a stream, omit the access flag only after the same read passes.
- On failure, use `take CH-1 --access signin` for an interactive login, `denied` for a missing grant or `outage` for unavailable service or tooling. Leave the check open. Ask Marcus only when `notify` is true. Keep one wake and recheck access then. If the proof itself loses access, record the failure the same way.
- For `reconcile`, check the prior attempt and its evidence. Only after confirming it stopped without a result, add `--resume TOKEN` to the successful take command. On refusal, stop that action and report the problem. A duplicate wake never justifies a repeat.

Only for `read`, use the returned note bytes as text. Do not reopen the path. Check that its command only reads. When it can change state, do not run it, and tell Marcus. Otherwise run it as written, and compare the output with the note's pass condition.

- **Pass:** tick the item, with the command and its output as `live` evidence. Then write the state `merged` with the note `proof passed` to the chain status file, and keep its `id`, `pr`, and `url`. `due` lists only an `accepted` chain, so this stops a second run of the proof: in one run the chain stayed `accepted`, and `due` listed it again. The [audit](close.md#audit) gives the tick a second reader, and [Close](../SKILL.md#close) writes `closed`.
- **The event has not happened yet:** if the note is missing, use the returned text to restore it under `handoff/` in the run folder. Change only the `Earliest` line to the new time. Run `python3 <skill dir>/scripts/handoff.py accept <note> <chain status file> --wake-at <new time>`, update the router wake, and write the new time in the plan file. When Traps says `delay not measured` and the command shows no data, use this outcome one time, with a new time 15 minutes later, before you call the result a fail.
- **Fail after confirming access.** do not fix it. Record `failed` and follow [Run recovery](recovery.md) to start a fresh worker for the chain, with its PR brief and the path of the note. That worker writes `running`.
- **Fail that a worker cannot fix,** such as a pass condition that the data cannot meet, or a choice to close with an item unproven: start no worker. Write `needs_you` to the chain status file, and put the output and your default in the [decision queue](../SKILL.md#decision-queue).

Never change the command or the pass condition to get a pass. A note that is wrong is a fail. After `accept`, change only the `Earliest` line of a note, and run `accept` again at once: each other edit makes the chain `invalid`. Write a new trap in the plan file, not in the note.

A read before `wake_at` is allowed, for example when Marcus asks for one. It is never the proof: tick nothing from it, and say that it is not the final read.
