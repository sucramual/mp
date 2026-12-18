"""Call a single mp tool over local MCP. Only the explicit init command creates a register."""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER = Path(__file__).resolve().with_name("server.py")
PRIVATE = {"scan", "snapshot", "reported", "review", "observe"}
PUBLIC = {"status", "history", "reconcile", "preflight", "execute", "resume", "checkpoint"}


async def call(command, payload):
    args = ["-B", str(SERVER)]
    if command in PRIVATE:
        args.append("--observer")
    # The helper must see that a profile override exists. Never pass its secret value.
    env = {"SPACELIFT_API_OVERRIDE_PRESENT": "1"} if any(k.startswith("SPACELIFT_API_") for k in os.environ) else {}
    params = StdioServerParameters(command=sys.executable, args=args, env=env)
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        if command == "tools":
            return [tool.name for tool in (await session.list_tools()).tools]
        result = await session.call_tool("mp_" + command, payload)
        if result.isError:
            print(result.content[0].text, file=sys.stderr)
            return None
        return json.loads(result.content[0].text)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["init", "enroll", "tools", *sorted(PUBLIC | PRIVATE)])
    parser.add_argument("--after")
    parser.add_argument("--stream")
    parser.add_argument("--grant", type=Path)
    args = parser.parse_args()
    if args.command == "init":
        from assignments import initialize

        if not args.after:
            parser.error("init requires --after with an explicit UTC cutoff")
        value = initialize(args.after)
    elif args.command == "enroll":
        import streams
        from assignments import database

        if not args.stream or not args.grant:
            parser.error("enroll requires --stream and an absolute --grant path")
        streams.enroll(database(), args.stream, args.grant)
        value = {"stream": args.stream}
    else:
        if args.command in ("tools", "scan", "snapshot", "reported"):
            data = {}
        elif args.command == "history":
            data = {"after": int(args.after or 0)}
        elif args.command in ("status", "reconcile"):
            data = {}
        else:
            data = json.load(sys.stdin)
        value = asyncio.run(call(args.command, data))
    if value is None:
        sys.exit(1)
    print(json.dumps(value, ensure_ascii=False))


if __name__ == "__main__":
    main()
