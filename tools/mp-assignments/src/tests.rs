use super::Store;
use rusqlite::Connection;
use serde_json::{Value, json};
use tempfile::NamedTempFile;

fn batch() -> Value {
    let event = json!({"at": "2026-01-01T00:00:00Z", "type": "Start", "data": "{}"});
    json!({"expected": 0, "events": [event, event]})
}

fn setup() -> (NamedTempFile, NamedTempFile, Connection) {
    let task = NamedTempFile::new().unwrap();
    let database = NamedTempFile::new().unwrap();
    let grant = json!({"database": database.path(), "stream": "one", "write": true});
    std::fs::write(task.path(), grant.to_string()).unwrap();
    let db = Connection::open(database.path()).unwrap();
    db.execute_batch(
        "CREATE TABLE task_events(stream TEXT, seq INTEGER, at TEXT, kind TEXT, payload TEXT,
                                  PRIMARY KEY(stream,seq));",
    )
    .unwrap();
    (task, database, db)
}

fn count(db: &Connection) -> i64 {
    db.query_row("SELECT count(*) FROM task_events", [], |row| row.get(0))
        .unwrap()
}

#[test]
fn failed_second_insert_rolls_back_the_first() {
    let (task, _database, db) = setup();
    db.execute_batch(
        "CREATE TRIGGER stop BEFORE INSERT ON task_events WHEN NEW.seq = 2
         BEGIN SELECT RAISE(ABORT, 'second insert'); END;",
    )
    .unwrap();
    let scope = std::sync::OnceLock::new();
    let store = Store::open(task.path(), true, &scope).unwrap();
    assert_eq!(store.append(batch()), Err("register unavailable"));
    assert_eq!(count(&db), 0);
    db.execute_batch("DROP TRIGGER stop").unwrap();
    let store = Store::open(task.path(), true, &scope).unwrap();
    assert_eq!(store.append(batch()), Ok(json!({"version": 2})));
    assert_eq!(count(&db), 2);
}

#[test]
fn changed_grant_does_not_authorize_an_already_open_writer() {
    let (task, database, db) = setup();
    let store = Store::open(task.path(), true, &std::sync::OnceLock::new()).unwrap();
    let replacement = json!({"database": database.path(), "stream": "two", "write": true});
    std::fs::write(task.path(), replacement.to_string()).unwrap();
    assert_eq!(store.append(batch()), Err("access denied"));
    assert_eq!(count(&db), 0);
}

#[test]
fn one_process_cannot_switch_streams_or_databases_between_calls() {
    let (task, database, db) = setup();
    let (_, other, second) = setup();
    let scope = std::sync::OnceLock::new();
    let append = || {
        let store = Store::open(task.path(), true, &scope)?;
        store.append(batch())
    };
    assert_eq!(append(), Ok(json!({"version": 2})));
    for (path, stream) in [(database.path(), "two"), (other.path(), "one")] {
        let replacement = json!({"database": path, "stream": stream, "write": true});
        std::fs::write(task.path(), replacement.to_string()).unwrap();
        assert_eq!(append(), Err("access denied"));
        assert_eq!(count(&db), 2);
        assert_eq!(count(&second), 0);
    }
}

#[test]
fn exact_json_text_preserves_nested_keys_and_large_numeric_ids_on_retry() {
    let (task, _database, db) = setup();
    let scope = std::sync::OnceLock::new();
    let append = |data: &str| {
        let mut args = batch();
        args["events"][0]["data"] = json!(data);
        Store::open(task.path(), true, &scope)?.append(args)
    };
    let first = r#"{"id":1208925819614629174706177,"nested":{"$serde_json::private::Number":"5"}}"#;
    assert_eq!(append(first), Ok(json!({"version": 2})));
    assert_eq!(append(first), Ok(json!({"version": 2})));
    let replay = Store::open(task.path(), false, &scope)
        .unwrap()
        .read()
        .unwrap();
    let stored: String = db
        .query_row("SELECT payload FROM task_events WHERE seq=1", [], |row| {
            row.get(0)
        })
        .unwrap();
    assert_eq!(stored, first);
    assert_eq!(replay["events"][0]["data"], first);
    assert_eq!(
        append(&first.replace("177,", "178,")),
        Err("version conflict")
    );
    assert_eq!(append(&first.replace(',', ", ")), Err("version conflict"));
    assert_eq!(count(&db), 2);
}

#[test]
fn invalid_data_rejects_the_entire_batch() {
    let (task, _database, db) = setup();
    let scope = std::sync::OnceLock::new();
    for bad in [
        json!({}),
        json!("[]"),
        json!("null"),
        json!("{"),
        json!("{}{}"),
        json!(r#"{"a":NaN}"#),
    ] {
        let mut args = batch();
        args["events"][1]["data"] = bad;
        let writer = Store::open(task.path(), true, &scope).unwrap();
        assert_eq!(writer.append(args), Err("invalid batch"));
        assert_eq!(count(&db), 0);
    }
    let writer = Store::open(task.path(), true, &scope).unwrap();
    assert_eq!(writer.append(batch()), Ok(json!({"version": 2})));
}

#[test]
fn allow_a_directory_alias_but_never_a_database_symlink() {
    let (task, database, db) = setup();
    let folder = tempfile::tempdir().unwrap();
    let dir_alias = folder.path().join("dir");
    let db_alias = folder.path().join("db");
    std::os::unix::fs::symlink(database.path().parent().unwrap(), &dir_alias).unwrap();
    std::os::unix::fs::symlink(database.path(), &db_alias).unwrap();
    let append = |path| {
        let grant = json!({"database": path, "stream": "one", "write": true});
        std::fs::write(task.path(), grant.to_string()).unwrap();
        Store::open(task.path(), true, &std::sync::OnceLock::new())?.append(batch())
    };
    assert_eq!(append(db_alias), Err("register unavailable"));
    assert_eq!(count(&db), 0);
    let path = dir_alias.join(database.path().file_name().unwrap());
    assert_eq!(append(path), Ok(json!({"version": 2})));
    assert_eq!(count(&db), 2);
}
