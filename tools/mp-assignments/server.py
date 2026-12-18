"""Shared, local MCP boundary. The reviewer runs separately from normal clients."""

import os
import sys
from typing import Literal

from assignments import execute
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("mp assignments", log_level="WARNING")


@mcp.tool()
def mp_status(session: str | None = None) -> dict:
    """Show local counts and recent intake IDs. Match your original session before choosing a task."""
    return execute("status", {"session": session})


@mcp.tool()
def mp_reconcile(session: str | None = None) -> dict:
    """Catch up from both local histories at intake or resume. A prompt alone is not a completion."""
    return execute("reconcile", {"session": session})


@mcp.tool()
def mp_history(after: int = 0) -> dict:
    """Return up to 100 event headers after this sequence number. No prompt bodies or credentials."""
    return execute("history", {"after": after})


@mcp.tool()
def mp_preflight(assignment: str, required: list[str], horizon: str) -> dict:
    """Check just the required logins for the requested duration, e.g. gh for 2h. No interactive login or grant."""
    return execute("preflight", dict(assignment=assignment, required=required, horizon=horizon))


@mcp.tool()
def mp_execute(
    assignment: str,
    step: str,
    action: Literal["github_repository", "github_pull_request"],
    repository: str,
    number: int | None = None,
) -> dict:
    """Perform a scoped GitHub read. Reuse the step ID on retry. Use a new ID for fresh evidence."""
    return execute(
        "execute", dict(assignment=assignment, step=step, action=action, repository=repository, number=number)
    )


@mcp.tool()
def mp_checkpoint(assignment: str, expected: int, next_step: str, evidence: str) -> dict:
    """Save one next step and evidence reference. Use current revision or zero for the first. No secrets."""
    return execute("checkpoint", dict(assignment=assignment, expected=expected, next_step=next_step, evidence=evidence))


@mcp.tool()
def mp_resume(assignment: str) -> dict:
    """Read saved work and action receipts. Recheck current access. Never repeat interrupted work blindly."""
    return execute("resume", dict(assignment=assignment))


if __name__ == "__main__":
    os.umask(0o077)
    if len(sys.argv) == 3 and sys.argv[1] == "--task":
        from pathlib import Path

        import streams

        streams.serve(Path(sys.argv[2]))
        sys.exit(0)
    if sys.argv[1:] == ["--observer"]:

        @mcp.tool()
        def mp_observe(
            provider: Literal["Claude", "Codex"], session: str, phase: Literal["UserPromptSubmit", "Stop"], key: str
        ) -> dict:
            """Capture one host turn signal and reconcile local histories."""
            return execute("observe", dict(provider=provider, session=session, phase=phase, key=key))

        @mcp.tool()
        def mp_scan() -> dict:
            """Reconcile both clients for the private reviewer."""
            return execute("scan")

        @mcp.tool()
        def mp_snapshot() -> dict:
            """Rebuild the local reviewer's report inputs from committed events."""
            return execute("snapshot")

        @mcp.tool()
        def mp_review(changes: list[dict], expected: dict[str, str]) -> dict:
            """Validate an atomic batch of classifications, metric evidence or gap observations."""
            return execute("review", {"changes": changes, "expected": expected})

        @mcp.tool()
        def mp_reported() -> dict:
            """Rescan and freeze the first twenty reviewed technical starts once."""
            return execute("reported")
    elif sys.argv[1:]:
        sys.exit("unexpected server argument")
    mcp.run(transport="stdio")
