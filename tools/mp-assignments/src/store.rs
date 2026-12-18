use rusqlite::{Connection, OpenFlags, TransactionBehavior};
use rustix::{fs::OFlags, process::geteuid};
use serde::{Deserialize, de::IgnoredAny};
use serde_json::{Value, json};
use std::{
    fs::{Metadata, OpenOptions, symlink_metadata},
    io::Read,
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::{Path, PathBuf},
    sync::OnceLock,
    time::{Duration, SystemTime, UNIX_EPOCH},
};

type Result<T> = std::result::Result<T, &'static str>;
const DENIED: &str = "access denied";
const UNAVAILABLE: &str = "register unavailable";
const INVALID: &str = "invalid stream";
const BATCH: &str = "invalid batch";

fn private(meta: &Metadata) -> bool {
    meta.is_file() && meta.mode() & 0o7777 == 0o600 && meta.uid() == geteuid().as_raw()
}

#[derive(Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
struct Grant {
    database: PathBuf,
    stream: String,
    write: bool,
    #[serde(default = "no_expiry")]
    expires_at: i64,
}

fn no_expiry() -> i64 {
    i64::MAX
}

impl Grant {
    fn load(path: &Path, write: bool) -> Result<Self> {
        if !path.is_absolute() {
            return Err(DENIED);
        }
        let mut file = OpenOptions::new()
            .read(true)
            .custom_flags((OFlags::NOFOLLOW | OFlags::NONBLOCK).bits() as i32)
            .open(path)
            .map_err(|_| DENIED)?;
        if !private(&file.metadata().map_err(|_| DENIED)?) {
            return Err(DENIED);
        }
        let mut buf = Vec::new();
        file.read_to_end(&mut buf).map_err(|_| DENIED)?;
        // Serde also accepts positional arrays for structs. Only grant objects are valid.
        if !buf.trim_ascii_start().starts_with(b"{") {
            return Err(DENIED);
        }
        let grant: Self = serde_json::from_slice(&buf).map_err(|_| DENIED)?;
        if !grant.database.is_absolute()
            || !(1..=80).contains(&grant.stream.len())
            || !grant
                .stream
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"_-".contains(&c))
            || grant.expires_at < 0
            || write && !grant.write
        {
            return Err(DENIED);
        }
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_err(|_| DENIED)?;
        if grant.expires_at as u64 <= now.as_secs() {
            return Err("access expired");
        }
        Ok(grant)
    }

    fn identity(&self) -> Result<(u64, u64)> {
        let meta = symlink_metadata(&self.database).map_err(|_| UNAVAILABLE)?;
        if !private(&meta) {
            return Err(UNAVAILABLE);
        }
        Ok((meta.dev(), meta.ino()))
    }
}

#[derive(Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
struct Event {
    at: String,
    #[serde(rename = "type")]
    kind: String,
    data: String,
}

impl Event {
    fn valid(&self) -> bool {
        const FORMAT: &[u8] = b"0000-00-00T00:00:00Z";
        self.at.len() == FORMAT.len()
            && self.at.bytes().zip(FORMAT).all(|(c, &pattern)| {
                if pattern == b'0' {
                    c.is_ascii_digit()
                } else {
                    c == pattern
                }
            })
            && (1..=80).contains(&self.kind.len())
            && self.kind.as_bytes()[0].is_ascii_alphabetic()
            && self
                .kind
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || c == b'_')
            // Validate one JSON object without reinterpreting nested keys or numbers.
            && self.data.trim_ascii_start().starts_with('{')
            && serde_json::from_str::<IgnoredAny>(&self.data).is_ok()
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Batch {
    expected: i64,
    events: Vec<Event>,
}

impl Batch {
    fn parse(args: Value) -> Result<Self> {
        let events = args["events"].as_array().ok_or(BATCH)?;
        if !(1..=10_000).contains(&events.len()) || !events.iter().all(Value::is_object) {
            return Err(BATCH);
        }
        let batch: Self = serde_json::from_value(args).map_err(|_| BATCH)?;
        if batch.expected < 0 || !batch.events.iter().all(Event::valid) {
            return Err(BATCH);
        }
        Ok(batch)
    }
}

fn history(db: &Connection, stream: &str) -> Result<Vec<Event>> {
    let mut statement = db
        .prepare("SELECT seq, at, kind, payload FROM task_events WHERE stream=?1 ORDER BY seq")
        .map_err(|_| UNAVAILABLE)?;
    let mut rows = statement.query([stream]).map_err(|_| UNAVAILABLE)?;
    let mut events = Vec::new();
    while let Some(row) = rows.next().map_err(|_| UNAVAILABLE)? {
        let seq: i64 = row.get(0).map_err(|_| INVALID)?;
        let event = Event {
            at: row.get(1).map_err(|_| INVALID)?,
            kind: row.get(2).map_err(|_| INVALID)?,
            data: row.get(3).map_err(|_| INVALID)?,
        };
        if seq != events.len() as i64 + 1 || !event.valid() {
            return Err(INVALID);
        }
        events.push(event);
    }
    Ok(events)
}

pub struct Scope {
    database: PathBuf,
    stream: String,
    identity: (u64, u64),
}

pub struct Store<'a> {
    path: &'a Path,
    grant: Grant,
    identity: (u64, u64),
    db: Connection,
}

