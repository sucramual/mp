//! The assignment register is append-only. Only the transcript lookup cache can be replaced.
use crate::{Result, actions, capture, home, metrics, store};
use rusqlite::{Connection, OpenFlags, TransactionBehavior};
use serde_json::{Map, Value, json};
use std::{
    collections::BTreeSet,
    fs::{self, DirBuilder, OpenOptions},
    os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt},
    time::Duration,
};

const INVALID: &str = "invalid assignment event";
const UNAVAILABLE: &str = "assignment register unavailable";

fn object(v: &Value) -> Result<&Map<String, Value>> {
    v.as_object().ok_or_else(|| INVALID.into())
}

fn field<'a>(v: &'a Value, key: &str) -> Result<&'a str> {
    v[key]
        .as_str()
        .ok_or_else(|| format!("missing or invalid {key}"))
}

fn extend(v: &mut Value, fields: &Value) -> Result<()> {
    v.as_object_mut()
        .ok_or(INVALID)?
        .extend(object(fields)?.clone());
    Ok(())
}

fn emit(conn: &Connection, kind: &str, record: &Value, dedupe: Option<&str>) -> Result<bool> {
    conn.execute(
        "INSERT INTO events(at,kind,payload,dedupe) VALUES(?,?,?,?) ON CONFLICT(dedupe) DO NOTHING",
        (metrics::now(), kind, record.to_string(), dedupe),
    )
    .map(|count| count != 0)
    .map_err(|_| UNAVAILABLE.into())
}

fn open(path: &std::path::Path) -> Result<Connection> {
    let meta = fs::symlink_metadata(path).map_err(|_| "missing assignment register")?;
    if !meta.is_file() || meta.mode() & 0o077 != 0 {
        return Err("private database required".into());
    }
    // macOS has directory aliases such as /tmp. Resolve those but never follow a database symlink.
    let path = path
        .parent()
        .ok_or(UNAVAILABLE)?
        .canonicalize()
        .map_err(|_| UNAVAILABLE)?
        .join(path.file_name().ok_or(UNAVAILABLE)?);
    let conn = Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )
    .map_err(|_| UNAVAILABLE)?;
    conn.busy_timeout(Duration::from_secs(8))
        .map_err(|_| UNAVAILABLE)?;
    Ok(conn)
}

pub fn initialize(after: &str) -> Result<Value> {
    let stamp = capture::utc(after)?;
    if stamp > metrics::now() {
        return Err("future start".into());
    }
    let path = actions::database()?;
    let dir = path.parent().ok_or("invalid database path")?;
    DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(dir)
        .map_err(|_| UNAVAILABLE)?;
    if dir.metadata().map_err(|_| UNAVAILABLE)?.mode() & 0o077 != 0 {
        return Err("use a private state directory".into());
    }
    OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&path)
        .map_err(|e| {
            if e.kind() == std::io::ErrorKind::AlreadyExists {
                "assignment register already exists"
            } else {
                UNAVAILABLE
            }
        })?;
    let mut conn = open(&path)?;
    let tx = conn.transaction().map_err(|_| UNAVAILABLE)?;
    tx.execute_batch("
        CREATE TABLE events(seq INTEGER PRIMARY KEY,at TEXT NOT NULL,kind TEXT NOT NULL,
                            payload TEXT NOT NULL,dedupe TEXT UNIQUE);
        CREATE TRIGGER immutable BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT,'append only'); END;
        CREATE TRIGGER retained BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT,'append only'); END;
        CREATE TABLE cache(id INTEGER PRIMARY KEY,data TEXT NOT NULL);
    ").map_err(|_| UNAVAILABLE)?;
    store::prepare(&tx)?;
    let mut record = metrics::pin();
    record["after"] = json!(stamp);
    emit(&tx, "TrackingStarted", &record, None)?;
    tx.commit().map_err(|_| UNAVAILABLE)?;
    Ok(record)
}

// Keep the same open database across a login check, a read and its receipt.
// Never hold a transaction while an external process is running.
struct Register {
    conn: Connection,
    path: std::path::PathBuf,
    identity: (u64, u64),
}

