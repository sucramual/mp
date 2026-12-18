//! Scan local client histories. Store references and hashes, never conversation bodies.
use crate::Result;
use chrono::{DateTime, Datelike, SecondsFormat, Utc};
use regex::Regex;
use rusqlite::{Connection, OpenFlags, types::Value as Sql};
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeMap, BTreeSet, HashMap, HashSet},
    fs::{self, File},
    io::{self, BufRead, BufReader, Read},
    os::unix::fs::MetadataExt,
    path::{Path, PathBuf},
    sync::LazyLock,
};

#[cfg(test)]
mod tests;

const MARKER: &str = "mp-metrics-observer-";
const CONTEXT: &[&str] = &[
    "# AGENTS.md instructions",
    "<environment_context>",
    "<subagent_notification",
    "<task-notification",
    "<teammate-message",
    "<turn_aborted>",
    "<system-reminder>",
    "<local-command",
    "<command-stdout",
    "<bash-stdout",
    "<ide_",
    "<permissions instructions",
    "This session is being continued",
    "Base directory for this skill",
    "[Request interrupted",
];
static REMINDER: LazyLock<Regex> =
    LazyLock::new(|| Regex::new("(?s)<system-reminder>.*?</system-reminder>").unwrap());
static SCHEDULE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r#"<automation_id>\s*([^<\s]+)|<scheduled-task[^>]* name="([^"]+)""#).unwrap()
});

pub fn digest(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

pub fn utc(s: &str) -> Result<String> {
    let stamp = DateTime::parse_from_rfc3339(s)
        .or_else(|_| DateTime::parse_from_str(s, "%Y-%m-%dT%H:%M:%S%.f%#z"))
        .or_else(|_| DateTime::parse_from_str(s, "%Y-%m-%dT%H:%M%#z"))
        .map_err(|_| "ambiguous time")?;
    if !(1..=9999).contains(&stamp.year())
        || !(1..=9999).contains(&stamp.with_timezone(&Utc).year())
        || stamp.timestamp_subsec_nanos() >= 1_000_000_000
    {
        return Err("invalid time".into());
    }
    Ok(stamp
        .with_timezone(&Utc)
        .to_rfc3339_opts(SecondsFormat::Micros, true))
}

fn logs(path: &Path) -> io::Result<impl BufRead> {
    let f = File::open(path)?;
    let reader: Box<dyn Read> = if path.extension().is_some_and(|s| s == "zst") {
        Box::new(zstd::Decoder::new(f)?)
    } else {
        Box::new(f)
    };
    Ok(BufReader::new(reader))
}

fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
        Value::Number(n) => n.as_f64() != Some(0.0),
    }
}

fn identifier(v: &Value) -> Option<&str> {
    v.as_str().filter(|s| !s.trim().is_empty())
}

fn body(message: &Value) -> Option<String> {
    let text = match message.as_object()?.get("content") {
        None => String::new(),
        Some(Value::String(s)) => s.clone(),
        Some(Value::Array(parts)) => parts
            .iter()
            .filter(|p| {
                matches!(
                    p["type"].as_str(),
                    Some("input_text" | "text" | "output_text")
                )
            })
            .map(|p| p.get("text").map_or(Some(""), Value::as_str))
            .collect::<Option<Vec<_>>>()?
            .join(" "),
        _ => return None,
    };
    Some(REMINDER.replace_all(&text, "").trim().to_owned())
}

// Distinguish malformed messages from valid rows that carry no user input.
fn signal(row: &Value, codex: bool) -> std::result::Result<Option<(&'static str, String)>, ()> {
    let message = if codex {
        if row["type"] != "response_item" {
            return Ok(None);
        }
        let m = &row["payload"];
        m.as_object().ok_or(())?;
        if m["type"] == "function_call_output" && m["name"] == "automation_run" {
            let out = m.get("output").ok_or(())?;
            return Ok(Some((
                "scheduled",
                out.as_str().map_or_else(|| out.to_string(), str::to_owned),
            )));
        }
        if m["role"] != "user" {
            return Ok(None);
        }
        m
    } else {
        if row["type"] != "user" || truthy(&row["isSidechain"]) {
            return Ok(None);
        }
        let m = row.get("message").ok_or(())?;
        if row["origin"]["subkind"] == "scheduled-trigger" {
            return Ok(Some(("scheduled", body(m).ok_or(())?)));
        }
        if truthy(&row["isMeta"]) {
            return Ok(None);
        }
        m
    };
    let text = body(message).ok_or(())?;
    if [
        "<heartbeat>",
        "<scheduled-task",
        "Automation:",
        "<automation_run>",
    ]
    .iter()
    .any(|p| text.starts_with(p))
    {
        return Ok(Some(("scheduled", text)));
    }
    if text.is_empty() {
        let attached = message["content"].as_array().is_some_and(|parts| {
            parts.iter().any(|p| {
                matches!(
                    p["type"].as_str(),
                    Some("input_image" | "image" | "document" | "input_file")
                )
            })
        });
        return Ok(attached.then(|| ("request", "[attachment]".into())));
    }
    if CONTEXT.iter().any(|p| text.starts_with(p)) {
        return Ok(None);
    }
    let kind = if text.starts_with("<send_user_message_question_reply>") {
        "reply"
    } else {
        "request"
    };
    Ok(Some((kind, text)))
}

