//! Metrics v0.1. Validate observations before the ledger accepts them.
use crate::Result;
use chrono::{SecondsFormat, Utc};
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};

const KINDS: &[&str] = &["technical", "additional", "other", "scheduled"];
const OUTCOMES: &[&str] = &[
    "Unattended",
    "Assisted",
    "Missed",
    "Blocked",
    "Unfinished",
    "Unknown",
];
const ERRORS: &[&str] = &[
    "Authentication",
    "Authorization",
    "Information",
    "Judgment",
    "Execution",
    "Verification",
    "Continuity",
];
const START_FIELDS: &[&str] = &[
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
];

pub fn now() -> String {
    Utc::now().to_rfc3339_opts(SecondsFormat::Micros, true)
}

pub fn pin() -> Value {
    json!({"metrics_version":"v0.1", "error_categories_version":"v0.1"})
}

fn text(v: &Value) -> bool {
    v.as_str().is_some_and(|s| !s.trim().is_empty())
}

fn field<'a>(v: &'a Value, name: &str) -> &'a str {
    v[name].as_str().unwrap_or_default()
}

fn items<'a>(v: &'a Value, name: &str) -> &'a [Value] {
    v[name].as_array().map_or(&[], Vec::as_slice)
}

fn is_start(row: &Value) -> bool {
    KINDS.contains(&field(row, "kind"))
}

pub fn stamps(db: &Value, key: &str) -> Value {
    let mut checked = json!({});
    let mut add = |id: &str| {
        let session = field(&db["signals"][id], "session");
        checked[session] = db["versions"][session].clone();
    };
    add(key);
    for (id, review) in db["reviews"].as_object().into_iter().flatten() {
        if review["parent"] == key {
            add(id);
        }
    }
    checked
}

fn human(row: &Value) -> usize {
    items(row, "answered").len() + items(row, "pending").len()
}

fn validate_evidence<'a>(events: impl Iterator<Item = &'a Value>) -> Result<()> {
    let mut seen = BTreeSet::new();
    for event in events {
        if !text(event) || !seen.insert(event.as_str()) {
            return Err("duplicate or empty evidence".into());
        }
    }
    Ok(())
}

fn validate_start(row: &mut Value, old: &Value) -> Result<()> {
    let coverage = match row.get("complete") {
        None => "",
        Some(v) => v.as_str().ok_or("invalid coverage")?,
    };
    if !coverage.chars().all(|c| "HPR".contains(c)) {
        return Err("invalid coverage".into());
    }
    let covered = coverage.contains('H');
    for key in ["answered", "pending", "permissions", "recoveries", "errors"] {
        if row.get(key).is_some_and(|v| !v.is_array()) {
            return Err(format!("expected list for {key}"));
        }
    }
    if items(row, "errors")
        .iter()
        .any(|e| !ERRORS.contains(&e.as_str().unwrap_or_default()))
    {
        return Err("unknown error category".into());
    }
    if !old.is_null() && !text(&row["correction"]) {
        if human(row) < human(old) || items(row, "answered").len() < items(old, "answered").len() {
            return Err("lost observations of human involvement".into());
        }
        for key in ["permissions", "recoveries", "errors"] {
            if row.get(key).is_none() {
                row[key] = json!(items(old, key));
            }
            if !items(old, key).iter().all(|v| items(row, key).contains(v)) {
                return Err(format!("lost observations of {key}"));
            }
        }
    }
    validate_evidence(items(row, "answered").iter().chain(items(row, "pending")))?;
    validate_evidence(items(row, "permissions").iter())?;
    let recoveries = items(row, "recoveries");
    if recoveries.iter().any(|r| {
        ["problem", "action", "verification"]
            .iter()
            .any(|k| !text(&r[*k]))
    }) {
        return Err("recovery needs problem, action and verification".into());
    }
    let mut problems = BTreeSet::new();
    if recoveries
        .iter()
        .any(|r| !problems.insert(field(r, "problem")))
    {
        return Err("duplicate recovery".into());
    }
    match field(row, "outcome") {
        "Unattended" | "Assisted" if !text(&row["proof"]) => {
            return Err("verified result needs proof".into());
        }
        "Unattended" if !covered || human(row) != 0 => {
            return Err("unattended needs complete human coverage and no interventions".into());
        }
        "Assisted" if human(row) == 0 => return Err("assisted needs intervention evidence".into()),
        _ => {}
    }
    match row.get("silent").map_or(Some("unknown"), Value::as_str) {
        Some("unknown") => {}
        Some("yes" | "no") => {
            if !text(&row["deadline"]) {
                return Err("missing deadline evidence".into());
            }
        }
        _ => return Err("invalid silent failure".into()),
    }
    if !old.is_null() && row["goal"] != old["goal"] {
        return Err("original goal is locked".into());
    }
    Ok(())
}

