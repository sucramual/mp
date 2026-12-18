"""Run a preview check using the shared assignment MCP server."""

import argparse
import json
import os
import sys

from monitor import open_monitor

INPUT = ("scan", "finding", "block", "recover", "restore", "review", "finish")

if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "operation", choices=["init", "migrate", "begin", "sync", "reconcile", "status", "history", *INPUT]
    )
    parser.add_argument("--after", type=int, default=0)
    args = parser.parse_args()
    try:
        data = json.load(sys.stdin) if args.operation in INPUT else {"after": args.after}
        with open_monitor() as task:
            value = task.run(args.operation, data)
    except (ValueError, OSError) as error:
        sys.exit(str(error))
    print(json.dumps(value, ensure_ascii=False))
