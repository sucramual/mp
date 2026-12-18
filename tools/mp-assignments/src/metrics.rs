//! Metrics v0.1. Validate observations before the ledger accepts them.
use crate::Result;
use chrono::{SecondsFormat, Utc};
use serde_json::{Value, json};
use std::collections::BTreeSet;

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
