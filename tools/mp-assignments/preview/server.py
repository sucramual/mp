"""Local, same-user MCP endpoint. Read one GitHub Actions workflow and write only this ledger."""

import os

import collect
import evidence
import ledger
from ledger import Block, Finding, Proof, Restored, Scan, Window, execute
from mcp.server.fastmcp import FastMCP
from settings import settings

mcp = FastMCP("Preview follow-through", log_level="WARNING")


@mcp.tool(name="preview_status")
def status() -> dict:
    """Replay the ledger and return outstanding work, pending runs and coverage."""
    return execute("status")


@mcp.tool(name="preview_begin")
def begin() -> dict:
    """Mark the start of the daily scheduled check. Retries on the same JST day share one ID."""
    return execute("begin")


@mcp.tool(name="preview_finish")
def finish(result: ledger.AttemptResult) -> dict:
    """Record a completed or blocked check and its three evidence lists. Use null for unknown."""
    return execute("finish", result.model_dump())


@mcp.tool(name="preview_history")
def history(after: int = 0) -> dict:
    """Read up to 100 events after an exclusive sequence number."""
    return execute("history", {"after": after})


@mcp.tool(name="preview_scan")
def scan(scan: Window | None = None) -> dict:
    """Read the fixed GitHub Actions workflow directly. Default to one day of overlap and all pending runs."""
    view = execute("status")
    start, end = (scan.start, scan.end) if scan else (view["next_start"], ledger.now())
    if end > ledger.now() or start < settings().start:
        raise ValueError("outside pilot time range")
    try:
        data = collect.window(start, end, view["pending"])
        return execute("scan", Scan.model_validate(data).model_dump())
    except ValueError:
        if not scan and execute("status")["through"] < end:
            execute(
                "block",
                {"source": "github", "reason": "Incomplete GitHub Actions workflow read. Retry from the saved cutoff"},
            )
        raise


@mcp.tool(name="preview_finding")
def finding(finding: Finding) -> dict:
    """Record an operator-reviewed job finding and its next action."""
    return execute("finding", finding.model_dump(), verify=evidence.finding)


@mcp.tool(name="preview_recover")
def recover(proof: Proof) -> dict:
    """Link a refusal to a verified re-request with the same PR and SHA."""
    return execute("recover", proof.model_dump(), verify=evidence.recovery)


@mcp.tool(name="preview_block")
def block(block: Block) -> dict:
    """Record incomplete coverage without advancing the cutoff."""
    return execute("block", block.model_dump())


@mcp.tool(name="preview_restore")
def restore(restored: Restored) -> dict:
    """Record fresh evidence that a secondary source is available again."""
    return execute("restore", restored.model_dump())


@mcp.tool(name="preview_reconcile")
def reconcile() -> dict:
    """Discover missing-SHA refusals and link exact later previews using GitHub job evidence."""
    return evidence.reconcile()


@mcp.tool(name="preview_review")
def review(review: ledger.Review) -> dict:
    """Record one completed follow-up for the current cutoff and whether Marcus was needed."""
    return execute("review", review.model_dump())


if __name__ == "__main__":
    os.umask(0o077)
    mcp.run(transport="stdio")
