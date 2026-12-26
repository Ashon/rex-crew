//! `rex-crew mcp`: an MCP server over stdio, so an agent can call rex-crew
//! as tools (mcp__rex-crew__status, ...) and not only through its shell.
//!
//! The transport is MCP's stdio one: JSON-RPC 2.0, one message per line on
//! stdin and stdout; stdout carries nothing else. Each tool runs this same
//! binary as a child with the matching command line (its --json form where
//! there is one), in the server's own environment, which is the agent's:
//! so the project and the caller are found exactly as in the agent's shell,
//! and behaviour, errors and locks are the CLI's. A command that fails
//! comes back as a tool result with isError and its message; a bad request
//! is a JSON-RPC error.

use std::io::{BufRead, Write};
use std::process::Command;
use std::time::Duration;

use serde_json::{json, Map, Value};

use crate::args::{self, Spec};
use crate::cli::Invocation;
use crate::error::Result;
use crate::identity::{env_identity, identify_block};
use crate::jsonfmt::{self, dumps, Shape};
use crate::proc::{self, RunError};

const USAGE: &str = "usage: rex-crew mcp [-h]";
const HELP: &str = "serve rex-crew's commands as MCP tools over stdin and stdout (an agent starts
it; see the README)

options:
  -h, --help  show this help message and exit
";

/// The protocol versions it speaks, newest first: a client's own is
/// answered with itself, any other with the newest.
const VERSIONS: [&str; 4] = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"];

/// From this version on, a tool result may carry structuredContent.
const STRUCTURED_FROM: &str = "2025-06-18";

const INSTRUCTIONS: &str = "rex-crew runs agent crews in Rex. These tools do what the \
    `rex-crew` shell commands do, for the crew this agent belongs to (or the project given): \
    `status` for each member's state, `brief` for a member's role and protocol, the `mail_*` \
    tools for the leader's mailbox, `overview` and `projects` for every crew.";

/// The longest a tool's command may run: the commands time out on their
/// own well before, so this only makes certain a call ends.
const TIMEOUT: Duration = Duration::from_secs(120);

/// JSON-RPC's error codes.
const PARSE_ERROR: i64 = -32700;
const INVALID_REQUEST: i64 = -32600;
const METHOD_NOT_FOUND: i64 = -32601;
const INVALID_PARAMS: i64 = -32602;

/// One tool: its name, what it says, its arguments' schema, whether it
/// only reads, and who may call it.
struct Tool {
    name: &'static str,
    title: &'static str,
    description: &'static str,
    /// (name, JSON type, description, required)
    params: &'static [(&'static str, &'static str, &'static str, bool)],
    read_only: bool,
    leader_only: bool,
    /// The key structuredContent holds the command's JSON under, when it
    /// prints a list (structuredContent is always an object).
    list_key: Option<&'static str>,
}

const PROJECT: (&str, &str, &str, bool) = (
    "project",
    "string",
    "a project's name or folder (default: this agent's crew)",
    false,
);

