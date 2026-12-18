//! Use the same input types for the advertised MCP schemas and the dispatcher.
use crate::{Result, assignments};
use rmcp::{handler::server::common::schema_for_type, model::Tool};
use schemars::JsonSchema;
use serde::{Deserialize, Serialize, de::DeserializeOwned};
use serde_json::{Map, Value};
use std::collections::BTreeMap;

#[derive(Serialize, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
struct Empty {}
#[derive(Serialize, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
struct Session {
    session: Option<String>,
}
#[derive(Serialize, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
struct History {
    #[serde(default)]
    after: i64,
}
#[derive(Serialize, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
struct Preflight {
    assignment: String,
    required: Vec<String>,
    horizon: String,
}
#[derive(Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
enum Action {
    GithubRepository,
    GithubPullRequest,
}
#[derive(Serialize, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
struct Execute {
    assignment: String,
    step: String,
    action: Action,
    repository: String,
    number: Option<i64>,
}
#[derive(Serialize, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
struct Checkpoint {
    assignment: String,
    expected: i64,
    next_step: String,
    evidence: String,
}
#[derive(Serialize, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
struct Resume {
    assignment: String,
}
#[derive(Serialize, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
struct Observe {
    provider: String,
    session: String,
    phase: String,
    key: String,
}
#[derive(Serialize, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
struct Review {
    changes: Vec<Map<String, Value>>,
    expected: BTreeMap<String, String>,
}

struct Method {
    op: &'static str,
    tool: Tool,
    validate: fn(Value) -> Result<Value>,
}

fn method<T: Serialize + DeserializeOwned + JsonSchema + 'static>(
    op: &'static str,
    desc: &'static str,
) -> Method {
    Method {
        op,
        tool: Tool::new(format!("mp_{op}"), desc, schema_for_type::<T>()),
        validate: |v| {
            serde_json::from_value::<T>(v)
                .and_then(serde_json::to_value)
                .map_err(|_| "invalid arguments".into())
        },
    }
}

fn methods(observer: bool) -> Vec<Method> {
    let mut list = vec![
        method::<Session>(
            "status",
            "Show counts and recent intake IDs. Match the original session before choosing a task.",
        ),
        method::<Session>(
            "reconcile",
            "Catch up from both local histories at intake or resume. A prompt alone is not a completion.",
        ),
        method::<History>(
            "history",
            "Read up to 100 event headers after this sequence number. No prompt bodies or credentials.",
        ),
        method::<Preflight>(
            "preflight",
            "Check required logins for a duration such as 2h. No interactive login or grant.",
        ),
        method::<Execute>(
            "execute",
            "Perform a scoped GitHub read. Reuse the step ID on retry. Use a new ID for fresh evidence.",
        ),
        method::<Checkpoint>(
            "checkpoint",
            "Save the next step and evidence reference. Use the current revision or zero for the first.",
        ),
        method::<Resume>(
            "resume",
            "Read saved work and action receipts. Recheck current access before repeating interrupted work.",
        ),
    ];
    if observer {
        list.extend([
            method::<Observe>(
                "observe",
                "Capture one host turn signal and reconcile local histories.",
            ),
            method::<Empty>("scan", "Reconcile both clients for the private reviewer."),
            method::<Empty>(
                "snapshot",
                "Rebuild private report inputs from committed events.",
            ),
            method::<Review>(
                "review",
                "Validate and record a batch of reviews against the scanned evidence.",
            ),
            method::<Empty>(
                "reported",
                "Rescan and freeze the first twenty reviewed technical starts once.",
            ),
        ]);
    }
    list
}

pub fn list(observer: bool) -> Vec<Tool> {
    methods(observer).into_iter().map(|m| m.tool).collect()
}

pub fn dispatch(observer: bool, name: &str, data: Value) -> Result<Value> {
    let m = methods(observer)
        .into_iter()
        .find(|m| m.tool.name == name)
        .ok_or("unknown tool")?;
    assignments::execute(m.op, (m.validate)(data)?)
}
