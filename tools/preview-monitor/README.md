# Preview follow-through

Keep failed preview requests open until the evidence supports closure.
This task reads one GitHub Actions workflow through `gh`. It checks evidence and renders a private report.
The [shared mp server](../mp-assignments/README.md#private-task-streams) stores the task events in the assignment register.
It cannot rerun jobs, post comments or repair code.

## Private settings

Use Python 3.14 with [the pinned dependencies](../mp-assignments/requirements.txt). Keep state outside the checkout.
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

The `database` path identifies the old archive. New checks never write there. The task looks for `preview.stream.json` beside that path. From this directory, use the Python environment for mp to enroll once.

```sh
python -B ../mp-assignments/client.py enroll --stream preview --grant /absolute/path/to/state/preview.stream.json
```

For a new task, use `python -B client.py init` with an unused archive path. For an existing pilot, stop the old writer and back up both databases. Verify the repository, filename, preview host and original start time. Use `python -B client.py migrate` once and compare `history` with the archive. A retry checks the original prefix.

If the first event contains only a start date, supply a private file beside the archive. Replace the database extension with `.migration.json`. Set `sha256` to the verified digest of the closed database file. Set `target` to an object containing the four verified target fields above, excluding `database` and `report`. A start-only archive in WAL mode requires a consistent standalone backup. The import preserves all original events and appends a target binding for a start-only archive.

## Run a check

From this directory, run `python -B client.py OPERATION`. The client starts the server over standard input and output.
It accepts one JSON object when the operation needs data. See [the input fields](ledger.py) and [task commands](monitor.py).
Use `status` for manual inspection and report repair. Read up to 100 events with `history --after 0` and continue after the last sequence number.

1. For scheduled checks, call `begin` before any network read. Save `last_attempt.attempt`. Retries share one check per Tokyo day. Resume only unfinished checks.
2. Call `sync` for one day of overlap and all pending runs. Use `scan` with UTC `start` and `end` to check older reruns. Include all pending runs and the current cutoff.
3. Call `reconcile`. A missing SHA uses the head in the refusal. A stale SHA uses the requested commit. Require the same PR and full commit for recovery. Verify bot comments, job logs, attempts, publication and the URL check.
4. Inspect `evidence_gaps` and remaining failures. Compare coverage with the daily report and check repair progress. Use `finding` for a reviewed job and `recover` for an exact match. Seven quiet days leave the cause unresolved.
5. Record missing evidence with `block`. Only a complete scan clears a GitHub block. Use `restore` with evidence for other sources. For a complete check, call `review` against the fresh `through` time.
6. Call `finish` even when blocked. Supply `attempt`, `outcome`, `note`, `human_interventions`, `permission_escalations` and `autonomous_recoveries`. Use `[]` for a verified zero and `null` for unknown. Confirm with `status`.

Report the first unattended attempt even if blocked. Keep [measurement versions](../../agents/metrics.md) separate.
Exclude setup, historical matches and other people's retries from autonomous recoveries.
Keep raw logs, credentials and personal information out of the event stream.

Run `python -B -m unittest discover -v` here to test with temporary state and a mock GitHub CLI.