impl Register {
    fn current() -> Result<Self> {
        let path = actions::database()?;
        let meta = fs::symlink_metadata(&path).map_err(|_| "missing assignment register")?;
        let identity = (meta.dev(), meta.ino());
        let conn = open(&path)?;
        Ok(Self {
            conn,
            path,
            identity,
        })
    }

    fn check(&self) -> Result<()> {
        let meta = fs::symlink_metadata(&self.path).map_err(|_| "register changed")?;
        if actions::database()? != self.path
            || (meta.dev(), meta.ino()) != self.identity
            || meta.mode() & 0o077 != 0
        {
            return Err("register changed".into());
        }
        Ok(())
    }

    fn transaction<T>(&mut self, work: impl FnOnce(&Connection, Value) -> Result<T>) -> Result<T> {
        self.check()?;
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(|_| UNAVAILABLE)?;
        let result = work(&tx, replay(&tx)?)?;
        tx.commit().map_err(|_| UNAVAILABLE)?;
        Ok(result)
    }
}

// A reviewer may connect two inputs after each already has receipts and a checkpoint.
fn link(state: &mut Value, source: &str, target: &str) -> Result<()> {
    if let Some(Value::Object(slots)) = state["steps"]
        .as_object_mut()
        .ok_or(INVALID)?
        .remove(source)
    {
        for (mut step, mut record) in slots {
            if state["steps"][target].get(&step).is_some() {
                step = format!("{source}:{step}");
            }
            record["request"]["assignment"] = json!(target);
            state["steps"][target][step] = record;
        }
    }
    if let Some(previous) = state["checkpoints"]
        .as_object_mut()
        .ok_or(INVALID)?
        .remove(source)
    {
        let current = &state["checkpoints"][target];
        let revision = previous["revision"]
            .as_u64()
            .ok_or(INVALID)?
            .checked_add(current["revision"].as_u64().unwrap_or(0))
            .ok_or(INVALID)?;
        let mut latest = if previous["seq"].as_u64() > current["seq"].as_u64() {
            previous
        } else {
            current.clone()
        };
        latest["revision"] = json!(revision);
        latest["assignment"] = json!(target);
        state["checkpoints"][target] = latest;
    }
    Ok(())
}

