//! Opt-in hook installation and best-effort turn observation for the two local clients.
use crate::{Result, assignments, home};
use serde::de::{self, Deserialize, Deserializer, MapAccess, SeqAccess, Visitor};
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use std::{
    fmt::{self, Write as _},
    fs::{self, File, Permissions},
    io::{self, Read, Write},
    os::unix::fs::PermissionsExt,
    path::Path,
    sync::mpsc,
    time::Duration,
};
use tempfile::NamedTempFile;

const SETTINGS: [(&str, &str); 2] = [
    ("Claude", ".claude/settings.json"),
    ("Codex", ".codex/hooks.json"),
];
const EVENTS: [&str; 2] = ["UserPromptSubmit", "Stop"];

// A normal Value parse would silently discard duplicate keys, including permission rules.
struct Settings(Value);

impl<'de> Deserialize<'de> for Settings {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> std::result::Result<Self, D::Error> {
        deserializer.deserialize_any(SettingsVisitor)
    }
}

struct SettingsVisitor;

impl<'de> Visitor<'de> for SettingsVisitor {
    type Value = Settings;

    fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str("JSON settings with unique keys")
    }

    fn visit_map<M: MapAccess<'de>>(self, mut map: M) -> std::result::Result<Settings, M::Error> {
        let mut fields = Map::new();
        while let Some(key) = map.next_key::<String>()? {
            if fields.contains_key(&key) {
                return Err(de::Error::custom("duplicate key in settings"));
            }
            fields.insert(key, map.next_value::<Settings>()?.0);
        }
        Ok(Settings(Value::Object(fields)))
    }

    fn visit_seq<S: SeqAccess<'de>>(self, mut seq: S) -> std::result::Result<Settings, S::Error> {
        let mut items = Vec::new();
        while let Some(item) = seq.next_element::<Settings>()? {
            items.push(item.0);
        }
        Ok(Settings(Value::Array(items)))
    }

    fn visit_unit<E>(self) -> std::result::Result<Settings, E> {
        Ok(Settings(Value::Null))
    }
    fn visit_str<E>(self, v: &str) -> std::result::Result<Settings, E> {
        Ok(Settings(v.into()))
    }
    fn visit_bool<E>(self, v: bool) -> std::result::Result<Settings, E> {
        Ok(Settings(v.into()))
    }
    fn visit_i64<E>(self, v: i64) -> std::result::Result<Settings, E> {
        Ok(Settings(v.into()))
    }
    fn visit_u64<E>(self, v: u64) -> std::result::Result<Settings, E> {
        Ok(Settings(v.into()))
    }
    fn visit_f64<E>(self, v: f64) -> std::result::Result<Settings, E> {
        Ok(Settings(v.into()))
    }
}

fn quote(path: &Path) -> Result<String> {
    let text = path.to_str().ok_or("expected a UTF-8 executable path")?;
    if text
        .bytes()
        .all(|c| c.is_ascii_alphanumeric() || b"_@%+=:,./-".contains(&c))
    {
        return Ok(text.to_owned());
    }
    Ok(format!("'{}'", text.replace('\'', "'\"'\"'")))
}

fn legacy_hook(command: &str, suffix: &str) -> bool {
    let Some(interpreter) = command.strip_suffix(suffix) else {
        return false;
    };
    let name = interpreter
        .trim_end_matches('\'')
        .rsplit('/')
        .next()
        .unwrap_or_default();
    name.strip_prefix("python")
        .is_some_and(|version| version.bytes().all(|c| c.is_ascii_digit() || c == b'.'))
}

