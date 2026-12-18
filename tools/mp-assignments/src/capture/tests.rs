use super::{discover, schedules};
use rusqlite::Connection;
use serde_json::{Value, json};
use std::{
    fs::{self, OpenOptions},
    io::Write,
    os::unix::fs::symlink,
    path::{Path, PathBuf},
};
use tempfile::{TempDir, tempdir};

const AFTER: &str = "2025-01-01T00:00:00Z";

fn histories() -> (TempDir, PathBuf, PathBuf, PathBuf) {
    let home = tempdir().unwrap();
    let claude = home.path().join(".claude/projects/ssh-example/a.jsonl");
    let codex = home
        .path()
        .join(".codex/sessions/2025/01/01/rollout-b.jsonl");
    let archive = home.path().join(".codex/archived_sessions");
    for dir in [claude.parent().unwrap(), codex.parent().unwrap(), &archive] {
        fs::create_dir_all(dir).unwrap();
    }
    (home, claude, codex, archive)
}

fn write(path: &Path, rows: &[Value]) {
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    let mut file = OpenOptions::new()
        .create(true)
        .append(true)
        .open(path)
        .unwrap();
    for row in rows {
        writeln!(file, "{row}").unwrap();
    }
}

fn at(second: u32) -> String {
    format!("2025-01-01T00:00:{second:02}Z")
}

fn message(i: u32) -> Value {
    json!({"type":"user","timestamp":at(i),"sessionId":"a","uuid":format!("m{i}"),"message":{"content":"private text"}})
}

fn codex(i: u32, kind: &str, payload: Value) -> Value {
    json!({"type":kind,"timestamp":at(i),"payload":payload})
}

fn item(i: u32, payload: Value) -> Value {
    codex(i, "response_item", payload)
}

fn source<'a>(sources: &'a Value, path: &Path) -> &'a Value {
    &sources[path.canonicalize().unwrap().to_str().unwrap()]
}

fn fields(rows: &Value, field: &str) -> Value {
    Value::Array(
        rows.as_object()
            .unwrap()
            .values()
            .map(|r| r[field].clone())
            .collect(),
    )
}

#[test]
fn ssh_copies_workers_and_attachments() {
    let (home, path, _, _) = histories();
    let mut meta = message(2);
    meta["isMeta"] = json!(true);
    let mut side = message(3);
    side["isSidechain"] = json!(true);
    let mut tool = message(4);
    tool["message"]["content"] = json!([{"type":"tool_result"}]);
    write(&path, &[message(1), meta, side, tool]);
    let dir = path.parent().unwrap();
    symlink(dir, dir.with_file_name("alias")).unwrap();
    let mut attachment = message(5);
    attachment["sessionId"] = json!("copy");
    attachment["message"]["content"] = json!([{"type":"image"}]);
    write(&dir.join("copy.jsonl"), &[message(1), attachment]);
    write(&dir.join("agent-child.jsonl"), &[message(6)]);
    let child = dir.join("a/subagents/agent-1.jsonl");
    write(&child, &[message(7)]);
    let (sources, rows, versions, gaps, counts) =
        discover(home.path(), AFTER, &json!({}), &json!({})).unwrap();
    assert_eq!(gaps, json!([]));
    assert_eq!(counts, json!({"Claude":4,"Codex":0}));
    assert_eq!(fields(&rows, "session"), json!(["a", "copy"]));
    assert_eq!(fields(&rows, "line"), json!([1, 2]));
    assert!(!json!([sources, rows]).to_string().contains("private text"));
    write(&child, &[message(8)]);
    let (_, again, changed, _, _) = discover(home.path(), AFTER, &sources, &json!({})).unwrap();
    assert_eq!(again, rows);
    assert_ne!(changed["a"], versions["a"]);
}

#[test]
fn archive_and_cutoff() {
    let (home, _, path, archive) = histories();
    write(
        &path,
        &[
            codex(0, "session_meta", json!({"id":"b","source":"vscode"})),
            item(0, json!({"role":"user","content":"earlier"})),
            item(
                1,
                json!({"role":"user","id":"u","content":[{"type":"input_text","text":"private text"}]}),
            ),
            codex(
                1,
                "event_msg",
                json!({"type":"user_message","message":"private text"}),
            ),
            item(
                2,
                json!({"role":"user","content":"<send_user_message_question_reply>yes"}),
            ),
        ],
    );
    let worker = json!({"subagent":{"thread_spawn":{"parent_thread_id":"b"}}});
    write(
        &path.with_file_name("rollout-c.jsonl"),
        &[
            codex(1, "session_meta", json!({"id":"c","source":worker})),
            item(3, json!({"role":"user","content":"work"})),
        ],
    );
    let (sources, rows, versions, gaps, _) =
        discover(home.path(), AFTER, &json!({}), &json!({})).unwrap();
    assert_eq!(gaps, json!([]));
    assert_eq!(
        versions.as_object().unwrap().keys().collect::<Vec<_>>(),
        ["b"]
    );
    assert_eq!(fields(&rows, "signal"), json!(["request", "reply"]));
    assert_eq!(fields(&rows, "earlier_thread"), json!([true, true]));
    assert!(!json!([sources, rows]).to_string().contains("private text"));
    fs::rename(&path, archive.join(path.file_name().unwrap())).unwrap();
    let (cache, again, changed, gaps, _) =
        discover(home.path(), AFTER, &sources, &json!({})).unwrap();
    assert_eq!(gaps, json!([]));
    assert_eq!(again, rows);
    assert_eq!(versions, changed);
    let (_, later, _, _, _) = discover(home.path(), &at(1), &cache, &json!({})).unwrap();
    assert_eq!(fields(&later, "signal"), json!(["reply"]));
}