/// Only the local reviewer can read an excerpt. Verify the exact source bytes first.
pub fn excerpt(path: &Path, line: usize, expected_hash: &str, codex: bool) -> Result<String> {
    let changed = "source changed, scan again";
    let mut reader = logs(path).map_err(|_| changed)?;
    let mut buf = Vec::new();
    for _ in 0..line {
        buf.clear();
        if reader.read_until(b'\n', &mut buf).map_err(|_| changed)? == 0 {
            return Err(changed.into());
        }
    }
    if digest(&buf) != expected_hash {
        return Err(changed.into());
    }
    let row = serde_json::from_slice(&buf).map_err(|_| changed)?;
    let (_, text) = signal(&row, codex).map_err(|_| changed)?.ok_or(changed)?;
    Ok(text.chars().take(350).collect())
}

#[derive(Clone, Default)]
struct Evidence {
    fingerprint: Sha256,
    last: Option<String>,
}

struct Scheduled {
    start: (usize, String),
    before: Evidence,
}

#[derive(Default)]
struct History {
    session: String,
    parent: Option<String>,
    earlier: bool,
    skipping: bool,
    pending: Option<Scheduled>,
    unmatched: Vec<(usize, String)>,
    evidence: Evidence,
    inputs: Map<String, Value>,
}

impl History {
    fn start_turn(&mut self, payload: &Value, n: usize, at: &str) -> Option<()> {
        if let Some(old) = self.pending.take() {
            self.unmatched.push(old.start)
        }
        self.skipping = false;
        let attribution = &payload["turn_attribution"];
        if truthy(attribution) {
            attribution.as_object()?;
        }
        let trigger = attribution["turn_trigger"].to_string();
        if self.parent.is_none()
            && ["automation", "cron", "scheduled"]
                .iter()
                .any(|k| trigger.contains(k))
        {
            self.pending = Some(Scheduled {
                start: (n, at.to_owned()),
                before: self.evidence.clone(),
            });
        }
        Some(())
    }

    fn metadata(&mut self, payload: &Value) -> Option<()> {
        // A broken worker link must never promote a delegated brief to a user request.
        self.parent = Some("unlinked".into());
        self.session = identifier(&payload["id"])?.into();
        if let Some(worker) = payload["source"].get("subagent") {
            let spawn = &worker["thread_spawn"];
            if truthy(spawn) {
                spawn.as_object()?;
            }
            if truthy(&spawn["parent_thread_id"]) {
                self.parent = Some(identifier(&spawn["parent_thread_id"])?.into());
            }
        } else {
            self.parent = None
        }
        Some(())
    }