const TOOLS: &[Tool] = &[
    Tool {
        name: "status",
        title: "Crew status",
        description: "Each member's pane, what its agent is doing (idle, working, blocked...), \
                      its effort and model, the model a Claude Code pane actually runs, and \
                      messages waiting; as `rex-crew status --json`.",
        params: &[PROJECT],
        read_only: true,
        leader_only: false,
        list_key: None,
    },
    Tool {
        name: "brief",
        title: "Brief",
        description: "A member's role and the crew's protocol, as `rex-crew brief` prints it \
                      (text): this agent's own by default.",
        params: &[
            PROJECT,
            (
                "name",
                "string",
                "a crew member, or \"leader\" (default: this agent)",
                false,
            ),
        ],
        read_only: true,
        leader_only: false,
        list_key: None,
    },
    Tool {
        name: "mail_list",
        title: "Unread mail",
        description: "The leader's unread mail: the crew's reports waiting, oldest first, as \
                      `rex-crew mail list --json`. For the leader.",
        params: &[PROJECT],
        read_only: true,
        leader_only: true,
        list_key: None,
    },
    Tool {
        name: "mail_next",
        title: "Read the next report",
        description: "The oldest unread report in the leader's mailbox, marked read, as \
                      `rex-crew mail next --json`. For the leader.",
        params: &[PROJECT],
        read_only: false,
        leader_only: true,
        list_key: None,
    },
    Tool {
        name: "mail_read",
        title: "Read a report",
        description: "One report of the leader's mailbox by its number, as `rex-crew mail read \
                      ID --json`; it is marked read. For the leader.",
        params: &[PROJECT, ("id", "integer", "the report's number", true)],
        read_only: false,
        leader_only: true,
        list_key: None,
    },
    Tool {
        name: "mail_all",
        title: "Mail history",
        description: "The leader's mailbox history, newest last, as `rex-crew mail all \
                      --json`. For the leader.",
        params: &[
            PROJECT,
            (
                "lines",
                "integer",
                "how many of the last reports (0: all; default: the CLI's)",
                false,
            ),
        ],
        read_only: true,
        leader_only: true,
        list_key: Some("messages"),
    },
    Tool {
        name: "overview",
        title: "Every crew",
        description: "Every crew project on this machine and its state: tab, members working, \
                      blocked or done, unread mail (attention first); as `rex-crew overview \
                      --json`.",
        params: &[(
            "all_hosts",
            "boolean",
            "also every host in `rex hosts`",
            false,
        )],
        read_only: true,
        leader_only: false,
        list_key: Some("projects"),
    },
    Tool {
        name: "projects",
        title: "Known projects",
        description: "The projects rex-crew knows, as `rex-crew projects --json`.",
        params: &[
            (
                "all_hosts",
                "boolean",
                "also every host in `rex hosts`",
                false,
            ),
            ("tabs", "boolean", "only projects with an open tab", false),
        ],
        read_only: true,
        leader_only: false,
        list_key: Some("projects"),
    },
];

fn tool(name: &str) -> Option<&'static Tool> {
    TOOLS.iter().find(|t| t.name == name)
}

/// The tools/list entry of a tool.
fn tool_json(t: &Tool) -> Value {
    let mut props = Map::new();
    let mut required = Vec::new();
    for (name, kind, description, needed) in t.params {
        props.insert(
            name.to_string(),
            json!({"type": kind, "description": description}),
        );
        if *needed {
            required.push(json!(name));
        }
    }
    let mut schema = json!({"type": "object", "properties": props, "additionalProperties": false});
    if !required.is_empty() {
        schema["required"] = Value::Array(required);
    }
    json!({
        "name": t.name,
        "title": t.title,
        "description": t.description,
        "inputSchema": schema,
        "annotations": {
            "title": t.title,
            "readOnlyHint": t.read_only,
            "destructiveHint": false,
            "idempotentHint": t.read_only,
            // with all_hosts it talks to other machines
            "openWorldHint": t.params.iter().any(|(name, ..)| *name == "all_hosts"),
        },
    })
}

/// Why a call's arguments don't fit the tool's schema, or None.
fn bad_arguments(t: &Tool, args: &Map<String, Value>) -> Option<String> {
    for key in args.keys() {
        if !t.params.iter().any(|(name, ..)| name == key) {
            return Some(format!("{} takes no argument {:?}", t.name, key));
        }
    }
    for (name, kind, _, needed) in t.params {
        match args.get(*name) {
            None | Some(Value::Null) if *needed => {
                return Some(format!("{} needs {:?}", t.name, name));
            }
            None | Some(Value::Null) => {}
            Some(v) => {
                let fits = match *kind {
                    "string" => v.is_string(),
                    "boolean" => v.is_boolean(),
                    "integer" => v.as_i64().is_some_and(|n| n >= 0),
                    _ => false,
                };
                if !fits {
                    let what = if *kind == "integer" {
                        "a whole number, 0 or more"
                    } else {
                        kind
                    };
                    return Some(format!("{}: {:?} is {}", t.name, name, what));
                }
            }
        }
    }
    None
}

/// The caller: (project, name) as `whoami` finds it (the pane, else the
/// environment); None outside a crew.
fn caller() -> Option<(String, Option<String>)> {
    let block = std::env::var("REX_BLOCK").ok();
    if let Ok(Some((project, name))) = identify_block(block.as_deref()) {
        return Some((project, Some(name)));
    }
    env_identity().ok().flatten()
}

