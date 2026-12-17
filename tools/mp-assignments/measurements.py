"""Metrics v0.1. Validate observations before the ledger accepts them."""

from collections import Counter
from datetime import UTC, datetime

from capture import utc

PIN = dict(metrics_version="v0.1", error_categories_version="v0.1")
KINDS = ("technical", "additional", "other", "scheduled")
OUTCOMES = ("Unattended", "Assisted", "Missed", "Blocked", "Unfinished", "Unknown")
ERRORS = ("Authentication", "Authorization", "Information", "Judgment", "Execution", "Verification", "Continuity")
MEASURES = dict(answered="H", pending="H", human="H", permissions="P", recoveries="R")


def now():
    return utc(datetime.now(UTC).isoformat())


def require(cond, why):
    if not cond:
        raise ValueError(why)


def stamps(db, key):
    sessions = {db["signals"][key]["session"]}
    sessions.update(db["signals"][k]["session"] for k, v in db["reviews"].items() if v.get("parent") == key)
    return {s: db["versions"].get(s) for s in sorted(sessions)}


def text(v):
    return isinstance(v, str) and bool(v.strip())


def apply(db, changes):
    require(isinstance(changes, list) and changes, "expected a nonempty JSON array")
    reviews = db["reviews"]
    touched = set()
    for c in changes:
        i = c["id"]
        k = c["kind"]
        require(text(c.get("evidence")), "supply evidence for " + i)
        require(i not in touched, "duplicate ID in batch")
        touched.add(i)
        if k in ("gap", "resolved"):
            require(set(c) == {"id", "kind", "evidence"}, "invalid gap fields")
            require(
                i.startswith("gap-") and k == "gap" or k == "resolved" and i in db["missed"], "unknown schedule gap"
            )
            db["missed"][i] = dict(kind=k, evidence=c["evidence"], at=now())

            continue
        require(i in db["signals"], "unknown input ID " + i)
        s = db["signals"][i]
        require(k in KINDS + ("continue", "exclude"), "unknown kind")
        base = {"id", "kind", "evidence"}
        if i in reviews:
            require(
                k == reviews[i]["kind"] and c.get("parent") == reviews[i].get("parent"), "start classification locked"
            )
        if k == "continue":
            base.add("parent")
            require(c.get("parent") in reviews and reviews[c["parent"]]["kind"] in KINDS, "unknown parent")
            require(db["signals"][c["parent"]]["at"] <= s["at"], "parent must start first")
        if k in KINDS:
            base.update(
                (
                    "goal",
                    "outcome",
                    "proof",
                    "answered",
                    "pending",
                    "permissions",
                    "recoveries",
                    "complete",
                    "errors",
                    "silent",
                    "deadline",
                    "intake",
                    "correction",
                )
            )
            require(text(c.get("goal")) and c.get("outcome") in OUTCOMES, "missing goal or invalid outcome")
            if k == "technical":
                require(
                    not s["earlier_thread"] and s["signal"] == "request",
                    "use additional or scheduled for an existing thread or schedule",
                )
                require(
                    not any(
                        key != i and row["kind"] == "technical" and db["signals"][key]["session"] == s["session"]
                        for key, row in reviews.items()
                    ),
                    "one primary per originating thread",
                )
            complete = c.get("complete", "")
            require(isinstance(complete, str) and set(complete) <= set("HPR"), "invalid coverage")
            for field in ("answered", "pending", "permissions", "recoveries", "errors"):
                require(isinstance(c.get(field, []), list), "expected list for " + field)
            require(set(c.get("errors", [])) <= set(ERRORS), "unknown error category")
            human = c.get("answered", []) + c.get("pending", [])
            if i in reviews:
                previous = reviews[i]
                prior_people = len(previous.get("answered", [])) + len(previous.get("pending", []))
                if not text(c.get("correction")):
                    require(
                        len(human) >= prior_people and len(c.get("answered", [])) >= len(previous.get("answered", [])),
                        "lost observations of human involvement",
                    )
                    for key in ("permissions", "recoveries", "errors"):
                        c.setdefault(key, previous.get(key, []))
                        require(all(value in c[key] for value in previous.get(key, [])), "lost observations of " + key)
            for events in (human, c.get("permissions", [])):
                require(all(text(e) for e in events) and len(set(events)) == len(events), "duplicate or empty evidence")
            for r in c.get("recoveries", []):
                require(
                    isinstance(r, dict) and all(text(r.get(a)) for a in ("problem", "action", "verification")),
                    "recovery needs problem, action and verification",
                )
            require(
                len({r["problem"] for r in c.get("recoveries", [])}) == len(c.get("recoveries", [])),
                "duplicate recovery",
            )
            if c["outcome"] in ("Unattended", "Assisted"):
                require(text(c.get("proof")), "verified result needs proof")
                if c["outcome"] == "Unattended":
                    require(
                        "H" in complete and not human, "unattended needs complete human coverage and no interventions"
                    )
                else:
                    require(human, "assisted needs intervention evidence")
            require(c.get("silent", "unknown") in ("yes", "no", "unknown"), "invalid silent failure")
            if c.get("silent", "unknown") != "unknown":
                require(text(c.get("deadline")), "missing deadline evidence")
            if i in reviews:
                require(c["goal"] == reviews[i]["goal"], "original goal is locked")
        require(not set(c) - base, "unrecognized fields " + str(set(c) - base))
        reviews[i] = c
    for i in sorted(touched & reviews.keys()):
        c = reviews[i]
        if k_is_start(c):
            c["checked"] = stamps(db, i)