fn replay(conn: &Connection) -> Result<Value> {
    let mut state = json!({
        "signals":{}, "reviews":{}, "events":[], "missed":{}, "schedules":[],
        "steps":{}, "checkpoints":{}, "versions":{}, "files":{}, "gaps":[], "seq":0
    });
    let pin = metrics::pin();
    let mut statement = conn
        .prepare("SELECT seq,at,kind,payload FROM events ORDER BY seq")
        .map_err(|_| UNAVAILABLE)?;
    let mut rows = statement.query([]).map_err(|_| UNAVAILABLE)?;
    let mut last = 0;
    while let Some(row) = rows.next().map_err(|_| UNAVAILABLE)? {
        let seq: i64 = row.get(0).map_err(|_| INVALID)?;
        let at: String = row.get(1).map_err(|_| INVALID)?;
        let kind: String = row.get(2).map_err(|_| INVALID)?;
        let payload: String = row.get(3).map_err(|_| INVALID)?;
        if seq != last + 1 || (seq == 1) != (kind == "TrackingStarted") {
            return Err("invalid sequence".into());
        }
        last = seq;
        let mut record: Value = serde_json::from_str(&payload).map_err(|_| INVALID)?;
        match kind.as_str() {
            "TrackingStarted" => {
                if object(&pin)?.iter().any(|(k, v)| record[k] != *v) {
                    return Err("wrong metrics version".into());
                }
                extend(&mut state, &pin)?;
                state["after"] = json!(field(&record, "after")?);
                state["created"] = json!(at);
            }
            "InputObserved" | "ScheduleGap" => {
                let key = field(&record, "id")?.to_owned();
                let group = if kind == "InputObserved" {
                    "signals"
                } else {
                    "missed"
                };
                state[group][key] = record;
            }
            "AssignmentStarted" | "ReviewRecorded" | "InputLinked" | "InputExcluded" => {
                let id = field(&record, "id")?;
                if kind == "InputLinked" {
                    link(&mut state, id, field(&record, "parent")?)?;
                }
                state["reviews"][id] = record.clone();
                let mut event = pin.clone();
                event["at"] = json!(at);
                event["review"] = record;
                state["events"].as_array_mut().ok_or(INVALID)?.push(event);
            }
            "ScheduleObserved" => state["schedules"]
                .as_array_mut()
                .ok_or(INVALID)?
                .push(record),
            "ScanCompleted" => {
                extend(&mut state["versions"], &record["versions"])?;
                for key in record["removed"].as_array().ok_or(INVALID)? {
                    state["versions"]
                        .as_object_mut()
                        .ok_or(INVALID)?
                        .remove(key.as_str().ok_or(INVALID)?);
                }
                state["gaps"] = record["gaps"].take();
                state["files"] = record["files"].take();
                state["scanned"] = json!(at);
            }
            "ComparisonRecorded" => state["reported"] = record,
            "CheckpointSaved" => {
                let key = field(&record, "assignment")?.to_owned();
                record["seq"] = json!(seq);
                state["checkpoints"][key] = record;
            }
            "ActionReserved" | "ActionFinished" => {
                let original = field(&record["request"], "assignment")?;
                let target = state["reviews"][original]["parent"]
                    .as_str()
                    .unwrap_or(original)
                    .to_owned();
                let step = field(&record["request"], "step")?;
                let alias = format!("{original}:{step}");
                let slot = if state["steps"][&target].get(&alias).is_some() {
                    alias
                } else {
                    step.to_owned()
                };
                record["request"]["assignment"] = json!(target);
                state["steps"][target][slot] = record;
            }
            "TurnObserved" | "AccessChecked" => (),
            _ => return Err("unknown event".into()),
        }
    }
    if last == 0 {
        return Err("empty register".into());
    }
    state["seq"] = json!(last);
    Ok(state)
}

fn cache(conn: &Connection) -> Result<Value> {
    match conn.query_row("SELECT data FROM cache WHERE id=1", [], |r| {
        r.get::<_, String>(0)
    }) {
        Ok(data) => serde_json::from_str(&data).map_err(|_| "invalid assignment cache".into()),
        Err(rusqlite::Error::QueryReturnedNoRows) => Ok(json!({})),
        Err(_) => Err(UNAVAILABLE.into()),
    }
}

fn scan(conn: &Connection, state: &Value) -> Result<()> {
    let home = home()?;
    let (sources, seen, versions, gaps, files) = capture::discover(
        &home,
        field(state, "after")?,
        &cache(conn)?,
        &state["signals"],
    )?;
    let mut gaps: BTreeSet<String> = serde_json::from_value(gaps).map_err(|_| INVALID)?;
    let mut sorted: Vec<_> = object(&seen)?.iter().collect();
    sorted.sort_by_key(|(key, item)| (item["at"].as_str(), *key));
    for (key, item) in sorted {
        if let Some(old) = state["signals"].get(key) {
            if ["at", "provider", "session", "signal"]
                .iter()
                .any(|k| old[k] != item[k])
            {
                gaps.insert(format!("Changed identity {key}"));
            }
        } else {
            let mut observed = item.clone();
            extend(&mut observed, &metrics::pin())?;
            observed["seen"] = json!(metrics::now());
            emit(
                conn,
                "InputObserved",
                &observed,
                Some(&format!("input:{key}")),
            )?;
        }
    }
    for key in object(&state["signals"])?
        .keys()
        .filter(|key| seen.get(*key).is_none())
    {
        let review = &state["reviews"][key];
        if review.is_null()
            || matches!(
                review["outcome"].as_str(),
                Some("Blocked" | "Unfinished" | "Unknown")
            )
        {
            gaps.insert(format!("Source missing for {key}"));
        }
    }
    let (tasks, missing) = capture::schedules(&home);
    let last = state["schedules"].as_array().and_then(|v| v.last());
    if last.is_none_or(|v| v["tasks"] != tasks || v["unknown"] != missing) {
        emit(
            conn,
            "ScheduleObserved",
            &json!({"at":metrics::now(),"tasks":tasks,"unknown":missing}),
            None,
        )?;
    }
    let removed: Vec<_> = object(&state["versions"])?
        .keys()
        .filter(|k| versions.get(*k).is_none())
        .collect();
    let mut changed = versions;
    changed
        .as_object_mut()
        .ok_or(INVALID)?
        .retain(|k, v| state["versions"][k] != *v);
    emit(
        conn,
        "ScanCompleted",
        &json!({"files":files,"gaps":gaps,"versions":changed,"removed":removed}),
        None,
    )?;
    conn.execute(
        "INSERT OR REPLACE INTO cache VALUES(1,?)",
        [sources.to_string()],
    )
    .map_err(|_| UNAVAILABLE)?;
    Ok(())
}

