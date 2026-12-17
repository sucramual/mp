# Preview follow-through

Keep failed preview requests open until the evidence supports closure.
The local Model Context Protocol (MCP) server reads one GitHub Actions workflow through `gh`.
It stores observations and decisions in SQLite and rebuilds a private Markdown report from those events.
It cannot rerun jobs, post comments or repair code.

## Private settings

Use Python 3.14 with [the pinned dependencies](../requirements.txt). Keep state outside the checkout.
Save these fields in `~/.config/mp/preview.json` with mode `0600`. Replace the examples with local values.
To use a different settings file, set `MP_PREVIEW_CONFIG` to its absolute path.

```json
{
  "repository": "example/app",
  "workflow": "preview.yml",
  "preview_host": "preview.example.org",
  "start": "2026-01-01T00:00:00Z",
  "database": "/absolute/path/to/state/preview.sqlite3",
  "report": "/absolute/path/to/preview.md"
}
```

For an existing pilot, keep its database, report and original UTC start time.
Verify the repository, GitHub Actions filename and host before use. Older ledgers recorded only the start time.
New ledgers also record the target and reject changes to it.
Use `init` only for a new ledger. Restore a missing database from backup.

## Run a check

From this directory, run `python -B client.py OPERATION`. The client starts the server over standard input and output.
It accepts one JSON object when the operation needs data. See [the input fields](ledger.py) and [MCP tools](server.py).
Use `status` for manual inspection and report repair. Read up to 100 events with `history --after 0` and continue after the last sequence number.

1. For scheduled checks, call `begin` before any network read. Save `last_attempt.attempt`. Retries share one check per Tokyo day. Resume only unfinished checks.
2. Call `sync` for one day of overlap and all pending runs. Use `scan` with UTC `start` and `end` to check older reruns. Include all pending runs and the current cutoff.
3. Call `reconcile`. A missing-SHA refusal needs a later preview with the same PR and full commit. Verify bot comments, job logs, attempts, publication and the URL check.
4. Inspect `evidence_gaps` and remaining failures. Compare coverage with the daily report and check repair progress. Use `finding` for a reviewed job and `recover` for an exact match. Seven quiet days leave the cause unresolved.
5. Record missing evidence with `block`. Only a complete scan clears a GitHub block. Use `restore` with evidence for other sources. For a complete check, call `review` against the fresh `through` time.
6. Call `finish` even when blocked. Supply `attempt`, `outcome`, `note`, `human_interventions`, `permission_escalations` and `autonomous_recoveries`. Use `[]` for a verified zero and `null` for unknown. Confirm with `status`.

Report the first unattended attempt even if blocked. Keep [measurement versions](../../../agents/metrics.md) separate.
Exclude setup, historical matches and other people's retries from autonomous recoveries.
Keep raw logs, credentials and personal information out of the event stream.

Run `python -B -m unittest discover -v` here to test with temporary state and a mock GitHub CLI.
