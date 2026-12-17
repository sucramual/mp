"""Invoke a typed preview tool over MCP stdio. JSON input on stdin, JSON result on stdout."""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAMES = {
    "status": None,
    "history": None,
    "scan": "scan",
    "finding": "finding",
    "block": "block",
    "recover": "proof",
    "restore": "restored",
    "sync": None,
    "reconcile": None,
    "review": "review",
    "begin": None,
    "finish": "result",
}


async def call(name, data):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = {key: os.environ[key] for key in ("MP_PREVIEW_CONFIG", "TMPDIR") if key in os.environ}
    params = StdioServerParameters(command=sys.executable, args=["-B", str(ROOT / "server.py")], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            if name == "tools":
                return [tool.name for tool in (await session.list_tools()).tools]
            field = NAMES[name]
            tool = "preview_scan" if name == "sync" else "preview_" + name
            result = await session.call_tool(tool, {field: data} if field else data)
            if result.isError:
                print(result.content[0].text, file=sys.stderr)
                return None
            return json.loads(result.content[0].text)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["init", "tools", *NAMES])
    parser.add_argument("--after", type=int, default=0)
    args = parser.parse_args()
    if args.operation == "init":
        from ledger import initialize

        value = initialize()
    else:
        payload = {"after": args.after} if args.operation == "history" else {}
        if NAMES.get(args.operation):
            payload = json.load(sys.stdin)
        value = asyncio.run(call(args.operation, payload))
    if value is None:
        sys.exit(1)
    print(json.dumps(value, ensure_ascii=False))
