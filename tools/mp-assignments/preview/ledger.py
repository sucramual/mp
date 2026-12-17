"""The event stream is authoritative for this pilot's commitments. Replay has no side effects."""

import hashlib
import json
import os
import sqlite3
import tempfile
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field
from settings import settings

Stamp = Annotated[str, Field(pattern=r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")]
SHA = Annotated[str, Field(pattern="^[a-f0-9]{40}$")]
Positive = Annotated[int, Field(gt=0, strict=True)]
Count = Annotated[int, Field(ge=0, strict=True)]
Note = Annotated[str, Field(min_length=1, max_length=420, pattern=r"^[^\r\n]+$")]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Run(Record):
    id: Positive
    attempt: Positive
    created: Stamp
    updated: Stamp
    state: Literal["success", "failure", "cancelled", "pending", "other", "skipped"]


class Scan(Record):
    start: Stamp
    end: Stamp
    total: Count
    skipped: Count
    runs: list[Run]


class Window(Record):
    start: Stamp
    end: Stamp


class Finding(Record):
    run: Positive
    attempt: Positive
    job: Positive
    kind: Literal["rate_limit", "revision", "rejected", "defect", "unknown"]
    evidence: Note
    next_step: Note
    pr: Positive | None = None
    sha: SHA | None = None
    refusal_comment: Positive | None = None


class Proof(Record):
    run: Positive
    attempt: Positive
    pr: Positive
    sha: SHA
    success: Positive
    success_attempt: Positive
    published_job: Positive
    checked_job: Positive
    ready_comment: Positive


class Block(Record):
    source: Literal["github", "slack", "worker"]
    reason: Note


class Restored(Record):
    source: Literal["slack", "worker"]
    evidence: Note


class Review(Record):
    through: Stamp
    intervention: Literal["none", "needed", "unknown"]
    note: Note


class Intervention(Record):
    id: Note
    need: Note
    state: Literal["received", "pending"]
    remove: Note


class Escalation(Record):
    id: Note
    action: Note
    decision: Literal["automatic", "marcus", "denied", "pending", "unknown"]


class Recovery(Record):
    id: Note
    problem: Note
    action: Note
    proof: Note


class AttemptResult(Record):
    attempt: Positive
    outcome: Literal["completed", "blocked"]
    note: Note
    human_interventions: list[Intervention] | None
    permission_escalations: list[Escalation] | None
    autonomous_recoveries: list[Recovery] | None


# These are counting rules. The event sequence number is independent.
METRICS_VERSION = "v0.1"
UNVERSIONED = "unversioned"
METRICS = ("human_interventions", "permission_escalations", "autonomous_recoveries")


def evidence_counts(result):
    return {k: len(result[k]) if result.get(k) is not None else None for k in METRICS}


def attempt_counts(entry):
    result = entry["result"] or {}
    # Older attempts stored the evidence lists only. Never relabel them on replay.
    return result["counts"] if "counts" in result else evidence_counts(result)


def grouped_metrics(entries):
    groups = {}
    for entry in entries:
        group = groups.setdefault(
            entry["metrics_version"],
            dict(outcomes={}, counts=dict.fromkeys(METRICS), unknown=dict.fromkeys(METRICS, 0)),
        )
        outcome = (entry["result"] or {}).get("outcome", "unfinished")
        group["outcomes"][outcome] = group["outcomes"].get(outcome, 0) + 1
        for key, value in attempt_counts(entry).items():
            if value is None:
                group["unknown"][key] += 1
            else:
                group["counts"][key] = (group["counts"][key] or 0) + value
    return groups


def now():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


class Ledger:
    def __init__(self, con):
        self.con = con
        self.version = 0
        self.runs = {}
        self.failures = {}
        self.findings = {}
        self.proofs = {}
        self.blocks = {}
        self.reviews = {}
        self.attempts = {}
        self.last_scan = self.last_review = 0
        self.through = settings().start
        self.requests = set()
        for seq, kind, encoded in con.execute("SELECT seq,kind,payload FROM events ORDER BY seq"):
            if seq != self.version + 1:
                raise ValueError("broken event sequence")
            self.apply(kind, json.loads(encoded))
        if not self.version:
            raise ValueError("missing initialization event")

    def apply(self, kind, data):
        if self.version == 0:
            if kind != "PilotStarted":
                raise ValueError("missing initialization event")
            # The original pilot saved only its initial coverage timestamp.
            if data != {"start": settings().start} and data != settings().target():
                raise ValueError("preview target mismatch")
            self.through = data["start"]
        elif kind == "RunObserved":
            self.runs[data["id"]] = data
            if data["state"] in ("failure", "other"):
                self.failures[data["id"], data["attempt"]] = data
        elif kind == "ScanCompleted":
            self.through = data["end"]
            self.last_scan = self.version + 1
            self.requests.add(data["digest"])
            self.blocks.pop("github", None)
        elif kind == "FindingRecorded":
            self.findings[data["run"], data["attempt"]] = data
        elif kind == "RecoveryVerified":
            self.proofs[data["run"], data["attempt"]] = data
        elif kind == "SourceBlocked":
            self.blocks[data["source"]] = data["reason"]
        elif kind == "SourceRestored":
            self.blocks.pop(data["source"], None)
        elif kind == "ReviewRecorded":
            self.reviews[data["through"]] = {"metrics_version": UNVERSIONED, **data}
            self.last_review = self.version + 1
        elif kind == "AttemptStarted":
            self.attempts[self.version + 1] = dict(
                day=data["day"], result=None, metrics_version=data.get("metrics_version", UNVERSIONED)
            )
        elif kind == "AttemptFinished":
            entry = self.attempts[data["attempt"]]
            if data.get("metrics_version", UNVERSIONED) != entry["metrics_version"]:
                raise ValueError("attempt metrics version mismatch")
            entry["result"] = data
        else:
            raise ValueError(f"unrecognized event {kind}")
        self.version += 1

    def emit(self, kind, data):
        self.con.execute("INSERT INTO events(at,kind,payload) VALUES (?,?,?)", (now(), kind, encode(data)))
        self.apply(kind, data)

    def scan(self, data):
        start, end = data["start"], data["end"]
        runs = sorted(data["runs"], key=lambda x: x["id"])
        digest = hashlib.sha256(encode(dict(data, runs=runs)).encode()).hexdigest()
        if digest in self.requests:
            return
        if start > self.through:
            raise ValueError("coverage gap before scan")
        if end < self.through or end < start or end > now():
            raise ValueError("stale or future scan")
        for stamp in (start, end):
            datetime.fromisoformat(stamp)
        if len(runs) + data["skipped"] != data["total"]:
            raise ValueError("incomplete page set")
        ids = {r["id"] for r in runs}
        if len(ids) != len(runs):
            raise ValueError("duplicate run in scan")
        for old in self.runs.values():
            if (
                old["state"] != "skipped"
                and (old["created"] >= start or old["state"] == "pending")
                and old["id"] not in ids
            ):
                raise ValueError("incomplete overlap or missing pending run")
        for r in runs:
            for stamp in (r["created"], r["updated"]):
                datetime.fromisoformat(stamp)
            if not start <= r["created"] <= end or not r["created"] <= r["updated"] <= now():
                raise ValueError("run outside scan interval")
            old = self.runs.get(r["id"])
            if old == r:
                continue
            if old:
                if old["created"] != r["created"] or old["attempt"] > r["attempt"] or old["updated"] > r["updated"]:
                    raise ValueError("stale observation")
                if old["attempt"] == r["attempt"] and old["state"] not in ("pending", r["state"]):
                    raise ValueError("conflicting final result")
            self.emit("RunObserved", r)
        self.emit("ScanCompleted", {k: v for k, v in data.items() if k != "runs"} | {"digest": digest})

    def finding(self, data, *, preview=False):
        key = data["run"], data["attempt"]
        r = self.failures.get(key)
        if not r:
            raise ValueError("stale finding or no failed run")
        if data["kind"] == "rejected" and not (data["pr"] and data["sha"] and data["refusal_comment"]):
            raise ValueError("refusal requires PR, full reviewed SHA and comment")
        old = self.findings.get(key)
        if old == data:
            return
        if old and old["kind"] != "unknown":
            raise ValueError("stale or already classified finding")
        if preview:
            return True
        self.emit("FindingRecorded", data)

    def recover(self, data, *, preview=False):
        key = data["run"], data["attempt"]
        f = self.findings.get(key)
        passed = self.runs.get(data["success"])
        failed = self.failures.get(key)
        if (
            not f
            or f["kind"] != "rejected"
            or not passed
            or not failed
            or failed["attempt"] != data["attempt"]
            or passed["state"] != "success"
            or passed["attempt"] != data["success_attempt"]
            or passed["created"] < failed["created"]
            or f["pr"] != data["pr"]
            or f["sha"] != data["sha"]
            or data["checked_job"] == data["published_job"]
        ):
            raise ValueError("recovery evidence mismatch")
        old = self.proofs.get(key)
        if old:
            if old == data:
                return
            if self.current_proof(old):
                raise ValueError("conflicting receipt")
        if preview:
            return True
        self.emit("RecoveryVerified", data)

    def current_proof(self, proof):
        passed = self.runs[proof["success"]]
        return passed["attempt"] == proof["success_attempt"] and passed["state"] == "success"

    def block(self, data):
        if self.blocks.get(data["source"]) != data["reason"]:
            self.emit("SourceBlocked", data)

    def restore(self, data):
        if data["source"] in self.blocks:
            self.emit("SourceRestored", data)

    def review(self, data):
        old = self.reviews.get(data["through"])
        if old and old == dict(data, metrics_version=old["metrics_version"]):
            return
        if data["through"] != self.through or not self.requests:
            raise ValueError("stale review cutoff")
        if old:
            raise ValueError("conflicting review")
        if self.blocks or any(i["kind"] in ("unreviewed", "unknown") for i in self.summary()["open"]):
            raise ValueError("blocked source or unreviewed failure")
        active = next(reversed(self.attempts.values()), None)
        version = active["metrics_version"] if active and active["result"] is None else METRICS_VERSION
        self.emit("ReviewRecorded", dict(data, metrics_version=version))

    def begin(self):
        # The existing schedule has one wake per Tokyo calendar day.
        day = (datetime.fromisoformat(now()) + timedelta(hours=9)).date().isoformat()
        if not self.attempts or next(reversed(self.attempts.values()))["day"] < day:
            self.emit("AttemptStarted", {"day": day, "metrics_version": METRICS_VERSION})

    def finish(self, data):
        key = data["attempt"]
        if key != next(reversed(self.attempts), None):
            raise ValueError("stale attempt")
        entry = self.attempts[key]
        old = entry["result"]
        if old is not None:
            # Compare the original request, excluding the server's receipt fields.
            if {k: v for k, v in old.items() if k not in ("metrics_version", "counts")} != data:
                raise ValueError("conflicting attempt result")
            return
        for metric in METRICS:
            entries = data[metric] or []
            if len({e["id"] for e in entries}) != len(entries):
                raise ValueError(f"duplicate ID in {metric}")
        people = data["human_interventions"]
        permissions = data["permission_escalations"] or []
        if any(p["decision"] == "marcus" for p in permissions) and not any(
            h["state"] == "received" for h in people or []
        ):
            raise ValueError("manual permission requires a human intervention")
        if data["outcome"] == "completed":
            if not key < self.last_scan < self.last_review or self.blocks or self.through not in self.reviews:
                raise ValueError("completed attempt requires a fresh scan and review")
            expected = "unknown" if people is None else ("needed" if people else "none")
            if self.reviews[self.through]["intervention"] != expected:
                raise ValueError("intervention disagrees with the current review")
            if any(h["state"] == "pending" for h in people or []):
                raise ValueError("pending intervention requires a blocked result")
        self.emit("AttemptFinished", dict(data, metrics_version=entry["metrics_version"], counts=evidence_counts(data)))

    def latest_attempt(self):
        if not self.attempts:
            return None
        key = next(reversed(self.attempts))
        entry = self.attempts[key]
        result = entry["result"] or {"attempt": key, "outcome": "unfinished"}
        return dict(
            result,
            first=len(self.attempts) == 1,
            day=entry["day"],
            metrics_version=entry["metrics_version"],
            counts=attempt_counts(entry),
        )

    def summary(self):
        open_items, pending, cases, counts, receipts = [], [], {}, Counter(), []
        for rid, r in sorted(self.runs.items()):
            key = rid, r["attempt"]
            f = self.findings.get(key)
            state = r["state"]
            if state == "skipped":
                continue
            counts["rejected" if f and f["kind"] == "rejected" else state] += 1
            if state == "pending":
                pending.append(rid)
        # A rerun changes counts. Earlier failures still need their own evidence.
        for key, r in sorted(self.failures.items(), reverse=True):
            rid = r["id"]
            f = self.findings.get(key)
            if not f:
                open_items.append(
                    dict(
                        run=rid, attempt=r["attempt"], kind="unreviewed", next_step="Inspect failed jobs and evidence."
                    )
                )
            elif f["kind"] in ("revision", "rate_limit"):
                cases.setdefault(f["kind"], []).append((r["updated"], f))
            elif key in self.proofs:
                p = self.proofs[key]
                if self.current_proof(p):
                    receipts.append(p)
                else:
                    open_items.append(f | {"next_step": "Recheck the changed recovery attempt."})
            else:
                open_items.append(f)
        quiet = []
        unknown = any(x["kind"] in ("unreviewed", "unknown") for x in open_items)
        for kind, entries in sorted(cases.items()):
            stamp, latest = max(entries, key=lambda pair: (pair[0], pair[1]["run"]))
            until = (datetime.fromisoformat(stamp) + timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
            if self.through >= until and not (unknown or pending or self.blocks):
                quiet.append(kind)
            else:
                open_items.append(latest | {"check_until": until, "runs": [f["run"] for _, f in entries]})
        previous = datetime.fromisoformat(self.through) - timedelta(days=1)
        start = max(settings().start, previous.strftime("%Y-%m-%dT%H:%M:%SZ"))
        if pending:
            start = min(start, *(self.runs[rid]["created"] for rid in pending))
        by_version = {}
        for review in self.reviews.values():
            by_version.setdefault(review["metrics_version"], Counter())[review["intervention"]] += 1
        by_version = {version: dict(totals) for version, totals in by_version.items()}
        return dict(
            version=self.version,
            through=self.through,
            next_start=start,
            counts=dict(counts),
            pending=pending,
            open=open_items,
            blocks=self.blocks,
            quiet=quiet,
            recovered=len(receipts),
            receipts=receipts,
            metrics_version=METRICS_VERSION,
            metrics_by_version=grouped_metrics(self.attempts.values()),
            reviews=by_version.get(METRICS_VERSION, {}),
            reviews_by_version=by_version,
            attempt_count=len(self.attempts),
            last_attempt=self.latest_attempt(),
            unfinished_days=[v["day"] for v in self.attempts.values() if not v["result"]],
            last_review=next(reversed(self.reviews.values()), None),
        )


def render(view):
    import html

    repo = settings().repo_url

    def safe(text):
        return html.escape(text).replace("[", "［").replace("]", "］").replace("`", "′")

    def link(run):
        return f"[{run}]({repo}/actions/runs/{run})"

    labels = {
        "success": "passed",
        "failure": "failed",
        "rejected": "rejected",
        "pending": "pending",
        "cancelled": "cancelled",
        "other": "other",
    }
    rows = [
        "# Preview reliability",
        "",
        f"**GitHub coverage through {view['through']}** · Event {view['version']} · Owner · mp",
        "",
        "## GitHub run results",
        "",
        " · ".join(f"{view['counts'][k]} {v}" for k, v in labels.items() if k in view["counts"]) or "No runs recorded.",
        "",
        "Each run counts once at its latest observed attempt. The counts exclude skipped runs. "
        "A rejected request is separate from a service failure.",
        "",
        "## Outstanding work",
        "",
    ]
    for src, reason in view["blocks"].items():
        rows.append(f"- **{src} blocked** · {safe(reason)}. Recheck on the next daily wake.")
    for item in view["open"]:
        ids = ", ".join(link(i) for i in item.get("runs", [item["run"]]))
        rows += [f"### {item['kind'].replace('_', ' ').title()} · {ids}", ""]
        if item.get("job"):
            rows += [
                f"[Job {item['job']}]({repo}/actions/runs/{item['run']}/job/{item['job']}) · Attempt {item['attempt']}",
                "",
            ]
        if item.get("evidence"):
            rows += [safe(item["evidence"]), ""]
        rows += ["**Next daily check** · " + safe(item["next_step"]), ""]
        if "check_until" in item:
            rows += [f"Watch through {item['check_until']}.", ""]
    if not (view["blocks"] or view["open"] or view["pending"]):
        rows.append("No open checks.")
    if view["pending"]:
        rows += ["Pending runs · " + ", ".join(map(link, view["pending"]))]
    for kind in view["quiet"]:
        rows += [f"- {kind} · Seven days without recurrence, cause unresolved."]
    rows += ["", "## Unattended checks", ""]
    attempt = view["last_attempt"]
    if not attempt:
        rows += [
            f"Metrics {view['metrics_version']} · Awaiting the first scheduled check. "
            "Setup and historical matches are excluded."
        ]
    else:
        rows += [
            f"**{attempt['day']} JST · {attempt['outcome']}** · Check {view['attempt_count']} · "
            f"Metrics {attempt['metrics_version']}",
            "",
            safe(attempt.get("note", "No final result recorded.")),
            "",
            "| Measure | Count |",
            "| --- | ---: |",
        ]
        for key, label in zip(
            METRICS,
            ("Decisions or actions needed from Marcus", "Permission escalations", "Problems mp resolved independently"),
            strict=True,
        ):
            n = attempt["counts"][key]
            rows.append(f"| {label} | {n if n is not None else 'unknown'} |")
        rows.append("")
        for h in attempt.get("human_interventions") or []:
            rows.append(f"- **Marcus · {h['state']}** · {safe(h['need'])} · Proposed change · {safe(h['remove'])}")
        for p in attempt.get("permission_escalations") or []:
            rows.append(f"- **Permission · {p['decision']}** · {safe(p['action'])}")
        for r in attempt.get("autonomous_recoveries") or []:
            rows.append(f"- **Recovered** · {safe(r['problem'])} · {safe(r['action'])} · {safe(r['proof'])}")
        if view["unfinished_days"]:
            rows += ["", "Checks without a final result · " + ", ".join(view["unfinished_days"])]
    if review := view["last_review"]:
        rows += [
            "",
            "## Pilot follow-through",
            "",
            f"Last review through {review['through']} · Metrics {review['metrics_version']} · {safe(review['note'])}",
            "",
            "| Metrics | Reviews without Marcus | Needed Marcus | Involvement unknown |",
            "| --- | ---: | ---: | ---: |",
        ]
        for version, totals in view["reviews_by_version"].items():
            rows.append(
                f"| {version} | {totals.get('none', 0)} | {totals.get('needed', 0)} | {totals.get('unknown', 0)} |"
            )
        rows += ["", "These counts cover reviews. They do not measure who triggered a preview."]
    rows += ["", "## Matched recoveries", ""]
    for p in view["receipts"]:
        url = f"{repo}/actions/runs/{p['success']}/job"
        rows.append(
            f"- PR [#{p['pr']}]({repo}/pull/{p['pr']}#issuecomment-{p['ready_comment']}) · "
            f"{link(p['run'])} → {link(p['success'])} · reviewed commit `{p['sha'][:12]}` · "
            f"[publish]({url}/{p['published_job']}) · [URL check]({url}/{p['checked_job']})"
        )
    rows += [
        "",
        "Claude owns repairs. Codex follows cases and verifies results. A quiet watch does not establish a repair.",
        "",
    ]
    return "\n".join(rows)


def publish(view):
    report = settings().report
    body = render(view)
    if report.exists() and report.read_text() == body:
        return
    report.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=report.parent, delete=False) as f:
        f.write(body)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, report)


def initialize():
    cfg = settings()
    database, report = cfg.database, cfg.report
    database.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if database.exists():
        raise ValueError("ledger already exists")
    baseline = database.parent / "baseline.md"
    if report.exists() and not baseline.exists():
        baseline.write_text(report.read_text())
    with closing(sqlite3.connect(database)) as con, con:
        con.executescript("""
            CREATE TABLE events(seq INTEGER PRIMARY KEY, at TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL);
            CREATE TRIGGER immutable_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT,'append only'); END;
            CREATE TRIGGER immutable_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT,'append only'); END;
        """)
        con.execute("INSERT INTO events VALUES (1,?,?,?)", (now(), "PilotStarted", encode(cfg.target())))
    return {"initialized": True}


def execute(op, data=None, *, verify=None):
    database = settings().database
    if not database.is_file():
        raise ValueError("missing ledger, restore it before continuing")
    with closing(sqlite3.connect(database.as_uri() + "?mode=rw", uri=True, timeout=15)) as con:
        if op == "history":
            Ledger(con)  # Check the target and event sequence before returning any page.
            recs = con.execute(
                "SELECT seq,at,kind,payload FROM events WHERE seq>? ORDER BY seq LIMIT 100", (data["after"],)
            )
            return {"events": [dict(seq=i, at=t, type=k, data=json.loads(d)) for i, t, k, d in recs]}
        if verify:
            before = Ledger(con)
            check = {"finding": before.finding, "recover": before.recover}[op]
            if check(data, preview=True):
                verify(data)
            else:
                op = "status"
        with con:
            con.execute("BEGIN IMMEDIATE")
            ledger = Ledger(con)
            if op == "begin":
                ledger.begin()
            elif op != "status":
                {
                    "scan": ledger.scan,
                    "finding": ledger.finding,
                    "recover": ledger.recover,
                    "block": ledger.block,
                    "restore": ledger.restore,
                    "review": ledger.review,
                    "finish": ledger.finish,
                }[op](data)
        # A crash after commit can leave only the derived report stale. Serialize rebuilds too.
        with con:
            con.execute("BEGIN IMMEDIATE")
            view = Ledger(con).summary()
            publish(view)
            return view


def observations():
    """Read only the local run observations for a reconciliation pass."""
    with closing(sqlite3.connect(settings().database.as_uri() + "?mode=ro", uri=True)) as con:
        ledger = Ledger(con)
        return ledger.runs, ledger.summary()["open"]