/// The command line a tool call runs (after the program). A value from the
/// arguments is never a word of its own that could read as an option: the
/// project goes as --project=VALUE, and positionals after "--".
fn command_line(t: &Tool, args: &Map<String, Value>) -> Vec<String> {
    let text = |key: &str| args.get(key).and_then(Value::as_str).map(str::to_string);
    let flag = |key: &str| args.get(key).and_then(Value::as_bool).unwrap_or(false);
    let number = |key: &str| args.get(key).and_then(Value::as_i64);
    let mut argv = Vec::new();
    if let Some(project) = text("project") {
        argv.push(format!("--project={}", project));
    }
    let words: &[&str] = match t.name {
        "status" => &["status", "--json"],
        "brief" => &["brief"],
        "mail_list" => &["mail", "list", "--json"],
        "mail_next" => &["mail", "next", "--json"],
        "mail_read" => &["mail", "--json", "--", "read"],
        "mail_all" => &["mail", "all", "--json"],
        "overview" => &["overview", "--json"],
        "projects" => &["projects", "--json"],
        _ => &[],
    };
    argv.extend(words.iter().map(|w| w.to_string()));
    match t.name {
        "brief" => {
            if let Some(name) = text("name") {
                argv.extend(["--".to_string(), name]);
            }
        }
        "mail_read" => argv.extend(number("id").map(|n| n.to_string())),
        "mail_all" => {
            if let Some(n) = number("lines") {
                argv.extend(["-n".to_string(), n.to_string()]);
            }
        }
        "overview" | "projects" if flag("all_hosts") => argv.push("--all-hosts".into()),
        _ => {}
    }
    if t.name == "projects" && flag("tabs") {
        argv.push("--tabs".into());
    }
    argv
}

/// A tool result: text, as the command printed it, then what it said on
/// stderr (warnings), if anything; and, when the client takes it, the same
/// JSON as structuredContent: an object as it is, a list under the tool's
/// list_key.
fn result(text: &str, error: bool, structured: Option<&Tool>) -> Value {
    result_with(text, "", error, structured)
}

fn result_with(text: &str, notes: &str, error: bool, structured: Option<&Tool>) -> Value {
    let mut content = vec![json!({"type": "text", "text": text})];
    if !notes.trim().is_empty() {
        content.push(json!({"type": "text", "text": notes}));
    }
    let mut out = json!({"content": content, "isError": error});
    let Some(t) = structured.filter(|_| !error) else {
        return out;
    };
    match (jsonfmt::loads(text.trim()), t.list_key) {
        (Ok(Value::Object(obj)), _) => out["structuredContent"] = Value::Object(obj),
        (Ok(list @ Value::Array(_)), Some(key)) => out["structuredContent"] = json!({key: list}),
        _ => {}
    }
    out
}

/// tools/call: run the tool's command, or refuse it.
fn call(
    params: &Map<String, Value>,
    structured: bool,
) -> std::result::Result<Value, (i64, String)> {
    let name = params.get("name").and_then(Value::as_str).unwrap_or("");
    let Some(t) = tool(name) else {
        return Err((INVALID_PARAMS, format!("no tool named {:?}", name)));
    };
    let args = match params.get("arguments") {
        None | Some(Value::Null) => Map::new(),
        Some(Value::Object(a)) => a.clone(),
        Some(_) => return Err((INVALID_PARAMS, "arguments isn't an object".into())),
    };
    if let Some(why) = bad_arguments(t, &args) {
        return Err((INVALID_PARAMS, why));
    }
    // A crew member is refused the leader's tools, for its own project or
    // another; outside any crew (the user's own shell) they run as the CLI.
    if t.leader_only {
        let who = caller();
        let name = who.as_ref().and_then(|(_, n)| n.as_deref());
        if who.is_some() && name != Some("leader") {
            return Ok(result(
                &format!(
                    "{} is the leader's: {} is a crew member",
                    t.name,
                    name.unwrap_or("this agent")
                ),
                true,
                None,
            ));
        }
    }
    let exe = match std::env::current_exe() {
        Ok(exe) => exe,
        Err(e) => {
            return Ok(result(
                &format!("can't find rex-crew itself: {}", e),
                true,
                None,
            ))
        }
    };
    let mut cmd = Command::new(exe);
    cmd.args(command_line(t, &args));
    // Empty input, never the server's own stdin (the client's messages).
    let ran = match proc::run(cmd, Some(b""), TIMEOUT) {
        Ok(ran) => ran,
        Err(RunError::Timeout) => {
            let why = format!(
                "rex-crew didn't answer {} in {} s",
                t.name,
                TIMEOUT.as_secs()
            );
            return Ok(result(&why, true, None));
        }
        Err(RunError::Os(e)) => {
            return Ok(result(&format!("can't run rex-crew: {}", e), true, None))
        }
    };
    let out = String::from_utf8_lossy(&ran.stdout);
    if ran.code == Some(0) {
        let notes = String::from_utf8_lossy(&ran.stderr);
        return Ok(result_with(&out, &notes, false, structured.then_some(t)));
    }
    let err = String::from_utf8_lossy(&ran.stderr);
    let why = match err.trim() {
        "" => out.trim().to_string(),
        text => text.to_string(),
    };
    Ok(result(&why, true, None))
}