fn prepare(path: &Path, provider: &str, exe: &Path) -> Result<Option<NamedTempFile>> {
    let (mut settings, mode) = match path.symlink_metadata() {
        Ok(meta) if meta.is_file() => {
            let bytes = fs::read(path).map_err(|_| "cannot read settings")?;
            let settings = serde_json::from_slice::<Settings>(&bytes).map_err(|e| e.to_string())?;
            (settings.0, meta.permissions().mode() & 0o777)
        }
        Ok(_) => return Err("refusing to replace a settings symlink or special file".into()),
        Err(e) if e.kind() == io::ErrorKind::NotFound => (json!({}), 0o600),
        Err(_) => return Err("cannot inspect settings".into()),
    };
    let command = format!("{} hook {provider}", quote(exe)?);
    let legacy = format!(" -B {} {provider}", quote(&exe.with_file_name("hooks.py"))?);
    let entry = json!({"type":"command","command":command,"async":true,"timeout":15});
    let hooks = settings
        .as_object_mut()
        .ok_or("expected a settings object")?
        .entry("hooks")
        .or_insert_with(|| json!({}))
        .as_object_mut()
        .ok_or("expected a hooks object")?;
    let mut changed = false;
    for event in EVENTS {
        let groups = hooks
            .entry(event)
            .or_insert_with(|| json!([]))
            .as_array_mut()
            .ok_or_else(|| format!("expected an array at hooks.{event}"))?;
        let mut exists = false;
        for group in groups.iter_mut() {
            let handlers = group["hooks"]
                .as_array_mut()
                .ok_or_else(|| format!("invalid hook group at hooks.{event}"))?;
            for handler in handlers {
                if !handler.is_object() {
                    return Err(format!("invalid hook group at hooks.{event}"));
                }
                if let Some(cmd) = handler["command"].as_str() {
                    if cmd == command {
                        exists = true;
                    } else if handler["type"] == "command" && legacy_hook(cmd, &legacy) {
                        handler["command"] = json!(command);
                        exists = true;
                        changed = true;
                    }
                }
            }
        }
        if !exists {
            groups.push(json!({"hooks":[entry]}));
            changed = true;
        }
    }
    if !changed {
        return Ok(None);
    }
    let directory = path.parent().ok_or("missing settings directory")?;
    fs::create_dir_all(directory).map_err(|_| "cannot create settings directory")?;
    let mut temp = NamedTempFile::new_in(directory).map_err(|_| "cannot stage settings")?;
    serde_json::to_writer_pretty(&mut temp, &settings).map_err(|_| "cannot write settings")?;
    temp.write_all(b"\n").map_err(|_| "cannot write settings")?;
    temp.as_file()
        .set_permissions(Permissions::from_mode(mode))
        .map_err(|_| "cannot preserve settings permissions")?;
    temp.as_file()
        .sync_all()
        .map_err(|_| "cannot sync settings")?;
    Ok(Some(temp))
}

fn install_in(base: &Path, exe: &Path) -> Result<()> {
    // Validate both files before replacing either. Leave client trust and enablement unchanged.
    let mut changes = Vec::new();
    for (provider, relative) in SETTINGS {
        let path = base.join(relative);
        if let Some(temp) = prepare(&path, provider, exe)
            .map_err(|error| format!("Cannot install mp hooks in {relative}: {error}"))?
        {
            changes.push((temp, path, relative));
        }
    }
    for (temp, path, relative) in changes {
        temp.persist(path)
            .map_err(|_| format!("Cannot replace {relative}"))?;
    }
    Ok(())
}

pub fn install() -> Result<()> {
    let exe = std::env::current_exe().map_err(|_| "cannot find hook executable")?;
    install_in(&home()?, &exe)
}