pub fn apply(db: &mut Value, changes: &Value) -> Result<()> {
    let changes = changes
        .as_array()
        .filter(|a| !a.is_empty())
        .ok_or("expected a nonempty JSON array")?;
    let mut touched = BTreeSet::new();
    // A continuation can refer to a start earlier in this batch. Publish only a valid batch.
    let mut reviews = db["reviews"].clone();
    let mut gaps = json!({});
    for change in changes {
        let id = change["id"].as_str().ok_or("'id'")?;
        let kind = change
            .get("kind")
            .ok_or("'kind'")?
            .as_str()
            .unwrap_or_default();
        if !text(&change["evidence"]) {
            return Err(format!("supply evidence for {id}"));
        }
        if !touched.insert(id) {
            return Err("duplicate ID in batch".into());
        }
        let keys = change.as_object().ok_or("invalid review")?.keys();
        if matches!(kind, "gap" | "resolved") {
            if keys.len() != 3 {
                return Err("invalid gap fields".into());
            }
            if !(kind == "gap" && id.starts_with("gap-")
                || kind == "resolved" && db["missed"].get(id).is_some())
            {
                return Err("unknown schedule gap".into());
            }
            gaps[id] = json!({"kind":kind,"evidence":change["evidence"],"at":now()});
            continue;
        }
        let signal = db["signals"]
            .get(id)
            .ok_or_else(|| format!("unknown input ID {id}"))?;
        if !is_start(change) && !matches!(kind, "continue" | "exclude") {
            return Err("unknown kind".into());
        }
        let old = &reviews[id];
        if !old.is_null() && (old["kind"] != kind || old["parent"] != change["parent"]) {
            return Err("start classification locked".into());
        }
        let mut row = change.clone();
        let extra = match kind {
            "continue" => {
                let parent = change["parent"].as_str().ok_or("unknown parent")?;
                if !is_start(&reviews[parent]) {
                    return Err("unknown parent".into());
                }
                if field(&db["signals"][parent], "at") > field(signal, "at") {
                    return Err("parent must start first".into());
                }
                &["parent"][..]
            }
            "exclude" => &[],
            _ => {
                if !text(&row["goal"]) || !OUTCOMES.contains(&field(&row, "outcome")) {
                    return Err("missing goal or invalid outcome".into());
                }
                if kind == "technical" {
                    if signal["earlier_thread"] != false || signal["signal"] != "request" {
                        return Err(
                            "use additional or scheduled for an existing thread or schedule".into(),
                        );
                    }
                    if reviews
                        .as_object()
                        .ok_or("invalid reviews")?
                        .iter()
                        .any(|(key, v)| {
                            key != id
                                && v["kind"] == "technical"
                                && db["signals"][key]["session"] == signal["session"]
                        })
                    {
                        return Err("one primary per originating thread".into());
                    }
                }
                validate_start(&mut row, old)?;
                START_FIELDS
            }
        };
        let unknown: Vec<_> = keys
            .map(String::as_str)
            .filter(|k| !["id", "kind", "evidence"].contains(k) && !extra.contains(k))
            .map(|k| format!("'{k}'"))
            .collect();
        if !unknown.is_empty() {
            return Err(format!("unrecognized fields {{{}}}", unknown.join(", ")));
        }
        reviews[id] = row;
    }
    // Include sessions linked later in the same batch in the checked versions.
    db["reviews"] = reviews;
    for id in touched {
        if let Some(gap) = gaps.get(id) {
            db["missed"][id] = gap.clone();
        } else if is_start(&db["reviews"][id]) {
            db["reviews"][id]["checked"] = stamps(db, id);
        }
    }
    Ok(())
}