impl<'a> Store<'a> {
    pub fn open(path: &'a Path, write: bool, scope: &OnceLock<Scope>) -> Result<Self> {
        let grant = Grant::load(path, write)?;
        let identity = grant.identity()?;
        // An operator may change permissions, but cannot redirect an active session.
        let pinned = scope.get_or_init(|| Scope {
            database: grant.database.clone(),
            stream: grant.stream.clone(),
            identity,
        });
        if pinned.stream != grant.stream
            || pinned.database != grant.database
            || pinned.identity != identity
        {
            return Err(DENIED);
        }
        let access = if write {
            OpenFlags::SQLITE_OPEN_READ_WRITE
        } else {
            OpenFlags::SQLITE_OPEN_READ_ONLY
        };
        // Resolve directory aliases such as /tmp on macOS. SQLite must still
        // refuse to follow a symlink at the database filename.
        let directory = grant.database.parent().ok_or(UNAVAILABLE)?;
        let filename = grant.database.file_name().ok_or(UNAVAILABLE)?;
        let path_to_db = directory
            .canonicalize()
            .map_err(|_| UNAVAILABLE)?
            .join(filename);
        let db = Connection::open_with_flags(path_to_db, access | OpenFlags::SQLITE_OPEN_NOFOLLOW)
            .map_err(|_| UNAVAILABLE)?;
        db.busy_timeout(Duration::from_secs(8))
            .map_err(|_| UNAVAILABLE)?;
        Ok(Self {
            path,
            grant,
            identity,
            db,
        })
    }

    pub fn read(self) -> Result<Value> {
        let history = history(&self.db, &self.grant.stream)?;
        if Grant::load(self.path, false)? != self.grant {
            return Err(DENIED);
        }
        if self.grant.identity()? != self.identity {
            return Err(UNAVAILABLE);
        }
        let events: Vec<_> = history.into_iter().enumerate().map(|(i, event)| {
            json!({"seq": i + 1, "at": event.at, "type": event.kind, "data": event.data})
        }).collect();
        Ok(json!({"version": events.len(), "events": events}))
    }

    pub fn append(mut self, args: Value) -> Result<Value> {
        let batch = Batch::parse(args)?;
        let tx = self
            .db
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(|_| UNAVAILABLE)?;
        // A grant may have changed while SQLite waited for another writer.
        if Grant::load(self.path, true)? != self.grant {
            return Err(DENIED);
        }
        if self.grant.identity()? != self.identity {
            return Err(UNAVAILABLE);
        }
        let stream = &self.grant.stream;
        let history = history(&tx, stream)?;
        if batch.expected > history.len() as i64 {
            return Err("version conflict");
        }
        let start = batch.expected as usize;
        let end = start + batch.events.len();
        if start == history.len() {
            let mut insert = tx
                .prepare(
                    "INSERT INTO task_events(stream,seq,at,kind,payload) VALUES (?1,?2,?3,?4,?5)",
                )
                .map_err(|_| UNAVAILABLE)?;
            for (i, event) in batch.events.iter().enumerate() {
                let changed = insert
                    .execute((
                        stream,
                        (start + i + 1) as i64,
                        &event.at,
                        &event.kind,
                        &event.data,
                    ))
                    .map_err(|_| UNAVAILABLE)?;
                if changed != 1 {
                    return Err(UNAVAILABLE);
                }
            }
        } else if history.get(start..end) != Some(&batch.events) {
            return Err("version conflict");
        }
        tx.commit().map_err(|_| UNAVAILABLE)?;
        Ok(json!({"version": end}))
    }
}

pub fn prepare(conn: &Connection) -> crate::Result<()> {
    conn.execute_batch(
        "CREATE TABLE IF NOT EXISTS task_events(
            stream TEXT NOT NULL, seq INTEGER NOT NULL, at TEXT NOT NULL, kind TEXT NOT NULL,
            payload TEXT NOT NULL, PRIMARY KEY(stream,seq));
        CREATE TRIGGER IF NOT EXISTS keep_task_events BEFORE DELETE ON task_events
            BEGIN SELECT RAISE(ABORT,'append only'); END;
        CREATE TRIGGER IF NOT EXISTS immutable_task_events BEFORE UPDATE ON task_events
            BEGIN SELECT RAISE(ABORT,'append only'); END;",
    )
    .map_err(|_| UNAVAILABLE.into())
}

pub fn enroll(stream: &str, path: &Path) -> crate::Result<Value> {
    let database = crate::actions::database()?;
    if !path.is_absolute()
        || !(1..=80).contains(&stream.len())
        || !stream
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"_-".contains(&c))
        || !private(&symlink_metadata(&database).map_err(|_| UNAVAILABLE)?)
    {
        return Err("invalid stream settings".into());
    }
    let resolved = database
        .parent()
        .ok_or(UNAVAILABLE)?
        .canonicalize()
        .map_err(|_| UNAVAILABLE)?
        .join(database.file_name().ok_or(UNAVAILABLE)?);
    let db = Connection::open_with_flags(
        resolved,
        OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )
    .map_err(|_| UNAVAILABLE)?;
    let kind = db
        .query_row("SELECT kind FROM events WHERE seq=1", [], |r| {
            r.get::<_, String>(0)
        })
        .map_err(|_| UNAVAILABLE)?;
    if kind != "TrackingStarted" {
        return Err("invalid assignment register".into());
    }
    prepare(&db)?;
    let dir = path.parent().ok_or(DENIED)?;
    use std::os::unix::fs::DirBuilderExt;
    std::fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(dir)
        .map_err(|_| DENIED)?;
    let grant = tempfile::NamedTempFile::new_in(dir).map_err(|_| DENIED)?;
    serde_json::to_writer(
        grant.as_file(),
        &json!({"database":database,"stream":stream,"write":true}),
    )
    .map_err(|_| DENIED)?;
    grant
        .persist_noclobber(path)
        .map_err(|_| "cannot create grant")?;
    Ok(json!({"stream":stream}))
}