fn turn_key(provider: &str, session: &str, event: &str, turn: &str) -> Result<String> {
    // Match Python json.dumps with ASCII escapes, UTF-16 surrogate pairs and spaces after commas.
    // The other three fields have already been restricted to safe ASCII identifiers.
    let mut bytes = format!(r#"["{provider}", "{session}", "{event}", "#);
    for ch in json!(turn).to_string().chars() {
        if ch < '\x7f' {
            bytes.push(ch)
        } else {
            for code in ch.encode_utf16(&mut [0; 2]) {
                write!(&mut bytes, "\\u{code:04x}").map_err(|_| "cannot encode turn")?;
            }
        }
    }
    bytes.push(']');
    Ok(format!("{:x}", Sha256::digest(bytes)))
}

fn record(provider: &str, data: &Value) -> Result<Option<Value>> {
    if !data.is_object() || !matches!(provider, "Claude" | "Codex") {
        return Err("invalid hook input".into());
    }
    let event = data["hook_event_name"].as_str().unwrap_or_default();
    if !EVENTS.contains(&event) || (!data["agent_id"].is_null() && data["agent_id"] != "") {
        return Ok(None);
    }
    let session = data["session_id"].as_str().unwrap_or_default();
    if !(1..=160).contains(&session.len())
        || !session
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_.:-".contains(&b))
    {
        return Err("invalid hook input".into());
    }
    let turn = data["turn_id"]
        .as_str()
        .filter(|s| !s.is_empty())
        .or_else(|| data["prompt_id"].as_str());
    let key = if let Some(id) = turn.filter(|s| !s.trim().is_empty()) {
        turn_key(provider, session, event, id)?
    } else {
        // Identical prompts can belong to different turns. Never use the prompt as an identifier.
        let mut entropy = [0; 32];
        File::open("/dev/urandom")
            .and_then(|mut f| f.read_exact(&mut entropy))
            .map_err(|_| "session observation failed")?;
        format!("{:x}", Sha256::digest(entropy))
    };
    Ok(Some(
        json!({"provider":provider,"session":session,"phase":event,"key":key}),
    ))
}

pub fn observe(provider: &str) {
    let data =
        serde_json::from_reader(io::stdin().lock()).map_err(|_| "invalid hook input".to_string());
    let record = match data.and_then(|data| record(provider, &data)) {
        Ok(Some(r)) => r,
        Ok(None) => return,
        Err(reason) => {
            eprintln!("mp: {reason}");
            return;
        }
    };
    // Bound the standalone hook process even if a history scan stalls. Never echo client errors.
    let (send, recv) = mpsc::channel();
    let started = std::thread::Builder::new().spawn(move || {
        let _ = send.send(assignments::execute("observe", record).is_ok());
    });
    if started.is_err() || recv.recv_timeout(Duration::from_secs(12)) != Ok(true) {
        eprintln!("mp: session observation failed");
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    // The ledger contains keys from the original Python hooks, including non-ASCII turn IDs.
    #[test]
    fn recognizes_existing_turn_keys() {
        for (turn, expected) in [
            (
                "turn-1",
                "0b899a207fe6be4f9790bd25234fa1d54a3423dace110766a07d8a378bc8909a",
            ),
            (
                "é😀\n\"\\\x7f",
                "d2083941b85023594610c05318062ec4ac3347556e2496818cb2c7f2bb5f5b2b",
            ),
        ] {
            let input =
                json!({"session_id":"s-1","hook_event_name":"UserPromptSubmit","prompt_id":turn});
            assert_eq!(record("Claude", &input).unwrap().unwrap()["key"], expected);
        }
    }

    // A repeated field outside the hook groups could silently erase an existing permission.
    #[test]
    fn refuses_nested_duplicate_keys_before_installing_either_file() {
        let tmp = tempfile::tempdir().unwrap();
        let file = tmp.path().join(".codex/hooks.json");
        fs::create_dir(file.parent().unwrap()).unwrap();
        let original = r#"{"permissions":{"deny":["a"],"d\u0065ny":[]}}"#;
        fs::write(&file, original).unwrap();
        let err = install_in(tmp.path(), Path::new("/bin/mp-assignments")).unwrap_err();
        assert!(
            err.contains("hooks.json") && err.contains("duplicate key"),
            "{err}"
        );
        assert_eq!(fs::read_to_string(file).unwrap(), original);
        assert!(!tmp.path().join(".claude/settings.json").exists());
    }

    // A legacy command and a new command together would count an ID-less prompt twice.
    #[test]
    fn replaces_only_the_same_installation_without_duplicate_handlers() {
        let tmp = tempfile::tempdir().unwrap();
        let file = tmp.path().join(".claude/settings.json");
        fs::create_dir(file.parent().unwrap()).unwrap();
        let old = "/usr/bin/python3 -B '/some path/hooks.py' Claude";
        let other = "/usr/bin/python3 -B '/other path/hooks.py' Claude";
        let original = json!({"hooks":{
            "Stop":[{"hooks":[{"type":"command","command":old}]}],
            "UserPromptSubmit":[{"hooks":[{"type":"command","command":other}]}]
        }});
        fs::write(&file, original.to_string()).unwrap();
        install_in(tmp.path(), Path::new("/some path/mp-assignments")).unwrap();
        let settings: Value = serde_json::from_slice(&fs::read(file).unwrap()).unwrap();
        assert_eq!(
            settings["hooks"]["Stop"],
            json!([{"hooks":[{"type":"command","command":"'/some path/mp-assignments' hook Claude"}]}])
        );
        let groups = settings["hooks"]["UserPromptSubmit"].as_array().unwrap();
        assert_eq!(groups.len(), 2);
        assert_eq!(groups[0], original["hooks"]["UserPromptSubmit"][0]);
        assert_eq!(
            groups[1]["hooks"][0]["command"],
            "'/some path/mp-assignments' hook Claude"
        );
    }
}