fn counts<'a>(rows: &'a [Value], name: &str) -> BTreeMap<&'a str, usize> {
    let mut totals = BTreeMap::new();
    for row in rows {
        *totals
            .entry(row[name].as_str().unwrap_or("unknown"))
            .or_default() += 1;
    }
    totals
}

pub fn summarize(rows: &[Value]) -> Value {
    let n = rows.len();
    let mut outcomes = counts(rows, "outcome");
    outcomes.retain(|name, _| OUTCOMES.contains(name));
    for &outcome in OUTCOMES {
        outcomes.entry(outcome).or_default();
    }
    let rate = (n > 0).then(|| outcomes["Unattended"] as f64 / n as f64);
    let mut result = json!({
        "started": n, "outcomes": outcomes, "providers": counts(rows,"provider"), "rate": rate,
        "silent_failures": counts(rows,"silent")
    });
    for (name, code) in [
        ("answered", 'H'),
        ("pending", 'H'),
        ("human", 'H'),
        ("permissions", 'P'),
        ("recoveries", 'R'),
    ] {
        let complete = rows
            .iter()
            .filter(|row| field(row, "complete").contains(code))
            .count();
        let count: usize = rows
            .iter()
            .map(|row| {
                if name == "human" {
                    human(row)
                } else {
                    items(row, name).len()
                }
            })
            .sum();
        let minimum = (count > 0 || (n > 0 && complete == n)).then_some(count);
        result[name] = json!({"minimum":minimum,"complete":complete,"unknown":n-complete});
    }
    result
}

