//! The login helper can check credentials. Only two fixed GitHub reads can use them.
use crate::{Result, home};
use regex::Regex;
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    env,
    fs::OpenOptions,
    io::Read,
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::PathBuf,
    process::{Command, Stdio},
    thread,
    time::Duration,
};
use wait_timeout::ChildExt;

#[derive(Default, Deserialize)]
struct Settings {
    database: Option<PathBuf>,
    #[serde(default)]
    repositories: Vec<String>,
}

fn settings() -> Result<Settings> {
    let path = home()?.join(".config/mp/assignments.json");
    let file = match OpenOptions::new()
        .read(true)
        .custom_flags((rustix::fs::OFlags::NOFOLLOW | rustix::fs::OFlags::NONBLOCK).bits() as i32)
        .open(path)
    {
        Ok(f) => f,
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => return Ok(Settings::default()),
        Err(_) => return Err("private configuration required".into()),
    };
    let meta = file
        .metadata()
        .map_err(|_| "private configuration required")?;
    if !meta.is_file()
        || meta.mode() & 0o077 != 0
        || meta.uid() != rustix::process::geteuid().as_raw()
    {
        return Err("private configuration required".into());
    }
    let mut bytes = Vec::new();
    file.take(1024 * 1024 + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| "invalid local settings")?;
    if bytes.len() > 1024 * 1024 || !bytes.trim_ascii_start().starts_with(b"{") {
        return Err("invalid local settings".into());
    }
    serde_json::from_slice(&bytes).map_err(|_| "invalid local settings".into())
}

pub fn database() -> Result<PathBuf> {
    let path = settings()?
        .database
        .unwrap_or(home()?.join(".local/state/mp-assignments/events.sqlite3"));
    if !path.is_absolute() || path.is_symlink() {
        return Err("invalid database path".into());
    }
    Ok(path)
}

struct Reply {
    code: i32,
    body: Vec<u8>,
    error: String,
}

fn drain(mut pipe: impl Read) -> std::io::Result<Vec<u8>> {
    let mut buf = Vec::new();
    pipe.read_to_end(&mut buf)?;
    Ok(buf)
}

fn run(mut command: Command) -> Result<Reply> {
    const BAD: &str = "provider unavailable";
    let mut p = command
        .current_dir(home()?)
        .env("GH_PROMPT_DISABLED", "1")
        .env("CLOUDSDK_CORE_DISABLE_PROMPTS", "1")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|_| BAD)?;
    let stdout = p.stdout.take().ok_or(BAD)?;
    let stderr = p.stderr.take().ok_or(BAD)?;
    let out = thread::spawn(move || drain(stdout));
    let err = thread::spawn(move || drain(stderr));
    let Ok(Some(status)) = p.wait_timeout(Duration::from_secs(60)) else {
        let _ = p.kill();
        let _ = p.wait();
        return Err(BAD.into());
    };
    let body = out.join().map_err(|_| BAD)?.map_err(|_| BAD)?;
    let error = err.join().map_err(|_| BAD)?.map_err(|_| BAD)?;
    Ok(Reply {
        code: status.code().ok_or(BAD)?,
        body,
        error: String::from_utf8_lossy(&error).into_owned(),
    })
}

// Resolve only the sibling tool in the installation. A caller cannot supply a helper path.
fn check(names: &BTreeSet<&str>, horizon: &str) -> Option<Value> {
    let executable = env::current_exe().ok()?;
    let helper = executable
        .parent()?
        .parent()?
        .join("auth-helper/bin/auth-helper");
    let mut cmd = Command::new(helper);
    let required = names.iter().copied().collect::<Vec<_>>().join(",");
    cmd.args([
        "check",
        "--only-required",
        "--require",
        &required,
        "--horizon",
        horizon,
        "--json",
    ]);
    let reply = run(cmd).ok()?;
    if !matches!(reply.code, 0 | 1) {
        return None;
    }
    let report: Value = serde_json::from_slice(&reply.body).ok()?;
    let mut statuses = BTreeMap::new();
    let mut uncertain = BTreeSet::new();
    for row in report["providers"].as_array()? {
        let name = row["name"].as_str()?;
        let status = row["status"].as_str()?;
        if !names.contains(name)
            || !matches!(
                status,
                "ok" | "expiring" | "expired" | "missing" | "manual" | "error"
            )
            || statuses.insert(name, status).is_some()
        {
            return None;
        }
        if row["warning"].as_str().is_some_and(|s| !s.is_empty())
            || row["warning"] == true
            || row["expires_source"].as_str().unwrap_or("unknown") == "unknown"
        {
            uncertain.insert(name);
        }
    }
    if statuses.len() != names.len() {
        return None;
    }
    let ok = reply.code == 0 && report["ok"] == true && statuses.values().all(|s| *s == "ok");
    Some(json!({"ok":ok,"providers":statuses,"uncertain":uncertain}))
}

