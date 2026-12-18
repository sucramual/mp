"""Mirror Matrix run state and accepted notes to one private stream per run."""

import datetime as dt
import fcntl
import json
import os
import re
import subprocess
from contextlib import contextmanager
from pathlib import Path

SERVER = Path.home() / ".local/bin/mp-assignments"


@contextmanager
def locked(folder: Path):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")


def managed(folder: Path) -> bool:
    return folder.parent.resolve() == (STATE / "matrix").resolve()


def grant(folder: Path) -> Path:
    return STATE / "mp-assignments/matrix" / f"{folder.name}.json"


def request(path: Path, tool: str, **args) -> dict:
    """Use the installed server's task mode. No network or provider credentials."""
    hello = dict(protocolVersion="2025-06-18", capabilities={}, clientInfo=dict(name="matrix", version="1"))
    packets = [
        dict(id=1, method="initialize", params=hello),
        dict(method="notifications/initialized"),
        dict(id=2, method="tools/call", params=dict(name=tool, arguments=args)),
    ]
    with subprocess.Popen([SERVER, "--task", path], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as p:
        assert p.stdin and p.stdout
        try:
            for packet in packets:
                print(json.dumps(dict(jsonrpc="2.0", **packet)), file=p.stdin, flush=True)
                if "id" in packet:
                    reply = json.loads(p.stdout.readline())
                    if reply.get("id") != packet["id"] or "result" not in reply:
                        raise ValueError("stream unavailable")
            result = reply["result"]
            if result.get("isError"):
                raise ValueError("stream: " + result["content"][0]["text"])
            return json.loads(result["content"][0]["text"])
        finally:
            p.stdin.close()


class Stream:
    def __init__(self, folder: Path, *, create=False):
        if not managed(folder) or folder.is_symlink():
            raise ValueError("use the durable Matrix run folder")
        self.path = grant(folder)
        if create and not self.path.exists():
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,73}", folder.name):
                raise ValueError("invalid stream id")
            result = subprocess.run(
                [SERVER, "enroll", "--stream", "matrix-" + folder.name, "--grant", self.path], stdout=subprocess.DEVNULL
            )
            if result.returncode:
                raise ValueError("cannot enroll Matrix stream")
        if not self.path.is_file() or json.loads(self.path.read_text())["stream"] != "matrix-" + folder.name:
            raise ValueError("missing or mismatched Matrix stream")
        history = request(self.path, "mp_stream_read")
        self.version = history["version"]
        self.run = {}
        self.notes = {}
        for event in history["events"]:
            value = json.loads(event["data"])
            if event["type"] == "RunSaved":
                self.run = value
            elif event["type"] == "HandoffAccepted":
                self.notes[value["status"]["id"]] = value
            else:
                raise ValueError("unknown Matrix stream event")
        if create and self.version:
            raise ValueError("already initialized")
        if not create and (not self.run or self.run["run"] != folder.name):
            raise ValueError("missing or mismatched Matrix run")

    def append(self, kind, data):
        event = dict(at=dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), type=kind, data=json.dumps(data))
        self.version = request(self.path, "mp_stream_append", expected=self.version, events=[event])["version"]


def tracked(folder: Path) -> bool:
    if managed(folder) and grant(folder).exists():
        return True
    path = folder / ".run"
    return path.exists() and "outstanding" in json.loads(path.read_text())