/// The server's state across messages.
struct Server {
    version: String,
}

impl Server {
    /// The answer to one message (a JSON-RPC request), None for a
    /// notification or a response.
    fn handle(&mut self, msg: &Value) -> Option<Value> {
        let Value::Object(msg) = msg else {
            return Some(error(
                Value::Null,
                INVALID_REQUEST,
                "not a JSON-RPC message",
            ));
        };
        let id = msg.get("id").cloned();
        let method = msg.get("method").and_then(Value::as_str);
        let Some(method) = method else {
            if id.is_some() && (msg.contains_key("result") || msg.contains_key("error")) {
                return None; // a response to a request of ours: there are none
            }
            return Some(error(
                id.unwrap_or(Value::Null),
                INVALID_REQUEST,
                "no method",
            ));
        };
        if msg.get("jsonrpc").and_then(Value::as_str) != Some("2.0") {
            return id.map(|id| error(id, INVALID_REQUEST, "jsonrpc isn't \"2.0\""));
        }
        let id = id?; // a notification: nothing to answer
        let params = match msg.get("params") {
            None | Some(Value::Null) => Map::new(),
            Some(Value::Object(p)) => p.clone(),
            Some(_) => return Some(error(id, INVALID_PARAMS, "params isn't an object")),
        };
        let answer = match method {
            "initialize" => Ok(self.initialize(&params)),
            "ping" => Ok(json!({})),
            "tools/list" => Ok(json!({"tools": TOOLS.iter().map(tool_json).collect::<Vec<_>>()})),
            "tools/call" => call(&params, self.version.as_str() >= STRUCTURED_FROM),
            _ => Err((METHOD_NOT_FOUND, format!("no method {:?}", method))),
        };
        Some(match answer {
            Ok(result) => json!({"jsonrpc": "2.0", "id": id, "result": result}),
            Err((code, message)) => error(id, code, &message),
        })
    }

    fn initialize(&mut self, params: &Map<String, Value>) -> Value {
        let asked = params.get("protocolVersion").and_then(Value::as_str);
        self.version = match asked.filter(|v| VERSIONS.contains(v)) {
            Some(v) => v.to_string(),
            None => VERSIONS[0].to_string(),
        };
        json!({
            "protocolVersion": self.version,
            "capabilities": {"tools": {"listChanged": false}},
            "serverInfo": {"name": "rex-crew", "title": "rex-crew",
                           "version": crate::VERSION},
            "instructions": INSTRUCTIONS,
        })
    }
}

fn error(id: Value, code: i64, message: &str) -> Value {
    json!({"jsonrpc": "2.0", "id": id, "error": {"code": code, "message": message}})
}

/// The server: one message per line until stdin ends.
fn serve() -> Result<()> {
    let mut server = Server {
        version: VERSIONS[0].to_string(),
    };
    let stdin = std::io::stdin();
    let mut stdout = std::io::stdout();
    for line in stdin.lock().split(b'\n') {
        let Ok(line) = line else {
            break;
        };
        let text = String::from_utf8_lossy(&line);
        if text.trim().is_empty() {
            continue;
        }
        let answer = match jsonfmt::loads(text.trim()) {
            Ok(Value::Array(_)) => Some(error(
                Value::Null,
                INVALID_REQUEST,
                "batches aren't supported",
            )),
            Ok(msg) => server.handle(&msg),
            Err(_) => Some(error(Value::Null, PARSE_ERROR, "not JSON")),
        };
        if let Some(answer) = answer {
            let line = format!("{}\n", dumps(&answer, Shape::Compact, false));
            if stdout
                .write_all(line.as_bytes())
                .and_then(|_| stdout.flush())
                .is_err()
            {
                break; // the client went away
            }
        }
    }
    Ok(())
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP)
}

