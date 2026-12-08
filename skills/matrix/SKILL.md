---
name: matrix
description: Routes one goal to several /neo workers. Splits it into the smallest shippable PRs with a PR brief each, runs a fresh review gate with LLM or TypeSafe triage, and brings Marcus a batched decision queue. Never writes code. Use for "/matrix", "matrix this goal", or "split this goal across neo workers". Not for one ticket that one worker can finish (neo).
---

# matrix

Take one goal to merged PRs through `/neo` workers. You are the router. You never write code. Marcus is present at intake and at each decision batch.

## Intake

Send Marcus one message:

- **Goal.** Restate the goal. Give each requirement a pass/fail check, and name the coverage boundary of each check: what its proof covers and what it does not. State what is out of scope. The router in the spike read the goal literally and dropped a case the team needed, so ask about each case that the goal text does not name. When a ticket has no Done when list in the item format of the [vocabulary](https://raw.githubusercontent.com/sucramual/mp/main/skills/neo-vocabulary.md), include a rewrite in that format for Marcus's OK, as [intake](references/intake.md#ticket) says. When the goal spans several tickets, put each item in the ticket whose outcome it proves. When a proof needs a live event or data from a future window, name its earliest date and what starts the event. Check both in the trace history. Offer Marcus a variant that can close sooner, because a proof that waits on a future event holds the ticket open for days.
- **Split.** The PR plan from [Split](#split), with each PR's dependencies and its worker.
- **Triage.** Name the triage method that the [Review gate](#review-gate) will use: LLM, or TypeSafe when Marcus passed `--triage typesafe` and `TYPESAFE_API_KEY` is set. Name it again only if it changes during the run.
- **Decisions.** The first decision batch from [Decision queue](#decision-queue).
- **Access.** Do the Dependencies, Access, and Merge rules steps of the `neo` intake once here, for every repository and login that the plan needs. Set the `auth-helper` horizon to the whole plan, including the checks after the last merge. Stop on each login that is not `ok`, and handle it as [Logins](references/intake.md#logins) says. List the mutating acceptance commands and the read-only live commands for scoped allow rules, as [Allow rules](references/intake.md#allow-rules) says. If `~/.claude/work-matrix.md` exists, read it and follow it. Name each missing item. Do not start a worker until Marcus fixes it.
- **Grants.** Ask once for each authority that the plan needs, because each later ask waits for Marcus.
  - Merges: ask only in a repository whose employer overlay merge rule accepts a written grant. Map each PR's files to that rule first, then ask once for each PR it lets a grant cover, Spacelift PRs and in-chain fix PRs included, as [Intake grants](references/grants.md#intake-grants) says. Write his answer word for word in the plan file.
  - Sign-offs: name each person outside the run whose agreement a PR needs, and where the link to that agreement goes.
  - Messages: list each message to a person outside the run that the plan needs, with its text. Ask Marcus to send it, to let you send it, or to drop it.
- **Earlier findings.** When the goal comes from earlier findings, such as a spike, read them into the plan file: the baseline runs by run ID, the methods that prove a change, the known traps, the dropped ideas, and the open decisions with their owners. Put each part that the results do not give in this message as a question.

Then start the workers. Do not come back to Marcus except with a decision batch or the close.

## Split

Read the code that the goal touches before you split. A split from the goal text alone missed cross-file tests in the spikes.

- Split into the smallest shippable PRs. A shippable PR merges alone, leaves main working, and has its own check. In a repository with a size gate, such as `yarn pr:size`, that gate is the upper bound.
- Give each file one owner. When a test reads a file, the owner of that file owns the test too.
- Group PRs into chains. A chain is a sequence of PRs where each one builds on the one before, or small PRs in one area. One `/neo` owns one chain. Give each chain an ID, such as `CH-2`. The [vocabulary](https://raw.githubusercontent.com/sucramual/mp/main/skills/neo-vocabulary.md) defines these terms.
- A ticket is optional. One ticket can have several PRs. A PR with no ticket still has a PR brief.

## PR briefs

A PR brief is everything one `/neo` worker needs to build one PR. Write one PR brief for each PR. Keep all PR briefs and the decision queue in one plan file in the session scratch directory. This file is the one record of the run: rewrite a section when a decision changes it. It names Done when items by ID and keeps no copy of their text, which lives in the ticket. A goal with no ticket keeps its Done when list here.

Each PR brief has:

- **Checks.** The Done when items that this chain owns, word for word with their IDs, and the PR in the chain that completes each one. Then the PR checks this PR must pass, and how to prove each one: the test, or the run and the method that make the check work. When a check compares with an earlier run, cite that run by ID, not as a copied number. Add any known trap. The worker writes each test first and sees it fail before it changes the code. It adds that failing run to the item as its `red:` field. Workers skipped this until a spike brief stated it.
- **Files.** The files this PR owns. The worker reports any other file it must change as a contract change. It does not change it silently.
- **Dependencies.** The PRs or merged code that this PR needs first, and the base branch.
- **Grants.** Marcus's merge grant for this PR, word for word, when he gave one.
- **Owner's decisions.** Every decision that Marcus or the code already settled, with its reason. The review gate reads this. A thin PR brief made the gate report settled decisions as bugs.
- **Siblings.** The other PRs that touch nearby files, and what each one changes.
- **Chain and ticket.** The chain ID, the worker that owns the chain, and each ticket that its items belong to, with a line `Part of <ID>` for each that the PR body must carry. The work ID: the ticket ID. A chain with no ticket, or with items that span several tickets, uses an ID unique to the run, `<YYYY-MM-DD>-<short slug>.<chain ID>`, such as `2026-12-02-docs-cap.CH-1`: a bare chain ID merged one run's trace with every earlier run that used it. Also the router inbox, `<plan file folder>/inbox/<chain ID>.md`, and the router outbox, `<plan file folder>/outbox/<chain ID>.md`. Create both empty. Also your own name for `SendMessage`, as the first line of `ListAgents` prints it with its `[ref]`: in two runs, workers sent to your session ID, which no session can reach. Also the chain status file, `${XDG_STATE_HOME:-$HOME/.local/state}/matrix/<your session ID>/<chain ID>.json`, with both IDs filled in. Also the hand-off note path, `handoff/<chain ID>.md` in the folder of the chain status file, which the worker writes only for a long wait. A reboot can clear the plan file folder, and a missing note makes the chain `invalid`. Tell the worker to read its outbox on every wake, act on each new entry, and mark each entry that it acted on. In one run, every router message to the workers failed for hours while the laptop that hosts the desktop app was offline, and one worker did not start its next PR until the laptop reconnected.

## Workers

- One PR has exactly one `/neo` for its whole life. One `/neo` can own several PRs in its chain.
- A `/neo` never starts another `/neo`. Only you start workers.
- Start each `/neo` in its own session, with its own worktree: in the Claude desktop app, one session for each chain; in a terminal, a separate `claude` session. In a Rex terminal (`$REX_BLOCK` is set), put the workers in one Rex session for the run, so Marcus can see each one and answer its prompts, and your own session stays clear. Create it once with `rex new "matrix-<ticket ID>" --json`, and save its `session_id`. Start each worker in its own tab there: `rex run -s <session ID> --label "<name>" --focus=false --keep-open -c "<repo dir>" --json -- claude --model opus -n "<name>" "<brief>"`. Start every worker on the Opus model, which is the default for `/neo` (Marcus, 2026-12-03): pass `--model opus` in a terminal, and choose Opus for the session in the desktop app. Use another model only when Marcus names it for the run. The name is `<ticket ID>.<chain ID>`, such as `ABC-123.CH-2`. For a goal with no ticket, use `<YYYY-MM-DD>-<short slug>` in place of the ticket ID in both names, so the worker's name is the work ID. Message a worker with `SendMessage` by its name. After each start, confirm the worker by its name with `ListAgents`, or with `pgrep -f -- "-n <name>"`. A failed `rex capture` does not prove a failed start: in one run it said `block target not found` while the worker ran, and three workers then wrote in one worktree. Never start a second worker for a chain until that check shows none. Save the block ID from `--json` only to read a stuck worker's screen with `rex capture -b <block ID> --trim`. Do not start a worker as a teammate or background agent of your own session. Its background-task notices then reach your session, not the worker, so its waits never wake it: in one run this cost about 3.5 hours. When the harness offers no other way, forward each worker's `<task-notification>` to that worker with `SendMessage`. Brief it: "Run /neo with the PR brief at `<path>`. It owns `<PR list>`." Marcus watches only your session from his phone, so do not turn on Remote Control for workers by default. On each heartbeat, read the last events (`list_events`) of a worker that is running but made no progress since the last wake. When its last tool call has no result, tell Marcus that the worker may wait on a permission prompt, and name the call. When he asks, turn on Remote Control for that worker only, with `set_remote_control`, its session ID, and `enabled: true`, because only that session accepts his answer. If the call fails or returns `unavailable`, tell him to open the session on the laptop: while the laptop is offline, the app tools fail but his phone still reaches your session.
- Start independent chains in parallel. Start a dependent chain when its dependency merges, or when the PR brief gives it a written contract to build against.
- Near its context budget, a worker hands off its whole chain to one new worker. Never split a chain between two workers.
- Put no ticket ID in a worker's branch name or PR title. Only you close the ticket, at [Close](#close). Linear closes a ticket when a merged PR's branch name or title holds its ID. Each PR body carries `Part of <ID>` instead, which links the PR without closing the ticket. When a PR opens, check its body for that line, and have the worker add it when it is missing.
- Tell each worker to pass `--work` with the work ID from its PR brief on its first `agent-trace` call. Tell it to tick its own items and to send you its close draft instead of posting a comment.
- Read [grants](references/grants.md) before you queue a granted PR or handle a guarded change. A grant counts only where the employer overlay merge rule accepts it. Marcus approves a guarded change in the worker's own session; never relay his approval.

### Heartbeat

A worker can end its turn with nothing left to wake it. The router is idle while it waits for worker notes, so it cannot see the stall either.

- Start the heartbeat in the same turn that starts the first worker, such as with `CronCreate` in Claude Code. In one run it was not started, and Marcus found a stalled worker before the router did. While any chain has work that is not parked on Marcus, keep one heartbeat: a background wake of about 30 minutes. When every open item waits on Marcus, or on a background wait in your own session, such as a merge-queue wait, stop it and start it again when that ends. An `accepted` chain counts as a wait in your own session, because you hold its one-shot wake and no worker is open: when every open chain is `accepted` or waits on Marcus, stop the heartbeat. A worker's wait, such as its watcher on a dependency PR, does not count as your own wait, unless that PR is parked on Marcus: keep the heartbeat on until that chain's PR merges. In one run the router stopped it for a worker's watcher, an API outage dropped the worker's wake, and the chain sat idle 5 hours after its dependency merged. A wake with nothing to check costs a turn. In Claude Code, write the run's state for Marcus's status line on each wake and each worker message: `${XDG_STATE_HOME:-$HOME/.local/state}/matrix/$CLAUDE_CODE_SESSION_ID.json`, as `{"ticket": "<ID>", "updated": "<UTC ISO time>", "chains": [{"id": "<chain ID>", "state": "<state>", "pr": <number>, "url": "<PR web URL>", "note": "<few words>"}]}`. The state is one of `needs_you`, `failed`, `running`, `merging`, `merged`, `blocked`, `accepted`, or `closed`. `merged` means one PR merged, not that the chain ended. `accepted` means that the worker handed off a long wait and ended: the entry also has `"wake_at": "<UTC ISO time>"` and `"handoff": "<note path>"`, and the status line shows the chain as overdue after `wake_at`. Leave out `pr`, `url`, or `note` when there is none. With `url`, the status line shows the PR number as a link to the PR. Each worker writes its own chain status file on each state change, and `scripts/statusline.py` merges it over your entry for that chain and prints the line under the prompt. Delete the file after [Close](#close).
- On each wake, read each file in `<plan file folder>/inbox/`: a worker writes there when it cannot reach you. Run the login check in [Logins](references/intake.md#logins). Then run `python3 <skill dir>/scripts/handoff.py due <chain status folder>`, on every wake of any cause, and never compare the dates yourself. Run the proof of each chain that it lists as `due`, as [Long waits](references/long-waits.md#proof) says. Never run the command of a chain that it lists as `invalid`: tell Marcus its `problem`. A session timer is lost when your session or the laptop stops, and this check is the only thing that recovers it. An `accepted` chain has no worker: do not nudge it, and do not start one before its proof fails. Then check every other open chain. Find each worker by its name, not by a saved block ID. Look for an open PR that passes the ready check but is not merged or in the merge queue. Look for a worker whose session is idle while its chain has an open PR that is not parked, or a next PR that nothing blocks. A chain status file that did not change since your last wake, while its worker session is idle, is a stall signal. Look for an outbox entry that the worker has not marked: when `SendMessage` now works, send that entry again.
- Send each such worker a nudge that names the PR and what you saw, and asks it to confirm that a background wait runs for each open PR. When `SendMessage` to a worker fails, write the message with the time to its outbox, `<plan file folder>/outbox/<chain ID>.md`. Never merge or enqueue a PR yourself: the worker owns the ready check and the merge. The only exception is a PR under [Granted merges](references/grants.md#granted-merges), which you queue.
- Close a worker's session when its work ends, not when the ticket closes. An idle worker keeps a session, an outbox watch, and heartbeats running, and Marcus had to stop them by hand in two runs. There are two end points. First, a long wait: a production rollout, a proof window, or a dated check, after the last merge of its chain. The worker sends you a hand-off note, its chain becomes `accepted`, and you close its session and hold one dated wake. Read [Long waits](references/long-waits.md) when a worker sends a hand-off note, and before you run the proof of an `accepted` chain. Second, its close draft, when its chain has no open PR, park, or question: save the draft in the plan file, then close the session as Hand-off step 3 of that file says. For a later need in that chain, such as a tick that the audit refutes, start a fresh worker with the draft or the note. Waits on Marcus, CI, review, and the merge queue stay in the worker's session. The app can archive a session when its PR merges. If that happens, restore it with `unarchive_session`.

## Review gate

Before each PR opens, a fresh read-only reviewer reads the diff and its PR brief. The worker runs the gate. When the worker is a subagent that cannot start a reviewer, it sends you its branch and head SHA, and you run the gate.

The worker fits the gate to the diff as the `neo` skill's Loop section says: no reviewer when an existing executable check covers the diff, and invariant tests then one open review for new check code. For a covered diff, the PR brief names that check.

The reviewer uses the PR brief's checks and owner's decisions as its rubric. Drop each finding that does not point to a failing test, a command output, or a schema mismatch. Triage each other finding with the [triage rule](references/triage-rule.md). Both triage methods apply that one rule and give the same four classes.

- **LLM triage** is the default. The reviewer, or you, answers the rule's questions for each finding and applies its classes.
- **TypeSafe triage** runs only when Marcus passes `--triage typesafe`. Run it as [TypeSafe triage](references/triage-rule.md#typesafe-triage) says. Never send secrets, keys, routing-key values, or code. When `TYPESAFE_API_KEY` is not set, or the script exits 3, use LLM triage. This is not an error.

Act on each class as the rule says. Add each `decide` finding to the decision queue. When the same rubric item recurs across PRs in the run, have a worker turn it into a script or test, and name that check in each later PR brief.

The gate does not replace the review bots after the PR opens. `review-pr` still runs.

## Decision queue

- Batch decisions. Send a batch only when a worker is blocked on one, or at the close. Give each decision and each park a deadline and a default action inside your authority, such as "hold #123 and ask again at 18:00Z", and write both in the plan file. At the deadline, take the default action and tell Marcus. When a park waits on Marcus, also send him one Slack direct message that names the ask and links the session, when the session has a Slack connector. A router on a laptop that sleeps cannot remind him.
- Give each decision a default and its evidence. Settle it yourself when the code or a written rule answers it, except a choice of identity, credential, namespace or network path: that is a security decision for Marcus, with the admission level of the target namespace read live.
- Bring Marcus only the decisions that change agreed behaviour, security, scope, or a public contract. The spike router raised 7 decisions for one goal, which is too many.
- Write each answer into the PR briefs it affects.
- Before you explain to Marcus why the goal exists or how it fits, read the ticket's project, parent, links, and design doc. Quote the source.
- Take each count or state that you tell Marcus, such as PRs, failures, or a Spacelift run's state, from GitHub, Linear, Spacelift, or the plan file at that moment. Check each worker claim against its source, such as GitHub, Spacelift, the worker's transcript, or the item's proof field, before you pass it on. Never take it from memory or a worker note. Label each estimate as an estimate, and give its basis.
- When a decision asks Marcus to do something, such as a manual test, give the steps, the accounts or test data it needs, and what it proves. Check that he can do it before you ask. Ask it in the session that will act on the answer: a worker does not take a relayed answer over one that Marcus gave in its own session. When a worker or another router that you started asks Marcus a question, do not offer to answer it for him: give him the link to that session.

## Integration

Each worker restacks its own chain with `gh stack`. You order the base changes and own the breaks that cross PRs.

- Hold the base branch fixed while workers run, and batch base changes. After each batch, or when a dependency merges, tell each affected worker to restack onto the latest base. Then run the tests that cross PR boundaries, such as a test that reads a file that another PR changes.
- Send each failure to the worker that owns the failing file. Do not fix it yourself.
- Before you forward a rule to workers, read its scope line and quote it with the rule. A rule from a guide can apply to one repository only. A merge-note rule forwarded without its scope had to be withdrawn from three workers. For an employer repository, merge authority is in the Merge authority section of `~/.claude/work.md`.

## Close

You own each ticket's close. Workers tick their own items, and write no close comments to the ticket.

1. First run the proof of each `accepted` chain that is due, as [Long waits](references/long-waits.md#proof) says. Then collect each worker's close draft: each item it owns, by ID, with the command and output that meet its proof, marked `live` or `unit only`. Each worker answers the `Reconcile` items of its own sessions before it sends the draft. Tick each item that you own the same way. Then run the [audit](references/close.md#audit) over every item, ticked or not.
2. Run `agent-trace show --work <ID>` once for each work ID. Take the duration, waits, errors, and PR list from the transcripts and GitHub as [Numbers](references/close.md#numbers) says. Never post a number that you know is wrong.
3. Post one comment on each ticket: the `text` fence from `show`, which is the gaps view (run totals, GAPS ranked by cost, the span chart), each PR with its reviewed SHA and merge SHA, each park, the verdict for each of its items with its evidence, the decisions, and the open items.
4. Close a ticket only when every item in it is ticked and audited, including items that no PR covers. Each ticket closes on its own, so one can close before another. Otherwise leave it open and list what remains.

Then send Marcus one message: each PR with its state and link, each park with its pinned merge command, the decisions that you settled and their evidence, the open items, and a link to the ticket comment. A goal with no ticket gets this message only. After the message, write `closed` to each chain's status file: write a temporary file in the same folder, then rename it over the file. That ends each worker's outbox watch.

## Hard limits

- Never write code, and never edit a worker's branch.
- Every `/neo` hard limit applies to every worker. Guarded changes wait for Marcus, merges are pinned to the reviewed SHA, and Spacelift is read-only.
- Never merge without the merge rules that the `neo` intake reads.
- A grant counts only where the employer overlay merge rule accepts it, and only for what that rule lets it cover. It covers only the PR that it names, at the reviewed SHA. In every other repository, a grant never changes a park.
- Done means every item is ticked and audited on the merged result, not that the PRs merged.