fn review(conn: &Connection, state: &mut Value, data: &Value) -> Result<()> {
    let changes = &data["changes"];
    let rows = changes.as_array().ok_or("expected a nonempty JSON array")?;
    let observed = data.get("expected").unwrap_or(&state["versions"]);
    for row in rows {
        let id = field(row, "id")?;
        if state["signals"].get(id).is_some() {
            for (session, stamp) in object(&metrics::stamps(state, id))? {
                if observed[session] != *stamp {
                    return Err("evidence changed, rescan and review again".into());
                }
            }
        }
    }
    let old = state["reviews"].clone();
    metrics::apply(state, changes)?;
    for row in rows {
        let id = field(row, "id")?;
        let kind = field(row, "kind")?;
        if matches!(kind, "gap" | "resolved") {
            let mut gap = state["missed"][id].clone();
            gap["id"] = json!(id);
            emit(conn, "ScheduleGap", &gap, None)?;
            continue;
        }
        // Persist validated evidence, including checked transcript versions and inherited fields.
        let record = &state["reviews"][id];
        if record == &old[id] {
            continue;
        }
        let event = match kind {
            _ if old.get(id).is_some() => "ReviewRecorded",
            "continue" => "InputLinked",
            "exclude" => "InputExcluded",
            _ => "AssignmentStarted",
        };
        emit(conn, event, record, None)?;
    }
    Ok(())
}

fn validate(state: &Value, data: &Value) -> Result<String> {
    let id = field(data, "assignment")?;
    if state["signals"].get(id).is_none() {
        return Err("unknown input".into());
    }
    let review = &state["reviews"][id];
    if review["kind"] == "exclude" {
        return Err("excluded input".into());
    }
    Ok(review["parent"].as_str().unwrap_or(id).to_owned())
}

fn access_checked(db: &mut Register, mut details: Value, access: &Value) -> Result<()> {
    extend(&mut details, access)?;
    db.transaction(|conn, _| emit(conn, "AccessChecked", &details, None).map(|_| ()))
}