pub fn credentials(required: &Value, horizon: &str) -> Result<Value> {
    let mut names = BTreeSet::new();
    for value in required.as_array().ok_or("unknown login")? {
        let name = value.as_str().ok_or("unknown login")?;
        if !matches!(
            name,
            "gh" | "gcloud" | "gcloud-adc" | "spacelift" | "signadot" | "okta"
        ) {
            return Err("unknown login".into());
        }
        names.insert(name);
    }
    if names.is_empty() {
        return Err("unknown login".into());
    }
    if !Regex::new(r"^([0-9]{1,4}[dhms]){1,4}$")
        .unwrap()
        .is_match(horizon)
    {
        return Err("invalid horizon".into());
    }
    Ok(check(&names,horizon).unwrap_or_else(||json!({"ok":false,"providers":names.into_iter().map(|n|(n,"error")).collect::<BTreeMap<_,_>>()})))
}

pub fn permitted(req: &Value) -> Result<bool> {
    let Some(repo) = req["repository"].as_str() else {
        return Ok(false);
    };
    if !Regex::new(r"^[a-zA-Z0-9][a-zA-Z0-9_-]*/[a-zA-Z0-9_][a-zA-Z0-9_.-]*$")
        .unwrap()
        .is_match(repo)
        || !settings()?.repositories.iter().any(|r| r == repo)
    {
        return Ok(false);
    }
    Ok(match req["action"].as_str() {
        Some("github_repository") => req["number"].is_null(),
        Some("github_pull_request") => req["number"].as_i64().is_some_and(|i| i > 0),
        _ => false,
    })
}

pub fn read(req: &Value) -> Result<Value> {
    let repo = req["repository"].as_str().ok_or("wrong repository")?;
    let number = req["number"].as_i64();
    let mut path = format!("repos/{repo}");
    if let Some(n) = number {
        path.push_str(&format!("/pulls/{n}"));
    }
    let mut cmd = Command::new("gh");
    cmd.args(["api", "--hostname", "github.com", "--method", "GET", &path]);
    let result = run(cmd)?;
    if result.code != 0 {
        let e = result.error;
        let reason = if e.contains("HTTP 401") {
            "authentication"
        } else if e.to_lowercase().contains("rate limit") || e.contains("HTTP 429") {
            "quota"
        } else if e.contains("HTTP 403") {
            "authorization"
        } else {
            "unavailable"
        };
        return Ok(json!({"state":"blocked","reason":reason}));
    }
    let v: Value = serde_json::from_slice(&result.body).map_err(|_| "unverified")?;
    if let Some(n) = number {
        if v["number"] != n || v["base"]["repo"]["full_name"] != repo {
            return Err("wrong pull request".into());
        }
        let sha = v["head"]["sha"].as_str().ok_or("missing evidence")?;
        if !Regex::new("^[0-9a-f]{40}$").unwrap().is_match(sha)
            || !matches!(v["state"].as_str(), Some("open" | "closed"))
            || !v["merged"].is_boolean()
        {
            return Err("incomplete pull request evidence".into());
        }
        return Ok(
            json!({"state":"verified","sha":sha,"merged":v["merged"],"pr_state":v["state"]}),
        );
    }
    if v["full_name"] != repo
        || v["permissions"]["pull"] != true
        || v["id"].as_i64().is_none_or(|i| i <= 0)
    {
        return Err("wrong repository".into());
    }
    Ok(json!({"state":"verified","repository_id":v["id"]}))
}
