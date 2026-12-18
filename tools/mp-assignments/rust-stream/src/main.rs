mod store;
#[cfg(test)]
mod tests;

use rmcp::{
    ErrorData, RoleServer, ServerHandler, ServiceExt,
    model::{
        CallToolRequestParams, CallToolResponse, CallToolResult, ContentBlock, Implementation,
        ListToolsResult, PaginatedRequestParams, ServerCapabilities, ServerConfig, Tool,
    },
    object,
    service::RequestContext,
};
use serde_json::Value;
use std::{
    env,
    path::PathBuf,
    sync::{Arc, OnceLock},
};
use store::{Scope, Store};

struct Server {
    task: PathBuf,
    scope: Arc<OnceLock<Scope>>,
}

impl ServerHandler for Server {
    fn get_info(&self) -> ServerConfig {
        ServerConfig::new(ServerCapabilities::builder().enable_tools().build())
            .with_server_info(Implementation::new("mp-stream", env!("CARGO_PKG_VERSION")))
    }

    async fn list_tools(
        &self,
        _: Option<PaginatedRequestParams>,
        _: RequestContext<RoleServer>,
    ) -> Result<ListToolsResult, ErrorData> {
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
        let path = self.task.clone();
        let scope = self.scope.clone();
        let result = tokio::task::spawn_blocking(move || {
            let args = request.arguments.unwrap_or_default();
            let write = match request.name.as_ref() {
                "mp_stream_read" if args.is_empty() => false,
                "mp_stream_append" => true,
                _ => return Err("invalid batch"),
            };
            let store = Store::open(&path, write, &scope)?;
            if write {
                store.append(Value::Object(args))
            } else {
                store.read()
            }
        })
        .await
        .unwrap_or(Err("register unavailable"));

        Ok(match result {
            Ok(value) => CallToolResult::success(vec![ContentBlock::text(value.to_string())]),
            Err(message) => CallToolResult::error(vec![ContentBlock::text(message)]),
        }
        .into())
    }
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<(), &'static str> {
    let args: Vec<_> = env::args_os().skip(1).collect();
    if args.len() != 2 || args[0] != "--task" {
        return Err("usage: mp-stream --task /absolute/config.json");
    }
    let server = Server {
        task: PathBuf::from(&args[1]),
        scope: Arc::default(),
    };
    let service = server
        .serve(rmcp::transport::stdio())
        .await
        .map_err(|_| "MCP initialization failed")?;
    service.waiting().await.map_err(|_| "MCP server failed")?;
    Ok(())
}
