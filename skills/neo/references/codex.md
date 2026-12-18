# Codex adapter

## Access

Run a Git push dry run against the intended remote and destination. Report missing access at intake. Check Chrome with the host's Chrome integration. Run login fixes in an interactive terminal and ask Marcus to complete sign-in. Recheck the login.
List commands and approvals in the brief. Use the host's existing permissions and approval prompts. Never translate a grant into a sandbox change or a permanent allow rule.

## Workers

Only the matrix router reserves and binds workers. Skip these steps in standalone neo.

The router must explicitly authorize the independent reviewer and tick audit in the brief. If the worker cannot delegate, have the router dispatch those read-only checks and return their results before the worker proceeds.

If Marcus cannot address a worker directly, park guarded changes. Name the blocked chain and request a user-accessible worker session. Never relay approval. Before transferring ownership, confirm the old worker has stopped and require direct approval in the new session.

Use `codex` for run recovery. Use `list_agents` to check existing owners. Reserve each chain before dispatch. Start a worker with `spawn_agent` and `fork_turns: "none"` for each available chain. Use the host default model unless Marcus specifies one. Use a unique task name such as `chain_2`. Bind the returned agent ID to the reservation. Confirm it with `list_agents`. Queue excess chains and reserve capacity for the required independent review.

Pass the absolute worktree, branch, scratch directory, router address, adapter and brief paths. Agents share the filesystem. Have the worker verify its checkout and branch before writing. Tell it to run neo there and send the close draft to the router.
After a close draft or accepted hand-off, let the worker finish. Verify it stopped with `list_agents`. Never interrupt a write to free a slot.

## Messages

Use `send_message` with the agent ID or canonical task path. Include the router's canonical path in each brief. Use `followup_task` to resume a stopped owner with pending work. Check the inbox and outbox on each wake and before resuming. A worker returning a decision to the router must save its next step first.

## Waits

Keep the turn active unless the router verifies the scheduled wake below. A shell process alone cannot resume a finished turn.

- Router. Call `wait_agent` with a timeout no later than the next heartbeat or dated proof. Recompute the remaining time after each message or timeout. Split long waits at the tool limit. Run the shared heartbeat checks on wake. When only a dated proof remains, wait until its wake time even if no workers remain, using the host sleep tool.
- Worker. Start `bash <review-pr skill dir>/scripts/watch-pr.sh --timeout 900 <owner>/<repo> <pr>` with `exec_command` and a short yield for each open PR. Set `TMPDIR` to the worker’s scratch directory and `WATCH_PR_STATE_DIR` to a stable subdirectory there across watcher calls. Keep each returned session ID. Poll with `write_stdin` and empty input, rotating among active sessions. Check the outbox between polls. Bound each poll by the next deadline. Handle immediate exits too. On timeout or lost session read the PR again before restarting. Recheck the head and reviews even on the first watch, because it treats existing comments as seen. For other external checks run the bounded wait command the same way.
- On hand-off or close, stop only the waits you started. A worker waiting for hand-off confirmation keeps checking its messages. After a close draft or acceptance, return to the router. Never rely on a worker process to wake the router.

### Scheduled router wake

For Matrix runs with scheduled follow-ups, maintain one recurring local Codex app heartbeat in this thread. Use the returned `wake_at` and any earlier plan deadline. Otherwise stay active as above. Never end a turn while workers or other waits require active polling.

1. Follow matrix run recovery with key `heartbeat`. Check existing automations by run ID and token before creation. For `start` only, use `automation_update` with `mode=create`, `kind=heartbeat`, `destination=thread` and `status=ACTIVE`. Include the run ID, token, durable plan path and stop condition. Ask the router to recover all chains and check fresh evidence. Never put a proof command or a merge instruction in the prompt.
2. Bind the returned automation ID. Reuse this one timer for the earliest outstanding wake. View it by ID and verify the run, token, target thread, active status and schedule against the request. Confirm a future occurrence in time for the wait. A creation receipt or `COUNT=1` alone is insufficient. If verification fails, keep waiting actively.
3. On each wake, recover before acting. Use the shared proof claim even after duplicate notifications. Recheck whether the timer paused or fired. Update the verified timer for remaining waits. Only when every check passed audit or Marcus explicitly cancelled it, delete that recorded ID after matching the run, token and thread again. Confirm deletion before releasing it. If ownership is unclear, leave it alone and report the gap.

## Status

Use the unique run ID for the chain status folder. Keep the thread ID for heartbeat verification. Read the chain files and agent states on wake. Report changed states, links and pending decisions in chat. Ask an idle owner for its last result before treating it as stalled. After an interruption reconcile the files, owners and live PRs before restarting waits.
