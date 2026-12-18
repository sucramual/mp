//! The assignment register is append-only. Only the transcript lookup cache can be replaced.
use crate::{Result, actions, capture, metrics, store};
use rusqlite::{Connection, OpenFlags, TransactionBehavior};
use serde_json::{Map, Value, json};
use std::{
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

pub fn execute(op: &str, data: Value) -> Result<Value> {
    Register::current()?.transaction(|conn, state| match op {
        "history" => history(conn, &state, &data),
        "snapshot" => Ok(state),
        _ => Err("unknown operation".into()),
    })
}
