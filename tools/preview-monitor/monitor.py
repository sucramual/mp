"""Project verified GitHub events from a private stream in the shared mp register."""

import fcntl
import hashlib
import json
import sqlite3
import sys
from contextlib import closing, contextmanager
from pathlib import Path

import collect
import evidence
import ledger
from settings import settings

SHARED = Path(__file__).resolve().parents[1] / "mp-assignments"
sys.path.append(str(SHARED))


@contextmanager
def open_monitor():
    from stream_client import open_stream
    from streams import grant

    cfg = settings()
    target = Path(grant(cfg.grant)["database"])
    files = [target, cfg.database, cfg.report, cfg.grant, cfg.database.parent / "baseline.md"]
    if len({p.resolve() for p in files}) != len(files):
        raise ValueError("Keep the shared register and preview files distinct.")
    with open_stream(cfg.grant) as call:
        yield Monitor(call)


class Monitor:
    def __init__(self, call):
        self.call = call

    def history(self):
        return self.call("read")["events"]

    def observations(self):
        view = ledger.Ledger(self.history())
        return view.runs, view.summary()["open"]

    def migrate(self):
        """Replay the archive before copying it as one batch. Refuse to combine different histories."""
        db = settings().database
        if db.is_symlink() or not db.is_file():
            raise ValueError("missing legacy ledger")
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
            conn.execute("BEGIN")
            rows = conn.execute("SELECT seq,at,kind,payload FROM events ORDER BY seq")
            events = [dict(seq=i, at=at, type=k, data=json.loads(d)) for i, at, k, d in rows]
            n = len(events)
            if events and events[0]["data"] == {"start": settings().start}:
                # The earliest pilot recorded only a date. Require an independently checked archive and target.
                pin = db.with_suffix(".migration.json")
                if (
                    not pin.is_file()
                    or pin.is_symlink()
                    or pin.stat().st_mode & 0o077
                    or conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
                    or json.loads(pin.read_bytes())
                    != dict(sha256=hashlib.sha256(db.read_bytes()).hexdigest(), target=settings().target())
                ):
                    raise ValueError("archive mismatch")
                events.append(dict(seq=n + 1, at=ledger.now(), type="TargetBound", data=settings().target()))
        original = ledger.Ledger(events)
        try:
            ledger.render(original.summary())
        except (KeyError, ValueError, TypeError, IndexError, OverflowError):
            raise ValueError("invalid archive") from None
        current = self.history()
        if current:
            ledger.Ledger(current)
            if current[:n] != events[:n] or (
                len(events) > n and (len(current) <= n or current[n]["type"] != "TargetBound")
            ):
                raise ValueError("conflicting migration")
        else:
            batch = [{k: v for k, v in event.items() if k != "seq"} for event in events]
            self.call("append", expected=0, events=batch)
            if self.history() != events:
                raise ValueError("migration verification failed")
        return dict(imported=n)

    def initialize(self):
        cfg = settings()
        if cfg.database.exists() or self.history():
            raise ValueError("ledger already exists")
        baseline = cfg.database.parent / "baseline.md"
        if cfg.report.exists() and not baseline.exists():
            baseline.write_text(cfg.report.read_text())
        self.call("append", expected=0, events=[dict(at=ledger.now(), type="PilotStarted", data=cfg.target())])
        return {"initialized": True}

    def scan(self, window=None):
        view = self.execute("status")
        start, end = (window.start, window.end) if window else (view["next_start"], ledger.now())
        if end > ledger.now() or start < settings().start:
            raise ValueError("outside pilot time range")
        try:
            data = collect.window(start, end, view["pending"])
        except ValueError:
            if not window and self.execute("status")["through"] < end:
                self.execute(
                    "block",
                    {
                        "source": "github",
                        "reason": "Incomplete GitHub Actions workflow read. Retry from the saved cutoff",
                    },
                )
            raise
        return self.execute("scan", ledger.Scan.model_validate(data).model_dump())

    def execute(self, op, data=None, *, verify=None):
        if op == "history":
            events = self.history()
            ledger.Ledger(events)
            after = data["after"]
            if after < 0:
                raise ValueError("invalid offset")
            return {"events": events[after : after + 100]}
        if verify:
            before = ledger.Ledger(self.history())
            check = {"finding": before.finding, "recover": before.recover}[op]
            if check(data, preview=True):
                verify(data)
            else:
                op = "status"
        # Serialize report publication across local tasks. Never hold the lock during a GitHub request.
        with settings().grant.open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            events = self.history()
            view = ledger.Ledger(events)
            if op == "begin":
                view.begin()
            elif op != "status":
                {
                    "scan": view.scan,
                    "finding": view.finding,
                    "recover": view.recover,
                    "block": view.block,
                    "restore": view.restore,
                    "review": view.review,
                    "finish": view.finish,
                }[op](data)
            if view.pending:
                self.call("append", expected=len(events), events=view.pending)
            status = view.summary()
            ledger.publish(status)
            return status

    def run(self, op, data):
        if op == "init":
            return self.initialize()
        if op == "migrate":
            return self.migrate()
        if op == "reconcile":
            return evidence.reconcile(self)
        if op in ("sync", "scan"):
            return self.scan(ledger.Window.model_validate(data) if op == "scan" else None)
        models = {
            "finding": ledger.Finding,
            "recover": ledger.Proof,
            "finish": ledger.AttemptResult,
            "block": ledger.Block,
            "restore": ledger.Restored,
            "review": ledger.Review,
        }
        if op in models:
            data = models[op].model_validate(data).model_dump()
        verify = {"finding": evidence.finding, "recover": evidence.recovery}.get(op)
        return self.execute(op, data, verify=verify)