#[test]
fn scheduled_turn_and_observer() {
    let (home, claude, path, _) = histories();
    let trigger = codex(
        1,
        "event_msg",
        json!({"type":"task_started","turn_attribution":{"turn_trigger":"cron"}}),
    );
    let mut scheduled = message(1);
    scheduled["origin"] = json!({"subkind":"scheduled-trigger"});
    scheduled["isMeta"] = json!(true);
    write(&claude, &[scheduled]);
    write(
        &path,
        &[
            codex(0, "session_meta", json!({"id":"b"})),
            trigger.clone(),
            trigger.clone(),
            item(2, json!({"role":"user","content":"run"})),
        ],
    );
    let (src, rows, versions, gaps, _) =
        discover(home.path(), AFTER, &json!({}), &json!({})).unwrap();
    assert_eq!(
        gaps,
        json!(["rollout-b.jsonl scheduled turn needs inspection at line 2"])
    );
    assert_eq!(fields(&rows, "signal"), json!(["scheduled", "scheduled"]));
    write(
        &path,
        &[
            trigger,
            item(3, json!({"role":"developer","content":"context"})),
            item(
                4,
                json!({"type":"function_call_output","name":"automation_run","output":"<heartbeat>mp-metrics-observer-test"}),
            ),
            item(5, json!({"role":"assistant","content":"finished"})),
        ],
    );
    let (_, again, changed, warnings, _) = discover(home.path(), AFTER, &src, &json!({})).unwrap();
    assert_eq!(rows, again);
    assert_eq!(changed, versions);
    assert_eq!(warnings, gaps);
}

#[test]
fn malformed_evidence_is_a_gap() {
    let (home, path, _, archive) = histories();
    let mut invalid = message(2);
    invalid["timestamp"] = json!("invalid");
    write(
        &path,
        &[message(1), invalid, json!({"type":"user","message":null})],
    );
    fs::write(archive.join("rollout-b.jsonl.zst"), b"corrupt").unwrap();
    let (sources, rows, _, gaps, _) = discover(home.path(), AFTER, &json!({}), &json!({})).unwrap();
    assert_eq!(rows.as_object().unwrap().len(), 1);
    assert_eq!(source(&sources, &path)["bad"], json!([2, 3]));
    assert_eq!(gaps.as_array().unwrap().len(), 2);
    assert!(
        gaps.as_array()
            .unwrap()
            .iter()
            .any(|g| g.as_str().unwrap().contains("rollout-b"))
    );
}

#[test]
fn damaged_worker_link_does_not_create_a_user_request() {
    let (home, _, path, _) = histories();
    let worker = json!({"subagent":{"thread_spawn":{"parent_thread_id":["b"]}}});
    write(
        &path,
        &[
            codex(0, "session_meta", json!({"id":"c","source":worker})),
            item(1, json!({"role":"user","content":"worker brief"})),
        ],
    );
    let (sources, rows, _, gaps, _) = discover(home.path(), AFTER, &json!({}), &json!({})).unwrap();
    assert_eq!(gaps, json!(["rollout-b.jsonl unreadable lines [1]"]));
    assert_eq!(source(&sources, &path)["bad"], json!([1]));
    assert_eq!(rows, json!({}));
}

#[test]
fn compressed_history() {
    let (home, _, _, archive) = histories();
    let path = archive.join("rollout-b.jsonl.zst");
    let meta = codex(0, "session_meta", json!({"id":"b"}));
    let user = item(1, json!({"role":"user","content":"ask"}));
    let data = format!("{meta}\n{user}");
    fs::write(&path, zstd::encode_all(data.as_bytes(), 0).unwrap()).unwrap();
    let (_, records, _, gaps, _) = discover(home.path(), AFTER, &json!({}), &json!({})).unwrap();
    assert_eq!(gaps, json!([]));
    assert_eq!(fields(&records, "line"), json!([2]));
    fs::write(&path, b"unavailable").unwrap();
    let (_, records, _, gaps, _) = discover(home.path(), AFTER, &json!({}), &json!({})).unwrap();
    assert_eq!(records, json!({}));
    assert_eq!(gaps.as_array().unwrap().len(), 1);
    assert!(gaps[0].as_str().unwrap().contains("rollout-b"));
}