fn perform(db: &mut Register, mut req: Value) -> Result<Value> {
    let step = req["step"].as_str().unwrap_or_default().to_owned();
    if !(1..=96).contains(&step.len())
        || !step
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_.-".contains(&b))
        || object(&req)?.keys().any(|key| {
            !matches!(
                key.as_str(),
                "assignment" | "step" | "repository" | "number" | "action"
            )
        })
    {
        return Err("invalid request".into());
    }
    let saved = db.transaction(|conn, state| {
        let key = validate(&state, &req)?;
        let alias = format!("{}:{step}", field(&req, "assignment")?);
        req["assignment"] = json!(key);
        let slots = &state["steps"][&key];
        if let Some(slot) = slots.get(&alias).or_else(|| slots.get(&step)) {
            if slot["request"] != req {
                return Err("step belongs to a different request".into());
            }
            if slot["result"]["state"] != "blocked" {
                return Ok(Some(slot["result"].clone()));
            }
            if slots.get(&alias).is_some() {
                return Err("use a fresh step after a name collision".into());
            }
        }
        if !actions::permitted(&req)? {
            let denied = json!({"state":"denied","reason":"outside configured scope"});
            emit(
                conn,
                "ActionFinished",
                &json!({"request":req,"result":denied}),
                None,
            )?;
            return Ok(Some(denied));
        }
        // Commit before running any external command. A restart must never repeat ambiguous work.
        emit(
            conn,
            "ActionReserved",
            &json!({"request":req,"result":{"state":"interrupted"}}),
            None,
        )?;
        Ok(None)
    })?;
    if let Some(result) = saved {
        return Ok(result);
    }
    let access = actions::credentials(&json!(["gh"]), "0s")?;
    access_checked(
        db,
        json!({"assignment":req["assignment"],"step":step}),
        &access,
    )?;
    let result = if access["ok"] != true {
        json!({"state":"blocked","reason":access["providers"]["gh"]})
    } else {
        match actions::permitted(&req).and_then(|allowed| {
            if allowed {
                db.check()?;
                actions::read(&req)
            } else {
                Ok(json!({"state":"denied","reason":"scope changed"}))
            }
        }) {
            Ok(result) => result,
            Err(_) => json!({"state":"blocked","reason":"unverified"}),
        }
    };
    db.transaction(|conn, _| {
        emit(
            conn,
            "ActionFinished",
            &json!({"request":req,"result":result}),
            None,
        )?;
        Ok(result)
    })
}

fn history(conn: &Connection, state: &Value, data: &Value) -> Result<Value> {
    let after = match data.get("after") {
        Some(v) => v
            .as_i64()
            .filter(|i| *i >= 0)
            .ok_or("invalid sequence number")?,
        None => 0,
    };
    let mut query = conn
        .prepare("SELECT seq,at,kind FROM events WHERE seq>? ORDER BY seq LIMIT 100")
        .map_err(|_| UNAVAILABLE)?;
    let mut rows = query.query([after]).map_err(|_| UNAVAILABLE)?;
    let mut headers = Vec::new();
    while let Some(row) = rows.next().map_err(|_| UNAVAILABLE)? {
        let seq: i64 = row.get(0).map_err(|_| INVALID)?;
        let at: String = row.get(1).map_err(|_| INVALID)?;
        let kind: String = row.get(2).map_err(|_| INVALID)?;
        headers.push(json!({"seq":seq,"at":at,"kind":kind}));
    }
    Ok(json!({"events":headers,"through":state["seq"]}))
}

fn observe(conn: &Connection, state: &Value, data: &Value) -> Result<Value> {
    let session = data["session"].as_str().unwrap_or_default();
    let key = data["key"].as_str().unwrap_or_default();
    if data.as_object().is_none_or(|v| v.len() != 4)
        || !matches!(data["provider"].as_str(), Some("Claude" | "Codex"))
        || !matches!(data["phase"].as_str(), Some("UserPromptSubmit" | "Stop"))
        || !(1..=160).contains(&session.len())
        || !session
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_.:-".contains(&b))
        || key.len() != 64
        || !key
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    {
        return Err("invalid observation".into());
    }
    // Keep the sorted, space-separated JSON bytes used for deduplication by the Python writer.
    let bytes = format!(
        r#"{{"key": {}, "phase": {}, "provider": {}, "session": {}}}"#,
        data["key"], data["phase"], data["provider"], data["session"]
    );
    let dedupe = format!("turn:{}", capture::digest(bytes.as_bytes()));
    if emit(conn, "TurnObserved", data, Some(&dedupe))? {
        scan(conn, state)?
    }
    Ok(json!({"recorded":true}))
}

