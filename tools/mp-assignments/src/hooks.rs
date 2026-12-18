use crate::{Result, assignments};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    fmt::Write as _,
    fs::File,
    io::{self, Read},
    sync::mpsc,
    time::Duration,
};
const EVENTS: [&str; 2] = ["UserPromptSubmit", "Stop"];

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
}