    fn row(&mut self, line: &[u8], n: usize, provider: &str, after: &str) -> Option<()> {
        let codex = provider == "Codex";
        let row: Value = serde_json::from_slice(line).ok()?;
        row.as_object()?;
        let payload = &row["payload"];
        if codex && row["type"] == "session_meta" {
            return self.metadata(payload);
        }
        let event = if codex && row["type"] == "event_msg" {
            if truthy(payload) {
                payload.as_object()?;
            }
            payload["type"].as_str()
        } else {
            None
        };
        let candidate = signal(&row, codex).ok()?;
        if !truthy(&row["timestamp"]) {
            return (candidate.is_none() && event != Some("task_started")).then_some(());
        }
        let stamp = utc(row["timestamp"].as_str()?).ok()?;
        if stamp.as_str() <= after {
            self.earlier |= candidate.is_some();
            return Some(());
        }
        if event == Some("task_started") {
            self.start_turn(payload, n, &stamp)?;
        }
        if let Some((mut kind, text)) = candidate
            && self.parent.is_none()
        {
            if self.pending.is_some() && kind != "reply" {
                kind = "scheduled"
            }
            self.skipping = kind == "scheduled" && text.contains(MARKER);
            if self.skipping {
                // Codex emits context before the heartbeat. Drop that context too.
                if let Some(pending) = self.pending.take() {
                    self.evidence = pending.before;
                }
                return Some(());
            }
            let task = if kind == "scheduled" {
                self.pending = None;
                SCHEDULE
                    .captures(&text)
                    .and_then(|m| m.get(1).or_else(|| m.get(2)))
                    .map(|m| m.as_str())
            } else {
                None
            };
            let identity = if codex || !truthy(&row["sessionId"]) {
                &self.session
            } else {
                identifier(&row["sessionId"])?
            };
            let uid = if codex { &payload["id"] } else { &row["uuid"] };
            let uid = if truthy(uid) {
                identifier(uid)?.to_owned()
            } else {
                format!("{stamp}{}", digest(text.as_bytes()))
            };
            let key = digest(format!("{provider}/{identity}/{uid}").as_bytes())[..16].to_owned();
            if self.inputs.contains_key(&key) {
                return Some(());
            }
            self.inputs.insert(
                key.clone(),
                json!({
                    "id":key,"provider":provider,"session":identity,"at":stamp,"signal":kind,
                    "line":n,"earlier_thread":self.earlier,"source_hash":digest(line),"task":task
                }),
            );
        }
        if self.skipping
            || codex
                && row["type"] != "response_item"
                && !matches!(
                    event,
                    Some("task_complete" | "turn_aborted" | "raw_response_completed")
                )
        {
            return Some(());
        }
        self.evidence.last = Some(stamp);
        self.evidence.fingerprint.update(line);
        Some(())
    }
}

fn filename(path: &Path) -> &str {
    path.file_name()
        .and_then(|s| s.to_str())
        .unwrap_or_default()
}

fn read_source(path: &Path, provider: &str, after: &str) -> io::Result<Value> {
    let name = filename(path).split(".jsonl").next().unwrap();
    let session = if provider == "Codex" {
        name.chars()
            .skip(name.chars().count().saturating_sub(36))
            .collect()
    } else {
        name.into()
    };
    let mut h = History {
        session,
        ..Default::default()
    };
    if let Some(dir) = path.parent()
        && filename(dir) == "subagents"
    {
        h.parent = dir.parent().map(|p| filename(p).into());
    } else if provider == "Claude" && name.starts_with("agent-") {
        h.parent = Some("unlinked".into())
    }
    let mut stream = logs(path)?;
    let mut line = Vec::new();
    let mut bad = Vec::new();
    let mut n = 0;
    loop {
        line.clear();
        if stream.read_until(b'\n', &mut line)? == 0 {
            break;
        }
        n += 1;
        if !line.iter().all(u8::is_ascii_whitespace)
            && h.row(&line, n, provider, after).is_none()
            && bad.len() < 10
        {
            bad.push(n)
        }
    }
    if let Some(pending) = h.pending {
        h.unmatched.push(pending.start)
    }
    Ok(json!({
        "provider":provider,"session":h.session,"parent":h.parent,
        "inputs":h.inputs.into_values().collect::<Vec<_>>(),
        "last":h.evidence.last,"lines":n,"fingerprint":format!("{:x}",h.evidence.fingerprint.finalize()),
        "bad":bad,"unmatched":h.unmatched,
    }))
}

// Include worker evidence in the original session. Ignore duplicate transcript copies.
fn index(sources: &Map<String, Value>) -> Result<(Value, Value)> {
    let mut parents = HashMap::new();
    let mut groups: BTreeMap<&str, BTreeSet<&str>> = BTreeMap::new();
    let mut records = json!({});
    let invalid = "invalid transcript cache";
    for source in sources.values() {
        if let Some(parent) = source["parent"].as_str() {
            parents.insert(source["session"].as_str().ok_or(invalid)?, parent);
        }
    }
    for source in sources.values() {
        let session = source["session"].as_str().ok_or(invalid)?;
        let mut owner = session;
        let mut walked = HashSet::new();
        while let Some(parent) = parents.get(owner) {
            if !walked.insert(owner) {
                break;
            }
            owner = parent;
        }
        let fingerprint = source["fingerprint"].as_str().ok_or(invalid)?;
        if truthy(&source["last"]) {
            groups.entry(owner).or_default().insert(fingerprint);
        }
        for item in source["inputs"].as_array().ok_or(invalid)? {
            let id = item["id"].as_str().ok_or(invalid)?;
            let identity = item["session"].as_str().ok_or(invalid)?;
            if records.get(id).is_none() || identity == session {
                records[id] = item.clone();
            }
            if identity != session {
                groups.entry(identity).or_default().insert(fingerprint);
            }
        }
    }
    let mut versions = json!({});
    for (sid, hashes) in groups {
        versions[sid] = Value::String(digest(
            hashes.into_iter().collect::<Vec<_>>().join(" ").as_bytes(),
        ));
    }
    Ok((records, versions))
}

