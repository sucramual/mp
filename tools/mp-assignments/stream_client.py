"""Use one private MCP connection for the lifetime of a local task command."""

import json
import os
import sys
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from anyio.from_thread import start_blocking_portal
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def pack(event):
    # Preserve nested IDs and reserved JSON keys through any SDK. Retries use identical bytes.
    return dict(event, data=json.dumps(event["data"], sort_keys=True, separators=(",", ":"), allow_nan=False))


def unpack(view):
    if "events" in view:
        for event in view["events"]:
            event["data"] = json.loads(event["data"])
    return view


@asynccontextmanager
async def connect(grant):
    binary = os.getenv("MP_STREAM_BIN")
    if binary and not Path(binary).is_absolute():
        raise ValueError("use an absolute server path")
    args = [] if binary else ["-B", str(Path(__file__).resolve().with_name("server.py"))]
    params = StdioServerParameters(command=binary or sys.executable, args=[*args, "--task", str(grant)])
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        yield session


@contextmanager
def open_stream(grant):
    failure = None
    with start_blocking_portal() as portal, portal.wrap_async_context_manager(connect(grant)) as session:

        def call(name, **arguments):
            if name == "append":
                arguments["events"] = [pack(e) for e in arguments["events"]]
            result = portal.call(session.call_tool, "mp_stream_" + name, arguments)
            if result.isError:
                raise ValueError(result.content[0].text)
            return unpack(json.loads(result.content[0].text))

        # Close the transport normally before surfacing a task error. Otherwise AnyIO wraps it
        # in a task group traceback that includes local paths and argument values.
        try:
            yield call
        except (ValueError, OSError) as exc:
            failure = exc
    if failure is not None:
        raise failure