#[test]
fn schedule_sources() {
    let home = tempdir().unwrap();
    let (tasks, missing) = schedules(home.path());
    assert_eq!(tasks, json!([]));
    assert_eq!(
        missing,
        json!(["Codex schedule unavailable", "Claude schedule unavailable"])
    );
    let db = home.path().join(".codex/sqlite/codex.db");
    fs::create_dir_all(db.parent().unwrap()).unwrap();
    Connection::open(&db).unwrap().execute_batch("
        CREATE TABLE automations(id, last_run_at, next_run_at, rrule, status, prompt);
        INSERT INTO automations VALUES ('check', 1, 2, 'daily', 'ACTIVE', 'private text'),
                                       ('self', 1, 2, 'daily', 'ACTIVE', 'mp-metrics-observer-test');").unwrap();
    let catalog = home
        .path()
        .join("Library/Application Support/Claude/claude-code-sessions/a/b/scheduled-tasks.json");
    fs::create_dir_all(catalog.parent().unwrap()).unwrap();
    fs::write(
        &catalog,
        json!({"scheduledTasks":[{"id":"example","enabled":true,"prompt":"private text"}]})
            .to_string(),
    )
    .unwrap();
    let (tasks, missing) = schedules(home.path());
    assert_eq!(missing, json!([]));
    assert_eq!(
        tasks,
        json!([
            {"provider":"Claude","task":"example","last":null,"due":null,"rule":null},
            {"provider":"Codex","task":"check","last":1,"next":2,"rule":"daily"}
        ])
    );
    assert!(!tasks.to_string().contains("private text"));
    fs::write(&catalog, r#"{"scheduledTasks": null}"#).unwrap();
    let (tasks, missing) = schedules(home.path());
    assert_eq!(
        tasks,
        json!([{"provider":"Codex","task":"check","last":1,"next":2,"rule":"daily"}])
    );
    assert_eq!(missing, json!(["Claude schedule unavailable"]));
}

#[test]
fn keeps_existing_ids_hashes_and_timestamps() {
    let (home, _, path, _) = histories();
    let row = r#"{"timestamp":"2025-01-01T09:00:01.12345678+09:00","type":"response_item","payload":{"role":"user","content":"hi"}}"#;
    fs::write(&path, format!("{row}\r\n")).unwrap();
    let (sources, rows, _, gaps, _) = discover(home.path(), AFTER, &json!({}), &json!({})).unwrap();
    let hash = "f6d0fba33fb60d118fd9c597a452ca76c91d625a883aa54d3963662b6e22e900";
    assert_eq!(gaps, json!([]));
    assert_eq!(fields(&rows, "id"), json!(["3387d434f9b11188"]));
    assert_eq!(fields(&rows, "at"), json!(["2025-01-01T00:00:01.123456Z"]));
    assert_eq!(fields(&rows, "source_hash"), json!([hash]));
    assert_eq!(source(&sources, &path)["fingerprint"], hash);
}

#[test]
fn excerpt_requires_a_matching_source_and_truncates_by_character() {
    let (home, _, _, archive) = histories();
    let path = archive.join("rollout-b.jsonl.zst");
    let user = item(1, json!({"role":"user","content":"あ".repeat(351)}));
    fs::write(
        &path,
        zstd::encode_all(format!("{}\n{user}\n", json!({})).as_bytes(), 0).unwrap(),
    )
    .unwrap();
    let (_, records, _, _, _) = discover(home.path(), AFTER, &json!({}), &json!({})).unwrap();
    let hashes = fields(&records, "source_hash");
    let hash = hashes[0].as_str().unwrap();
    assert_eq!(
        super::excerpt(&path, 2, hash, true).unwrap(),
        "あ".repeat(350)
    );
    assert_eq!(
        super::excerpt(&path, 1, hash, true).unwrap_err(),
        "source changed, scan again"
    );
    assert_eq!(
        super::excerpt(&path, 3, hash, true).unwrap_err(),
        "source changed, scan again"
    );
}

#[test]
fn timestamps_allow_explicit_offsets_and_reject_missing_zones() {
    for value in [
        "2025-01-01T09:00+09:00",
        "2025-01-01T09:00:00+0900",
        "2025-01-01T00:00Z",
        "2025-01-01 00:00:00+00:00",
    ] {
        assert_eq!(super::utc(value).unwrap(), "2025-01-01T00:00:00.000000Z");
    }
    let home = tempdir().unwrap();
    assert_eq!(
        discover(home.path(), "2025-01-01T00:00:00", &json!({}), &json!({})).unwrap_err(),
        "ambiguous time"
    );
    assert_eq!(fs::read_dir(home.path()).unwrap().count(), 0);
}
