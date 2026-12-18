mod actions;
mod assignments;
mod capture;
mod hooks;
mod metrics;
mod store;
#[cfg(test)]
mod tests;
mod tools;

use rmcp::{
    ErrorData, RoleServer, ServerHandler, ServiceExt,
    model::{
        CallToolRequestParams, CallToolResponse, CallToolResult, ContentBlock, Implementation,
        ListToolsResult, PaginatedRequestParams, ServerCapabilities, ServerConfig, Tool,
    },
    object,
    service::RequestContext,
};
use serde_json::{Value, json};
use std::path::Path;
use std::{
    env,
    path::PathBuf,
    sync::{Arc, OnceLock},
};
use store::{Scope, Store};

pub type Result<T, E = String> = std::result::Result<T, E>;

fn home() -> Result<PathBuf> {
    env::var_os("HOME")
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
        .ok_or("invalid home".into())
}

#[derive(Clone)]
enum Server {
    Assignments(bool),
    Task(PathBuf, Arc<OnceLock<Scope>>),
}

impl ServerHandler for Server {
    fn get_info(&self) -> ServerConfig {
        ServerConfig::new(ServerCapabilities::builder().enable_tools().build()).with_server_info(
            Implementation::new("mp-assignments", env!("CARGO_PKG_VERSION")),
        )
    }

    async fn list_tools(
        &self,
        _: Option<PaginatedRequestParams>,
        _: RequestContext<RoleServer>,
    ) -> Result<ListToolsResult, ErrorData> {
        if let Server::Assignments(observer) = self {
            return Ok(ListToolsResult::with_all_items(tools::list(*observer)));
        }
        let read = Tool::new(
            "mp_stream_read",
            "Replay this task stream.",
            object!({
                "type":"object", "properties":{}, "additionalProperties":false
            }),
        );
        let append = Tool::new(
            "mp_stream_append",
            "Append a batch or confirm an identical retry.",
            object!({
                "type":"object", "required":["expected","events"], "additionalProperties":false,
                "properties":{
                    "expected":{"type":"integer", "minimum":0, "maximum":i64::MAX},
                    "events":{"type":"array", "minItems":1, "maxItems":10000,
                        "items":{"type":"object", "required":["at","type","data"], "additionalProperties":false,
                            "properties":{
                                "at":{"type":"string","pattern":"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$"},
                                "type":{"type":"string","pattern":"^[A-Za-z][A-Za-z0-9_]{0,79}$"},
                                "data":{"type":"string","description":"Canonical JSON object text. Use identical bytes for retries."}
                            }
                        }
                    }
                }
            }),
        );
        Ok(ListToolsResult::with_all_items(vec![read, append]))
    }

    async fn call_tool(
        &self,
        request: CallToolRequestParams,
        _: RequestContext<RoleServer>,
    ) -> Result<CallToolResponse, ErrorData> {
        let server = self.clone();
        let result = tokio::task::spawn_blocking(move || -> Result<Value> {
            let args = request.arguments.unwrap_or_default();
            let name = request.name.as_ref();
            match server {
                Server::Assignments(observer) => {
                    tools::dispatch(observer, name, Value::Object(args))
                }
                Server::Task(path, scope) => {
                    let write = match name {
                        "mp_stream_read" if args.is_empty() => false,
                        "mp_stream_read" => return Err("invalid batch".into()),
                        "mp_stream_append" => true,
                        _ => return Err("unknown tool".into()),
                    };
                    let store = Store::open(&path, write, &scope)?;
                    if write {
                        store.append(Value::Object(args))
                    } else {
                        store.read()
                    }
                    .map_err(String::from)
                }
            }
        })
        .await
        .unwrap_or_else(|_| Err("register unavailable".into()));
        Ok(match result {
            Ok(value) => CallToolResult::success(vec![ContentBlock::text(value.to_string())]),
            Err(message) => CallToolResult::error(vec![ContentBlock::text(message)]),
        }
        .into())
    }
}

fn input() -> Result<Value> {
    serde_json::from_reader(std::io::stdin().lock()).map_err(|_| "invalid JSON input".into())
}

// CLI-only operations are never reachable through an MCP request.
fn cli(args: &[String]) -> Result<Value> {
    let op = args[0].as_str();
    match op {
        "init" if args.len() == 3 && args[1] == "--after" => assignments::initialize(&args[2]),
        "enroll" if args.len() == 5 && args[1] == "--stream" && args[3] == "--grant" => {
            store::enroll(&args[2], Path::new(&args[4]))
        }
        "history" if args.len() == 3 && args[1] == "--after" => {
            let after = args[2]
                .parse::<i64>()
                .map_err(|_| "invalid sequence number")?;
            assignments::execute(op, json!({"after":after}))
        }
        _ if args.len() != 1 => Err("unexpected argument".into()),
        "tools" => Ok(Value::Array(
            tools::list(false)
                .into_iter()
                .map(|t| Value::String(t.name.to_string()))
                .collect(),
        )),
        "install-hooks" => hooks::install().map(|_| json!({"installed":true})),
        "excerpt" => {
            let v = input()?;
            let line = v["line"].as_u64().ok_or("missing line")? as usize;
            let excerpt = capture::excerpt(
                Path::new(v["path"].as_str().ok_or("missing source")?),
                line,
                v["source_hash"].as_str().ok_or("missing digest")?,
                v["provider"] == "Codex",
            )?;
            Ok(Value::String(excerpt))
        }
        "status" | "history" | "reconcile" => assignments::execute(op, json!({})),
        "scan" | "snapshot" | "reported" | "review" => {
            let mut state = if op == "review" {
                tools::dispatch(true, "mp_review", input()?)?
            } else {
                assignments::execute(op, json!({}))?
            };
            // The local report and its evidence must come from the same transaction.
            state["summary"] = metrics::status(&state)?;
            Ok(state)
        }
        "checkpoint" | "resume" | "preflight" | "execute" | "observe" => {
            tools::dispatch(true, &format!("mp_{op}"), input()?)
        }
        _ => Err("unknown command".into()),
    }
}

async fn run() -> Result<()> {
    let args = env::args().skip(1).collect::<Vec<_>>();
    let server = match args.as_slice() {
        [] => Server::Assignments(false),
        [s] if s == "--observer" => Server::Assignments(true),
        [s, path] if s == "--task" && Path::new(path).is_absolute() => {
            Server::Task(PathBuf::from(path), Arc::default())
        }
        [s, provider] if s == "hook" && matches!(provider.as_str(), "Claude" | "Codex") => {
            hooks::observe(provider);
            return Ok(());
        }
        _ => {
            println!("{}", cli(&args)?);
            return Ok(());
        }
    };
    let service = server
        .serve(rmcp::transport::stdio())
        .await
        .map_err(|_| "MCP initialization failed")?;
    service.waiting().await.map_err(|_| "MCP server failed")?;
    Ok(())
}

#[tokio::main(flavor = "current_thread")]
async fn main() {
    rustix::process::umask(rustix::fs::Mode::from_raw_mode(0o077));
    if let Err(error) = run().await {
        eprintln!("{error}");
        std::process::exit(1);
    }
}