fn status(state: &Value, data: &Value) -> Result<Value> {
    let info = metrics::status(state)?;
    let mut recent: Vec<_> = object(&state["signals"])?.values().collect();
    recent.sort_by(|a, b| b["at"].as_str().cmp(&a["at"].as_str()));
    let session = data["session"].as_str().filter(|s| !s.is_empty());
    let mut inputs = Vec::new();
    for item in recent {
        let id = field(item, "id")?;
        let review = &state["reviews"][id];
        if session.is_some_and(|s| item["session"] != s) || review["kind"] == "exclude" {
            continue;
        }
        inputs.push(
            json!({"id":id,"at":item["at"],"provider":item["provider"],"signal":item["signal"],
            "assignment":review["parent"].as_str().unwrap_or(id)}),
        );
        if inputs.len() == 20 {
            break;
        }
    }
    let missed = object(&state["missed"])?
        .values()
        .filter(|r| r["kind"] == "gap")
        .count();
    let mut summary = json!({
        "through":state["seq"],"all":info["all"],
        "pending":info["pending"].as_array().ok_or(INVALID)?.len(),
        "gaps":info["gaps"].as_array().ok_or(INVALID)?.len(),
        "missed":missed,"inputs":inputs
    });
    extend(&mut summary, &metrics::pin())?;
    Ok(summary)
}

fn checkpoint(conn: &Connection, state: &Value, data: &Value) -> Result<Value> {
    let key = validate(state, data)?;
    if object(data)?.len() != 4
        || data.get("expected").is_none()
        || !["next_step", "evidence"].iter().all(|k| {
            data[k]
                .as_str()
                .is_some_and(|s| (1..=280).contains(&s.trim().chars().count()))
        })
    {
        return Err("invalid checkpoint".into());
    }
    let revision = state["checkpoints"][&key]["revision"].as_u64().unwrap_or(0);
    if data["expected"] != revision {
        return Err("stale checkpoint".into());
    }
    let record = json!({"assignment":key,"next_step":data["next_step"],"evidence":data["evidence"],
                      "revision":revision.checked_add(1).ok_or(INVALID)?});
    emit(conn, "CheckpointSaved", &record, None)?;
    Ok(record)
}

fn resume(state: &Value, data: &Value) -> Result<Value> {
    let key = validate(state, data)?;
    let mut results = json!({});
    if let Some(slots) = state["steps"][&key].as_object() {
        for (step, record) in slots {
            results[step] = record["result"].clone();
        }
    }
    let mut reply = json!({"assignment":key,"checkpoint":state["checkpoints"][&key],
        "steps":results,"outcome":state["reviews"][&key]["outcome"]});
    extend(&mut reply, &metrics::pin())?;
    Ok(reply)
}

pub fn execute(op: &str, data: Value) -> Result<Value> {
    let db = &mut Register::current()?;
    if op == "execute" {
        return perform(db, data);
    }
    if op == "preflight" {
        let key = db.transaction(|_, state| validate(&state, &data))?;
        let horizon = field(&data, "horizon")?;
        let result = actions::credentials(&data["required"], horizon)?;
        access_checked(db, json!({"assignment":key,"horizon":horizon}), &result)?;
        return Ok(result);
    }
    db.transaction(|conn, mut state| {
        if matches!(op, "scan" | "reported" | "reconcile") {
            scan(conn, &state)?;
            state = replay(conn)?;
        }
        match op {
            "history" => return history(conn, &state, &data),
            "observe" => return observe(conn, &state, &data),
            "review" => {
                review(conn, &mut state, &data)?;
                state = replay(conn)?;
            }
            "reported" => {
                let view = metrics::status(&state)?;
                if view["ready"] != true {
                    return Err("comparison not ready".into());
                }
                let record = json!({"at":metrics::now(),"members":view["members"],"cutoff":state["scanned"]});
                emit(conn, "ComparisonRecorded", &record, None)?;
                state = replay(conn)?;
            }
            "status" | "reconcile" => return status(&state, &data),
            "checkpoint" => return checkpoint(conn, &state, &data),
            "resume" => return resume(&state, &data),
            "scan" | "snapshot" => (),
            _ => return Err("unknown operation".into()),
        }
        state["sources"] = cache(conn)?;
        Ok(state)
    })
}
