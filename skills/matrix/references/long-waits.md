# Long waits

The `matrix` router reads this file when a worker sends a hand-off note, and before it runs the proof of an `accepted` chain.

A session holds only the work that it waits for: an idle worker keeps a session, an outbox watch, and its MCP servers running, and each heartbeat for it has nothing to check.

A long wait is a production rollout, a proof window, or a dated check, after the last merge of a chain. The worker's side of the rule is the Long waits under /matrix section of the `neo` skill's `references/live-proof-and-waits.md`.

## Hand-off

1. While the worker is still open, run `python3 <skill dir>/scripts/handoff.py check <note>`. It refuses a note with a missing field or a time with no zone. Then read the note, because the script cannot judge its content. Check that a session with no other context can run the proof from it: the event, its earliest time, the full read-only command, the pass condition, and the first step on a fail. Send each gap back to the worker.
2. When the note is complete, tell the worker so. The worker then runs `handoff.py accept`, which writes `accepted`, `wake_at`, and `handoff` to its chain status file, and ends its turn. Run `python3 <skill dir>/scripts/handoff.py due <chain status folder>` and check that it lists the chain as `waiting` or `due`.
3. Close the worker's session: in a Rex terminal, `rex block close "<name>" -s <session ID>`; in the desktop app, archive it. Confirm by its name that no worker runs.
4. Write the chain, the note path, and `wake_at` in the plan file. Set one one-shot wake at `wake_at`, such as `CronCreate` with `recurring: false`.

The wake is a timer in your session, so it is lost when the session or the laptop stops. The `handoff.py due` run on every wake, in the Heartbeat section of `SKILL.md`, recovers it. The status line also shows the chain as overdue.

## Proof

At the `wake_at` of an `accepted` chain or later, read its hand-off note and run its command as written. Compare the output with the note's pass condition.

- **Pass:** tick the item, with the command and its output as `live` evidence. The [audit](close.md#audit) gives the tick a second reader.
- **The event has not happened yet:** change only the `Earliest` line of the note to the new time. Run `python3 <skill dir>/scripts/handoff.py accept <note> <chain status file>` again, set the next one-shot wake, and write the new time in the plan file.
- **Fail, or the command does not run as written:** do not fix it. Start a fresh worker for the chain, with its PR brief and the path of the note. That worker writes `running`.

Never change the command or the pass condition to get a pass. A note that is wrong is a fail.