def k_is_start(row):
    return row["kind"] in KINDS


def summarize(rows):
    n = len(rows)
    outcomes = Counter(r["outcome"] for r in rows)
    result = dict(
        started=n,
        outcomes={k: outcomes[k] for k in OUTCOMES},
        providers=dict(Counter(r["provider"] for r in rows)),
        rate=outcomes["Unattended"] / n if n else None,
        silent_failures=dict(Counter(r.get("silent", "unknown") for r in rows)),
    )
    for name, code in MEASURES.items():
        complete = sum(code in r.get("complete", "") for r in rows)
        count = sum(
            len(r.get(field, [])) for r in rows for field in (["answered", "pending"] if name == "human" else [name])
        )
        result[name] = dict(
            minimum=count if count or (complete == n and n) else None, complete=complete, unknown=n - complete
        )
    return result


def status(db):
    rows = []
    pending = []
    changed = []
    for i, s in sorted(db["signals"].items(), key=lambda p: (p[1]["at"], p[0])):
        r = db["reviews"].get(i)
        if not r:
            pending.append({k: s[k] for k in ("id", "provider", "at", "signal", "earlier_thread", "task")})
        elif k_is_start(r):
            rows.append({**s, **r})
            if r["checked"] != stamps(db, i):
                changed.append(i)
    technical = [r for r in rows if r["kind"] == "technical"]
    cohort = technical[:20]
    members = [r["id"] for r in cohort]
    if db.get("reported"):
        old = db["reported"]["members"]
        if old != members:
            if "Late discovery changes the first 20" not in db["gaps"]:
                db["gaps"].append("Late discovery changes the first 20")
            cohort = [next(r for r in rows if r["id"] == i) for i in old]
            members = old
    ready = (
        len(cohort) == 20
        and not db["gaps"]
        and not pending
        and not (set(changed) & set(members))
        and not db.get("reported")
    )
    m = summarize(cohort)

    return dict(
        **PIN,
        after=db["after"],
        as_of=db.get("scanned"),
        all=summarize(rows),
        comparison=m,
        members=members,
        ready=bool(ready),
        reported=db.get("reported"),
        pending=pending,
        changed=changed,
        gaps=db["gaps"],
        kinds=dict(Counter(r["kind"] for r in rows)),
    )
