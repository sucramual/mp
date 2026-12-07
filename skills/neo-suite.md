# How the neo suite works

The neo suite takes written work to a merged and verified result while you are away. You answer one intake message at the start. You read one message with every parked item at the end.
The [vocabulary](neo-vocabulary.md) defines the terms, such as chain, PR brief, and work ID.

```mermaid
---
config:
  flowchart:
    wrappingWidth: 400
---
flowchart TD
    you([You: ticket or goal])
    perf["perf<br/>runs a spike"]
    decision["Decision record<br/>no ship run"]
    matrix["matrix<br/>splits into chains"]
    intake["neo intake<br/>a check per requirement"]
    loop["neo loop<br/>change, verify, keep"]
    review["pre-PR review<br/>fitted to the diff"]
    openpr["open-pr<br/>publishes the PR"]
    ready["ready check<br/>inline review-pr"]
    watcher(["PR watcher<br/>only wake source"])
    tier{"risk tier"}
    merge["pinned merge"]
    park["park for you"]
    verify["verify<br/>proves each check"]
    trace[("agent-trace<br/>spans and notes")]
    close["Close<br/>run log and verdict"]
    retro["retro<br/>suggests fixes"]

    you -->|one ticket| intake
    you -->|big goal| matrix
    you -->|speed or spike| perf
    perf -->|proven change| intake
    perf -->|proven changes| matrix
    perf -->|no proven change| decision
    matrix -->|one neo per chain| intake
    intake --> loop --> review --> openpr --> ready
    ready -.-> watcher
    watcher -.->|wakes| ready
    ready --> tier
    tier -->|Low or Medium| merge --> verify
    tier -->|High or guarded| park
    park -->|you merge| verify
    verify -->|check fails| loop
    verify -->|all pass| close --> retro
    loop -.-> trace -.-> close
```

`matrix` writes one PR brief for each PR in a chain. `perf` hands a proven change on only after you confirm, and its ticket carries the hand-off. The pre-PR review runs no reviewer when an existing check covers the diff, and one open review for new check code. `neo` publishes with `open-pr --no-review`. The PR watcher is `review-pr`'s `scripts/watch-pr.sh`, one for each open PR, and a parked PR keeps its watcher. Under `/matrix`, a worker does not stay open for a long wait after its last merge, such as a proof window: it writes a hand-off note and ends, and `/matrix` runs the proof at the date in the note. Under a merge grant, `/matrix` queues the pinned merge.

| Part | Kind | Its job in a run |
| --- | --- | --- |
| `neo` | Skill | Runs one ticket or one `matrix` chain, from intake to close. |
| `matrix` | Skill | Splits a large goal across several `neo` workers, asks for each grant once at intake, batches decisions for you, and closes the ticket. It never writes code. |
| `perf` | Skill | Runs a spike: it proves or refutes each idea by experiment, under the proof rule of its method. Its ticket carries a fixed hand-off for `neo` or `matrix`: baselines by run ID, methods, traps, dropped ideas, and open decisions. It never ships code. |
| `open-pr` | Skill | Publishes each change as a PR. For a `neo` PR it runs with `--no-review` and starts no follow-up, so `neo` is the only writer on the branch. |
| `review-pr` | Skill | Gives the procedure that takes a PR through review comments and required CI to ready. `neo` follows it inline. Its PR watcher, `scripts/watch-pr.sh`, wakes the run. |
| `verify` | Skill | Proves each Done when item on the merged result, with evidence. |
| `retro` | Skill | Reads finished runs, saves a report, finds patterns across the last N reports, and suggests fixes to skills and tools. |
| `agent-trace` | Tool | Records the run as spans and friction notes, and prints the run log. |
| `auth-helper` | Tool | Checks at intake that each login will last for the whole run. |

The hard limits apply at every step:

- Guarded changes wait for you: data, migrations, infra, auth, secrets, and CI workflows.
- A merge uses only the reviewed commit.
- Spacelift is read-only.
- Done means every Done when item passes on the merged result, not that the PR merged.

## Release notes

Release notes have four sections, in this order:

1. `### CHANGE MAP`, only when a version changes a neo suite part.
2. `### NEW` for a new skill, tool, command, or file.
3. `### CHANGED` for a change to existing behaviour.
4. `### FIXED` for a bug fix.

Write each item as one bullet that ends with its PR numbers, such as `(#92)` or `(#71, #72)`. Cover every PR merged since the last version. Leave out an empty section.

For the change map, use the format of `open-pr`'s [change map reference](open-pr/references/change-map.md): base the map on the diagram above, colour each part as new, changed, or unchanged since the last version, and check it with `open-pr`'s `scripts/check-mermaid.sh`.
GitHub release pages do not render Mermaid. Render the map to a PNG with `npx -p @mermaid-js/mermaid-cli mmdc -i <file>.mmd -o change-map.png -s 2 -b white`.
Upload the PNG with "Attach files" on the release edit page in Chrome, and embed the `https://github.com/user-attachments/assets/<id>` URL that GitHub writes into the description.
Do not embed a `releases/download/<tag>/` URL: it shows a broken image until the release is published.
The map goes in the release notes, not in this file, because its colours describe one version only.

## neo triggers

`neo` fires on "/neo", "neo this ticket", or "run this ticket end to end without me", and not on a plain request to open a PR.
