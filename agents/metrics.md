---
metrics_version: "v0.1"
error_categories_version: "v0.1"
---

# How I measure delegation

[Back to the vision](vision.md)

I want to know how often mp delivers a verified outcome without needing me after intake. Faster execution matters less to me than the attention I have to give it.

## What counts as one assignment?

At intake I agree on the outcome, evidence, authority and escalation points. An assignment starts when mp takes it on. A restart, retry or handoff continues the same assignment. For recurring work, each scheduled check that starts is one assignment. A missed check is a separate gap.

## Three counts per assignment

| Measure | Count once for each | Exclude |
| --- | --- | --- |
| Human interventions | Distinct decision or action required from me after intake. Show answered and pending requests separately. | Repeated reminders, optional feedback and automatic approvals. |
| Permission escalations | Explicit request for more authority, including automatic reviews and denials. Count a new request separately. | A failed command alone, or a second observation of the same request. |
| Autonomous recoveries | Distinct problem mp resolved without human help and verified against the intended outcome. Record the action and evidence. | Routine successes, retries by someone else and unverified fixes. |

If mp requests access twice and I grant it once, that can be two escalations and one intervention. If I had to grant access to resolve the problem, that recovery earns no independent credit. Never sum the three counts.

## Outcomes over time

- **Verified unattended completion rate** is the number of started assignments with verified results and zero human interventions divided by all assignments started in the same period. State the reporting cutoff. Keep blocked, unfinished and unknown assignments in the denominator and show them separately. With no starts, the rate is undefined.
- **Silent failures** count assignments that failed without detection or escalation by the agreed deadline. Check independent evidence, including the expected schedule. If there is no deadline or the evidence is missing, report the uncertainty.

For example, if eight of ten assignments finish independently, one is blocked and one has an unknown result, the verified rate is 80%. A scheduled check that never started would also appear as a gap.

## Error categories

Classify the obstacle separately from the response. A permission request can succeed without an error. One failure can lead to several requests.

| Category | What went wrong |
| --- | --- |
| Authentication | mp could not establish its identity. |
| Authorization | The identity lacked permission for the action. |
| Information | Required context or evidence was unavailable. |
| Judgment | mp could not make a sound decision within its remit. |
| Execution | An attempted action failed. |
| Verification | mp could not establish that the intended result occurred. |
| Continuity | mp lost or failed to resume an outstanding commitment. |

## Comparing results

Record `metrics_version` at the start and carry it through the review and final result. Keep the evidence and counts. Use zero only when the evidence establishes zero. Report unknown observations alongside known totals.

Compare like versions. Keep unversioned history separate. To compare across a rule change, score both periods again under one definition and label that analysis separately. Preserve the original results.

The YAML frontmatter at the top of this file identifies the current versions. Change `metrics_version` when a counting rule, denominator or evidence requirement changes. Change `error_categories_version` when the classification rules change. Retain each version's definitions and record the reason for the change below.

## Revision history

| Date | Version | Why |
| --- | --- | --- |
| 17 December 2026 | Metrics v0.1 · Error categories v0.1 | Distinguish human effort from permission requests and verified recoveries so that a change in counting cannot pass for progress. |