fn matching(base: &Path, pattern: &str) -> impl Iterator<Item = PathBuf> {
    let base = glob::Pattern::escape(&base.to_string_lossy());
    glob::glob(&format!("{base}/{pattern}"))
        .expect("valid glob pattern")
        .flatten()
}

// Avoid following symlinked directories when walking a recursive sessions tree.
fn codex_paths(base: &Path, paths: &mut BTreeSet<PathBuf>) {
    let Ok(entries) = fs::read_dir(base) else {
        return;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if entry.file_type().is_ok_and(|t| t.is_dir()) {
            codex_paths(&path, paths);
        } else {
            let name = filename(&path);
            if name.starts_with("rollout-")
                && (name.ends_with(".jsonl") || name.ends_with(".jsonl.zst"))
            {
                paths.insert(path.canonicalize().unwrap_or(path));
            }
        }
    }
}

fn cached(
    path: &Path,
    provider: &str,
    after: &str,
    cutoff: i128,
    cache: &Value,
) -> io::Result<Option<Value>> {
    let stat = path.metadata()?;
    let mtime = i128::from(stat.mtime()) * 1_000_000_000 + i128::from(stat.mtime_nsec());
    let ctime = i128::from(stat.ctime()) * 1_000_000_000 + i128::from(stat.ctime_nsec());
    if mtime < cutoff && ctime < cutoff {
        return Ok(None);
    }
    let token = json!([3, after, mtime, ctime, stat.len()]);
    let old = &cache[path.to_string_lossy().as_ref()];
    if old["stat"] == token {
        return Ok(Some(old.clone()));
    }
    let mut source = read_source(path, provider, after)?;
    source["stat"] = token;
    Ok(Some(source))
}

fn identity(item: &Value) -> Option<(&str, &str, &str)> {
    Some((
        item["provider"].as_str()?,
        item["session"].as_str()?,
        item["source_hash"].as_str()?,
    ))
}

pub fn discover(
    home: &Path,
    after: &str,
    cache: &Value,
    signals: &Value,
) -> Result<(Value, Value, Value, Value, Value)> {
    // Older clients hashed a different text representation of structured output.
    // An identical input line in the same session keeps its original ledger ID.
    let known: HashMap<_, _> = signals
        .as_object()
        .ok_or("invalid signals")?
        .iter()
        .filter_map(|(id, item)| Some((identity(item)?, id)))
        .collect();
    let after = utc(after)?;
    let cutoff = i128::from(
        DateTime::parse_from_rfc3339(&after)
            .map_err(|_| "invalid cutoff")?
            .timestamp_micros(),
    ) * 1_000;
    let mut sources = Map::new();
    let mut gaps = Vec::new();
    let mut counts = json!({});
    let mut claude = BTreeSet::new();
    let mut codex = BTreeSet::new();
    let projects = home.join(".claude/projects");
    if projects.is_dir() {
        for pattern in ["*/*.jsonl", "*/*/subagents/*.jsonl"] {
            for path in matching(&projects, pattern) {
                claude.insert(path.canonicalize().unwrap_or(path));
            }
        }
    } else {
        gaps.push(format!("Unavailable {}", projects.display()));
    }
    for dir in [".codex/sessions", ".codex/archived_sessions"] {
        let base = home.join(dir);
        if base.is_dir() {
            codex_paths(&base, &mut codex);
        } else {
            gaps.push(format!("Unavailable {}", base.display()));
        }
    }
    for (provider, paths) in [("Claude", claude), ("Codex", codex)] {
        counts[provider] = json!(paths.len());
        for path in paths {
            let name = filename(&path);
            let mut info = match cached(&path, provider, &after, cutoff, cache) {
                Ok(Some(info)) => info,
                Ok(None) => continue,
                Err(err) => {
                    let message = match err.kind() {
                        io::ErrorKind::NotFound => "FileNotFoundError",
                        io::ErrorKind::PermissionDenied => "PermissionError",
                        io::ErrorKind::IsADirectory => "IsADirectoryError",
                        io::ErrorKind::UnexpectedEof => "EOFError",
                        _ if name.ends_with(".zst") => "ZstdError",
                        _ => "OSError",
                    };
                    gaps.push(format!("{name} {message}"));
                    continue;
                }
            };
            let invalid = "invalid transcript cache";
            let bad = info["bad"].as_array().ok_or(invalid)?;
            if !bad.is_empty() {
                let lines = bad
                    .iter()
                    .map(Value::to_string)
                    .collect::<Vec<_>>()
                    .join(", ");
                gaps.push(format!("{name} unreadable lines [{lines}]"));
            }
            for pending in info["unmatched"].as_array().ok_or(invalid)? {
                gaps.push(format!(
                    "{name} scheduled turn needs inspection at line {}",
                    pending[0]
                ));
            }
            for item in info["inputs"].as_array_mut().ok_or(invalid)? {
                if let Some(id) = identity(item).and_then(|k| known.get(&k)) {
                    item["id"] = json!(id);
                }
            }
            sources.insert(path.to_string_lossy().into_owned(), info);
        }
    }
    let (records, versions) = index(&sources)?;
    Ok((
        Value::Object(sources),
        records,
        versions,
        json!(gaps),
        counts,
    ))
}