pub fn status(db: &Value) -> Result<Value> {
    let mut rows = Vec::new();
    let mut pending = Vec::new();
    let mut changed = Vec::new();
    let mut signals: Vec<_> = db["signals"]
        .as_object()
        .ok_or("invalid signals")?
        .iter()
        .collect();
    signals.sort_unstable_by_key(|(id, s)| (field(s, "at"), *id));
    for (id, signal) in signals {
        let review = &db["reviews"][id];
        if review.is_null() {
            let mut input = json!({});
            for key in ["id", "provider", "at", "signal", "earlier_thread", "task"] {
                input[key] = signal[key].clone();
            }
            pending.push(input);
        } else if is_start(review) {
            let mut row = review.clone();
            row["provider"] = signal["provider"].clone();
            rows.push(row);
            if review["checked"] != stamps(db, id) {
                changed.push(json!(id));
            }
        }
    }
    let mut cohort: Vec<_> = rows
        .iter()
        .filter(|r| r["kind"] == "technical")
        .take(20)
        .cloned()
        .collect();
    let mut members: Vec<_> = cohort.iter().map(|r| r["id"].clone()).collect();
    let mut gaps = db["gaps"].as_array().ok_or("invalid gaps")?.clone();
    let reported = &db["reported"];
    if !reported.is_null() {
        let old = reported["members"]
            .as_array()
            .ok_or("invalid reported members")?;
        if old != &members {
            let late = json!("Late discovery changes the first 20");
            if !gaps.contains(&late) {
                gaps.push(late);
            }
            cohort = old
                .iter()
                .map(|id| {
                    rows.iter()
                        .find(|r| r["id"] == *id)
                        .cloned()
                        .ok_or("missing reported member")
                })
                .collect::<std::result::Result<_, _>>()?;
            members.clone_from(old);
        }
    }
    let ready = cohort.len() == 20
        && gaps.is_empty()
        && pending.is_empty()
        && !members.iter().any(|id| changed.contains(id))
        && reported.is_null();
    let mut result = pin();
    result["after"] = db["after"].clone();
    result["as_of"] = db["scanned"].clone();
    result["all"] = summarize(&rows);
    result["comparison"] = summarize(&cohort);
    result["members"] = Value::Array(members);
    result["ready"] = json!(ready);
    result["reported"] = reported.clone();
    result["pending"] = Value::Array(pending);
    result["changed"] = Value::Array(changed);
    result["gaps"] = Value::Array(gaps);
    result["kinds"] = json!(counts(&rows, "kind"));
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ledger(n: usize) -> Value {
        let mut db = json!({"signals":{}, "reviews":{}, "versions":{}, "missed":{}, "gaps":[], "after":"start"});
        for i in 1..=n {
            let id = format!("{i:02}");
            db["signals"][&id] = json!({"id":id,"provider":"Claude","signal":"request",
                "session":id,"at":"2026-12-17T00:00:00.000000Z","earlier_thread":false,"task":null});
            db["versions"][&id] = json!("v1");
        }
        db
    }

    fn start(id: &str) -> Value {
        json!({"id":id,"kind":"technical","goal":"Run checks","outcome":"Blocked","evidence":"L1"})
    }

    #[test]
    fn rate_counts_blocked_starts_and_distinguishes_unknown_from_zero() {
        let mut db = ledger(3);
        let empty = status(&db).unwrap();
        assert_eq!(empty["metrics_version"], "v0.1");
        assert_eq!(empty["error_categories_version"], "v0.1");
        assert_eq!(empty["all"].get("rate"), Some(&Value::Null));
        let mut verified = start("01");
        verified["outcome"] = json!("Unattended");
        verified["proof"] = json!("L2");
        verified["complete"] = json!("HP");
        let mut blocked = start("02");
        blocked["complete"] = json!("P");
        blocked["pending"] = json!(["approve"]);
        let mut other = start("03");
        other["kind"] = json!("scheduled");
        apply(&mut db, &json!([verified, blocked, other])).unwrap();
        let view = status(&db).unwrap();
        assert_eq!(view["all"]["started"], 3);
        let score = &view["comparison"];
        assert_eq!(score["rate"], 0.5);
        assert_eq!(
            score["outcomes"],
            json!({"Unattended":1,"Blocked":1,"Unfinished":0,"Missed":0,"Unknown":0,"Assisted":0})
        );
        assert_eq!(
            score["human"],
            json!({"minimum":1,"complete":1,"unknown":1})
        );
        assert_eq!(
            score["permissions"],
            json!({"minimum":0,"complete":2,"unknown":0})
        );
        assert_eq!(
            score["recoveries"],
            json!({"minimum":null,"complete":0,"unknown":2})
        );
    }

    #[test]
    fn edits_inherit_evidence_and_require_a_correction_to_remove_it() {
        let mut db = ledger(1);
        let mut first = start("01");
        first["permissions"] = json!(["read"]);
        apply(&mut db, &json!([first])).unwrap();
        let mut edit = start("01");
        edit["pending"] = json!(["approval"]);
        apply(&mut db, &json!([edit])).unwrap();
        assert_eq!(db["reviews"]["01"]["permissions"], json!(["read"]));
        let before = db.clone();
        edit["permissions"] = json!([]);
        assert_eq!(
            apply(&mut db, &json!([edit])).unwrap_err(),
            "lost observations of permissions"
        );
        assert_eq!(db, before);
        edit["correction"] = json!("duplicate record");
        apply(&mut db, &json!([edit])).unwrap();
        assert_eq!(db["reviews"]["01"]["permissions"], json!([]));
    }

    #[test]
    fn comparison_tracks_linked_sessions_and_keeps_the_reported_members() {
        let mut db = ledger(21);
        let mut reviews: Vec<_> = (1..=20).map(|i| start(&format!("{i:02}"))).collect();
        reviews.push(json!({"id":"21","kind":"continue","parent":"01","evidence":"transfer"}));
        apply(&mut db, &Value::Array(reviews)).unwrap();
        let view = status(&db).unwrap();
        assert_eq!(view["ready"], true);
        db["versions"]["21"] = json!("v2");
        let changed = status(&db).unwrap();
        assert_eq!(changed["ready"], false);
        assert_eq!(changed["changed"], json!(["01"]));
        db["versions"]["21"] = json!("v1");
        db["reported"] = json!({"members":view["members"]});
        db["signals"]["00"] = ledger(1)["signals"]["01"].clone();
        db["signals"]["00"]["id"] = json!("00");
        db["signals"]["00"]["session"] = json!("00");
        apply(&mut db, &json!([start("00")])).unwrap();
        let revised = status(&db).unwrap();
        assert_eq!(revised["members"], view["members"]);
        assert_eq!(
            revised["gaps"],
            json!(["Late discovery changes the first 20"])
        );
    }
}
