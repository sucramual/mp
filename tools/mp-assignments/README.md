# Shared mp assignments

Claude Code and Codex use one Rust executable for the Model Context Protocol (MCP) server, local commands and prompt and stop hooks. Each assignment has an event history in SQLite. A second client can recover the latest checkpoint and read the receipts for completed actions.

[Client instructions](../../agents/guides/assignments.md) · [Metrics v0.1](../../agents/metrics.md)

## Install on one Mac

Use a stable checkout with Rust and the existing [auth-helper](../auth-helper/README.md). From this directory, compile and copy the executable. Keep the sibling `auth-helper/bin/auth-helper` executable. It provides login checks and uses its own dependencies.

```sh
cargo build --locked --release
install -m 700 "${CARGO_TARGET_DIR:-target}/release/mp-assignments" ./mp-assignments
./mp-assignments tools
```

For a new register, run `./mp-assignments init --after "$(date -u +%Y-%m-%dT%H:%M:%SZ)"` once. The default database is `~/.local/state/mp-assignments/events.sqlite3`. Keep the database in a private directory. To choose another path or allow specific GitHub reads, create `~/.config/mp/assignments.json` with mode 0600 first. Replace these example values.

```json
{"repositories":["example/app"],"database":"/absolute/private/path/events.sqlite3"}
```

For an existing register, back it up and keep the same path. Never run `init` to repair missing data. Run `./mp-assignments status` and verify a known checkpoint with `resume` before retiring the previous installation.

## Enable both clients

These commands affect every project for this local user. Run them only with the user's approval. The hooks report the provider, session ID, event name and opaque turn key. The scanner reads local histories including local SSH copies. Remote-only sessions and deleted transcripts may be missing. Keep the database, reports and backups private.

For a new setup, register the server under the same name in each client. For an upgrade, change the existing `mp-assignments` entries to use the absolute binary path with no arguments. Preserve existing tool permissions.

```sh
claude mcp add --scope user --transport stdio mp-assignments -- "$PWD/mp-assignments"
codex mcp add mp-assignments -- "$PWD/mp-assignments"
./mp-assignments install-hooks
```

The installer replaces matching Python hook commands at the same installation path. It leaves other hook groups and host permissions alone. Review changed commands in Codex with `/hooks`. Start fresh sessions to pick up changes. Verify `mp_status` and check `./mp-assignments history` for `TurnObserved` events from both clients. A tool listing alone cannot confirm a hook ran.

## Authority and recovery

| Public operations | Effect |
|---|---|
| `mp_reconcile`, `mp_status`, `mp_history` | Discover inputs from both clients, read current counts or page through event headers. |
| `mp_preflight` | Check requested providers and duration with auth-helper. Credentials stay with the provider. Recheck uncertain lifetimes. |
| `mp_execute` | Read a configured GitHub repository or a numbered pull request. Verify login, target and response. |
| `mp_checkpoint`, `mp_resume` | Save the next step at an expected revision or recover the current checkpoint and prior receipts. |

Reserve a step before an external call. Retry a blocked read after a fresh check. A verified or denied step returns the saved result. Reconcile an interrupted reservation before taking a fresh step. A receipt grants no authority. Host approvals, writes, merges and interactive sign-in remain under host control.

## Local reviewer

The CLI takes a JSON object on standard input for commands with arguments. Use the public tool name without `mp_`. Use `history --after 100` for the next page. The private reviewer uses `scan`, `snapshot`, `review` and `reported`. The CLI includes the metrics summary from the same register read. Only a process started explicitly with `--observer` also exposes the five private observer tools over MCP.

Read the local evidence references from `scan`. Pass its `versions` as `expected` and an array of decisions as `changes` to `review`. A changed session invalidates the review. An example decision follows.

```json
{"id":"input-id","kind":"technical","goal":"Verify the change","outcome":"Unfinished","evidence":"L4 accepted"}
```

Count one primary technical brief per originating thread. Use `additional` for further technical work, `other` for other work and `scheduled` for each actual recurring start. Link a continuation with `continue` and a parent ID. Use `exclude` with a reason for duplicates and administration. Record missed checks as `gap` with an ID starting with `gap-`. Resolve them with `resolved`.

For each start record Unfinished, Unknown, Blocked, Missed, Assisted or Unattended. Verified outcomes require proof. Keep answered, pending, permissions and recoveries separate. Each recovery needs a problem, action and verification. Set complete to the subset of H, P and R established by evidence. Unattended requires H and no interventions. The command `reported` freezes the first 20 comparable starts once. Review results cannot authorize actions.

## Private task streams

Use `./mp-assignments enroll --stream NAME --grant ABSOLUTE_PATH` locally. It prepares the task table in an existing register and creates an owner-only file for one stream. The grant contains `database`, `stream`, `write` and optionally `expires_at` in Unix seconds. Require mode 0600 on the grant and database. Anyone who controls this local account can operate the reviewer and edit local files.

Start `./mp-assignments --task ABSOLUTE_PATH` over standard input and output. This mode exposes only two calls. The caller cannot switch streams or databases in the session. A revoked or expired grant stops access.

- `mp_stream_read()` returns the version and ordered events. The first sequence number is 1.
- `mp_stream_append(expected, events)` commits 1 to 10,000 events together. Each has a UTC `at`, a `type` and `data` encoded as JSON object text. Retry with identical bytes to recover the original version. On a version conflict, read again before deciding what to do.

Task events cannot change assignment scores, approvals or receipts. The task owns its evidence checks. The server has no command execution tool.

### Matrix on this Mac

Expose the same installed executable to both local Matrix clients. From the stable installation directory, run `mkdir -p "$HOME/.local/bin"` and `ln -s "$PWD/mp-assignments" "$HOME/.local/bin/mp-assignments"` once. Keep the existing server registration and tool approvals.

[Run recovery](../../skills/matrix/references/recovery.md) creates one private stream for each new run. The stream stores the named checks, accepted notes, due times, owner IDs, claims and outcomes. Keep secrets and raw results out of the notes. The grant lives outside the run folder under `${XDG_STATE_HOME:-$HOME/.local/state}/mp-assignments/matrix`. Keep it private. The host schedules the wake and tests access to the target. The server cannot restart a stopped host or sign in for the user.

## Verification

Run these commands from this directory. The integration tests use the repository's Python test runner and temporary registers. They exercise the compiled Rust executable. The preview case uses synthetic events and requires no schedule or GitHub access.

```sh
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
cargo build --locked
uv run --frozen pytest -n 0 tests
```
