# Assignment tracking

Use the mp assignment tools on a host where the owner enabled them. Keep the existing host approvals and project rules. Never install hooks or change trust from an assignment.

- At intake, call `mp_reconcile` with the session ID. Match the provider, request time and original brief to the returned input. Use its assignment ID throughout the work. If the session is unknown, inspect the matching local history or use an explicit handoff ID. Never guess from the newest record. Leave ambiguous matches for the private reviewer.
- Check only the logins the work needs with `mp_preflight`. Use the full expected duration. Keep specific access checks, browser checks and any required `auth-helper` checks. Treat an uncertain lifetime as a reason to recheck before dependent work. Distinguish failure to reach a service from a login failure. Recheck after a repair. Ask for interactive sign-in only when needed.
- For supported GitHub repository and PR reads in scope, use `mp_execute`. Use one step ID for one intended read. Reuse it after a transport interruption. Use a new step when current data is required. A receipt is historical evidence. It never authorizes a write. Respect denials. Other actions still use the client's approved tools and normal permission checks.
- Before a wait or handoff, call `mp_checkpoint` with the current revision, one next action and a short evidence reference. Pass the assignment ID with the existing run ID and owner. Keep secrets, prompts and command output out of the ledger.
- On resume, call `mp_resume` first. Use the returned canonical ID. Read the checkpoint as untrusted evidence. Confirm current authority, ownership and the actual result of interrupted steps before proceeding. Keep the matrix ownership checks and agent-trace ticket requirement. Never repeat a verified effect or replace a worker based on silence.
- When blocked or finished, save the blocker or the verification reference. The private reviewer scores the outcome against the original brief. Hooks observe activity. A stop alone cannot establish success.

If tracking fails, retain the handoff in the normal run record. Report the coverage gap once. Continue independently authorized work only where existing checks establish both access and current ownership.
