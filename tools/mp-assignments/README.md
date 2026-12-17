# Shared mp assignments

Claude Code and Codex can use one local Model Context Protocol (MCP) server over standard input and output. Both clients write to the same SQLite event stream. A second client can recover a checkpoint and read the receipt for a completed step.

[Client instructions](../../agents/guides/assignments.md) · [Metrics v0.1](../../agents/metrics.md) · [Preview pilot](preview/README.md)

## Install on one Mac

Use a stable checkout. Run these commands from this directory with Python 3.14, uv and the two signed-in clients. Keep the environment outside the checkout.

```sh
env_dir="$HOME/.local/share/mp-assignments/venv"
uv venv --python 3.14 "$env_dir"
py="$env_dir/bin/python"
uv pip install --python "$py" -r requirements.txt
"$py" -B client.py init --after "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
"$py" -B client.py tools
```

Run init only once. The default database is `~/.local/state/mp-assignments/events.sqlite3`. Restore a missing database from backup. To choose another path or allow specific repository reads, create `~/.config/mp/assignments.json` with mode 0600 before initialization. Keep the database in an owner-only directory. Example settings follow.

```json
{"repositories":["example/app"],"database":"/absolute/private/path/events.sqlite3"}
```

### Enable user-wide capture

These commands affect every project for this user. Run them only with the user's approval. The hooks send the provider, session ID, event name and an opaque turn key. The scanner reads saved local histories from both clients, including local SSH copies. Remote-only sessions and deleted transcripts may be missing. The ledger retains identifiers, timing, hashes, evidence references and review data. Keep its database, reports and backup private.

```sh
claude mcp add --scope user --transport stdio mp-assignments -- "$py" -B "$PWD/server.py"
codex mcp add mp-assignments -- "$py" -B "$PWD/server.py"
"$py" -B hooks.py install
```

In Codex, check `/hooks` for the two new commands. Trust them only after reviewing their paths. Open fresh sessions to pick up the configuration. Check `claude mcp get mp-assignments`, `codex mcp get mp-assignments` and a real `mp_status` call. Check for TurnObserved events with `"$py" -B client.py history`. A tool listing alone cannot confirm a hook ran.

## Boundaries and recovery

| Operation | Effect |
|---|---|
| mp_reconcile, mp_status, mp_history | Refresh local records, read current coverage, or page through event headers. |
| mp_preflight | Run the existing auth-helper for the requested providers and duration. Credentials stay with the provider. Recheck uncertain lifetimes. |
| mp_execute | Check the configured repository and current GitHub login. Read repository permissions or a numbered PR. Record the reservation before the request. Verify the returned target. |
| mp_checkpoint, mp_resume | Save the next step with an expected revision or recover the current checkpoint and prior receipts. |

Only the two GitHub reads use the shared execution path. They require a configured repository. A blocked read can retry after a fresh check. A completed or denied step returns its recorded result. An interrupted reservation needs reconciliation before a fresh read. A receipt does not grant any authority. Keep writes, merges, browser sign-in and approvals under the host's existing controls. The server has no login flow or arbitrary shell tool. This is a same-user trust boundary. Anyone who controls the local account can operate the reviewer.

## Private reviewer

Use `client.py scan` at each review. Inspect the local evidence references. Use `client.py review` with a JSON object on standard input containing the scan's `versions` under `expected` and an array under `changes`. The server refuses a stale version for a changed session. An example change follows.

```json
{"id":"input-id","kind":"technical","goal":"Verify the change","outcome":"Unfinished","evidence":"L4 accepted"}
```

Use one primary technical brief per new originating thread. Use additional for further technical work, other for other work and scheduled for each actual recurring start. Link a continuation with kind continue and a parent ID. Use exclude with a reason for duplicates and administration. Record missed checks separately with kind gap and an ID starting with gap-. Resolve them with kind resolved.

For each start record Unfinished, Unknown, Blocked, Missed, Assisted or Unattended. Verified outcomes require proof. Use separate answered, pending, permissions and recoveries lists. Each recovery needs a problem, action and verification. Set complete to the subset of H, P and R established by evidence. Unattended requires H and no interventions. Only a local reviewer can record scores through the observer interface. Review results cannot authorize actions.

`client.py snapshot` replays the event stream. The cache only accelerates transcript lookup. `client.py reported` rescans and freezes the first 20 comparable starts once. It keeps all ongoing records. Scheduling and private reports belong to the local operator.

## Verification

Run the repository checks. Use the installed Python to run `-B -m unittest test_transport` here and `-B -m unittest discover` in the preview directory. These checks use isolated state. Never point tests at a live database.