fn sql_value(v: Sql) -> Option<Value> {
    Some(match v {
        Sql::Null => Value::Null,
        Sql::Integer(n) => json!(n),
        Sql::Real(n) => json!(n),
        Sql::Text(s) => Value::String(s),
        Sql::Blob(_) => return None,
    })
}

fn codex_schedules(home: &Path, tasks: &mut Vec<Value>) -> Option<()> {
    let db = home.join(".codex/sqlite/codex.db");
    let conn = Connection::open_with_flags(db, OpenFlags::SQLITE_OPEN_READ_ONLY).ok()?;
    let mut stmt = conn
        .prepare(
            "SELECT id, last_run_at, next_run_at, rrule FROM automations
        WHERE status = 'ACTIVE' AND instr(prompt, ?) = 0",
        )
        .ok()?;
    let mut rows = stmt.query([MARKER]).ok()?;
    while let Some(row) = rows.next().ok()? {
        let task = sql_value(row.get(0).ok()?)?;
        tasks.push(json!({"provider":"Codex","task":identifier(&task)?,
            "last":sql_value(row.get(1).ok()?)?,"next":sql_value(row.get(2).ok()?)?,
            "rule":sql_value(row.get(3).ok()?)?}));
    }
    Some(())
}

fn claude_schedules(path: &Path, tasks: &mut Vec<Value>) -> Option<()> {
    let catalog: Value = serde_json::from_slice(&fs::read(path).ok()?).ok()?;
    for item in catalog["scheduledTasks"].as_array()? {
        item.as_object()?;
        if truthy(&item["enabled"]) {
            tasks.push(json!({"provider":"Claude","task":identifier(&item["id"])?,
                "last":item["lastRunAt"],"due":item["lastScheduledFor"],
                "rule":item.get("cronExpression").unwrap_or(&item["fireAt"])}));
        }
    }
    Some(())
}

/// Inspect due tasks even when no transcript appeared. Read only IDs and timing.
pub fn schedules(home: &Path) -> (Value, Value) {
    let mut tasks = Vec::new();
    let mut missing = Vec::new();
    if codex_schedules(home, &mut tasks).is_none() {
        missing.push("Codex schedule unavailable");
    }
    let base = home.join("Library/Application Support/Claude/claude-code-sessions");
    let mut catalogs = matching(&base, "*/*/scheduled-tasks.json").peekable();
    if catalogs.peek().is_none() {
        missing.push("Claude schedule unavailable");
    }
    for path in catalogs {
        if claude_schedules(&path, &mut tasks).is_none() {
            missing.push("Claude schedule unavailable");
        }
    }
    fn task_key(task: &Value) -> (Option<&str>, Option<&str>) {
        (task["provider"].as_str(), task["task"].as_str())
    }
    tasks.sort_by(|a, b| task_key(a).cmp(&task_key(b)));
    (Value::Array(tasks), json!(missing))
}