pub fn run(inv: &Invocation) {
    args::parse_or_exit(&spec(), &inv.rest);
    super::ended(serve());
}

#[cfg(test)]
mod tests {
    use super::*;

    fn server() -> Server {
        Server {
            version: VERSIONS[0].to_string(),
        }
    }

    #[test]
    fn versions_and_errors() {
        let mut s = server();
        let init = |v: &str| {
            json!({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                    "params": {"protocolVersion": v, "capabilities": {},
                                               "clientInfo": {"name": "t", "version": "1"}}})
        };
        let r = s.handle(&init("2025-03-26")).unwrap();
        assert_eq!(r["result"]["protocolVersion"], "2025-03-26");
        assert_eq!(
            r["result"]["capabilities"],
            json!({"tools": {"listChanged": false}})
        );
        let r = s.handle(&init("1999-01-01")).unwrap();
        assert_eq!(r["result"]["protocolVersion"], VERSIONS[0]);
        // A notification, known or not, gets no answer.
        let note = json!({"jsonrpc": "2.0", "method": "notifications/initialized"});
        assert_eq!(s.handle(&note), None);
        assert_eq!(s.handle(&json!({"jsonrpc": "2.0", "method": "nope"})), None);
        let r = s
            .handle(&json!({"jsonrpc": "2.0", "id": "a", "method": "nope"}))
            .unwrap();
        assert_eq!(r["error"]["code"], METHOD_NOT_FOUND);
        assert_eq!(r["id"], "a");
        let r = s
            .handle(&json!({"jsonrpc": "1.0", "id": 2, "method": "ping"}))
            .unwrap();
        assert_eq!(r["error"]["code"], INVALID_REQUEST);
        let r = s
            .handle(&json!({"jsonrpc": "2.0", "id": 3, "method": "ping"}))
            .unwrap();
        assert_eq!(r["result"], json!({}));
        let call =
            |p: Value| json!({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": p});
        for p in [
            json!({"name": "nope"}),
            json!({"name": "status", "arguments": {"x": 1}}),
            json!({"name": "status", "arguments": {"project": 3}}),
            json!({"name": "mail_read", "arguments": {}}),
            json!({"name": "mail_read", "arguments": {"id": -1}}),
            json!({"name": "status", "arguments": []}),
        ] {
            let r = s.handle(&call(p.clone())).unwrap();
            assert_eq!(r["error"]["code"], INVALID_PARAMS, "{}", p);
        }
    }

    #[test]
    fn every_tool_has_a_schema_and_a_command() {
        for t in TOOLS {
            let j = tool_json(t);
            assert_eq!(j["inputSchema"]["type"], "object", "{}", t.name);
            let mut args = Map::new();
            for (name, kind, ..) in t.params {
                args.insert(
                    name.to_string(),
                    match *kind {
                        "string" => json!("x"),
                        "boolean" => json!(true),
                        _ => json!(2),
                    },
                );
            }
            assert_eq!(bad_arguments(t, &args), None, "{}", t.name);
            let argv = command_line(t, &args);
            let takes_project = t.params.iter().any(|(name, ..)| *name == "project");
            assert_eq!(argv[0] == "--project=x", takes_project, "{}", t.name);
            assert!(
                argv.iter().any(|a| a == "--json") || t.name == "brief",
                "{}",
                t.name
            );
        }
        let t = tool("mail_read").unwrap();
        let args = json!({"project": "demo", "id": 7});
        assert_eq!(
            command_line(t, args.as_object().unwrap()),
            ["--project=demo", "mail", "--json", "--", "read", "7"]
        );
        let t = tool("brief").unwrap();
        let args = json!({"project": "-h", "name": "--help"});
        assert_eq!(
            command_line(t, args.as_object().unwrap()),
            ["--project=-h", "brief", "--", "--help"]
        );
    }
}
