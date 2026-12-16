# Run provider

At intake the router or standalone worker selects the adapter for the current host. Use [Claude Code](claude.md) or [Codex](codex.md), including ChatGPT with Codex tools. Check only the operations needed by this role. A standalone worker needs no router. If the host is unknown or a required operation is missing, report the gap before dispatch.

Record the provider name and absolute adapter path in the plan or run state. Pass both in every PR brief and hand-off. Workers read that adapter before acting. On resume, check the recorded host and load the same adapter. Stop on a mismatch. Resolve paths from the installed neo skill, never from the target repository.

Under matrix, both adapters use `scripts/recovery.py` from the installed matrix skill. Read its `references/recovery.md`. The router initializes the run before dispatch. Workers run `recover` with the host and original run ID from the brief before work and on resume. Verify the recorded owner against the assignment. Only the router changes reservations. Standalone neo needs no matrix installation.

The adapter supplies these operations for the run.

- **Access** checks repository access and applies only approved session permissions.
- **Workers** starts, identifies and retires one worker per chain. Give each its own worktree, scratch directory and PR brief. Verify the owner before replacing a worker.
- **Messages** sends to the named peer. On failure use the brief's inbox or outbox. Check for missed messages on every wake.
- **Waits** reports PR events, errors and deadlines. Keep the wait active until an event or the next deadline. Report a lost wait and recover from the recorded state.
- **Status** shows chain changes to Marcus and identifies blocked workers.

The caller owns timing, decisions, proof, grants and merge checks. A wake only prompts a fresh read. No adapter can grant access, approve a change or count a wait as proof.
