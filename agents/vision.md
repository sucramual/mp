# What I want to delegate to mp

**Vision v0.1 · 17 December 2026**

I want to leave my desk after agreeing on an outcome and come back to evidence that the work is done. If something blocked it, I want to know what mp tried, what it still owes me and which decision would let it continue.

My scarce resource is attention. An hour-long check that finishes on its own can be more useful than a five-minute check that needs me three times.

## Four levels of responsibility · v0.1

Imagine a documentation site.

| Level | What I ask mp to do | What mp owns |
| --- | --- | --- |
| L1 · Execute a task | Check this link. | Report what the request returned. |
| L2 · Deliver an outcome | Fix this broken link. | Find the right destination and verify the published page. |
| L3 · Own a problem | Reduce broken links after page moves. | Find a common cause, try a change and measure the effect. |
| L4 · Own a responsibility | Keep the site navigable. | Find problems, set priorities, act within agreed limits and report results over time. |

L4 is the long-term direction. I decide which responsibilities to delegate and what authority goes with each one.

## A smaller step worth taking now

Suppose mp fixes a link. The site publishes late, the agent restarts and the first check still sees the old page.

At L2, I want mp to remember which change it needs to verify. It checks which version is live, waits for the right one and confirms the link reaches the intended page. If access expires, the check stays open. When access returns, mp resumes without asking me to reconstruct the task.

I can test that by interrupting the same assignment at each step. A tool exposed through the Model Context Protocol (MCP) could read the published version. With event sourcing, mp could reconstruct unfinished checks from recorded events. Permission to publish remains a separate decision.

## How I would measure progress

Agree on the outcome, evidence, allowed actions and escalation points at intake. Of all assignments started in a given period, **how many finished with verified results and no further help from me?** Show blocked, unfinished and unknown outcomes separately. Check for scheduled work that never started.

I track human interventions, permission escalations and autonomous recoveries separately. [Metrics v0.1](metrics.md) defines what counts, how to compare results and how to classify errors. Fewer interruptions only help if mp still detects and reports failures.

## What earns more responsibility?

I assess intent, planning, judgment, execution, authority, identity, accountability and learning separately. Progress in one can be valuable on its own.

Replay a recurring failure with the smallest plausible change. Ask a predictable question at intake. Put a clear rule in code. Consider a separate identity if shared sessions repeatedly interrupt work. Test a specialized model on unseen cases if the same judgment errors persist despite clear instructions and good evidence.

**What can I stop checking myself, and how would I find out if mp missed it?**

## Revision history

The vision changes when the direction changes. The responsibility levels change when the work I delegate at a level changes. Each has its own version. Edits that only clarify wording stay in Git history.

| Date | Version | Why |
| --- | --- | --- |
| 17 December 2026 | Vision v0.1 · Levels v0.1 | Set L4 as the long-term direction and make reliable follow-through at L2 the first experiment. |
