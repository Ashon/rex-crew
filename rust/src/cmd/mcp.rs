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
use crate::identity::{env_identity, identify_block, resolve_project};
use crate::jsonfmt::{self, dumps, Shape};
use crate::proc::{self, RunError};
use crate::selfstart::shlex_quote;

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
    `rex-crew` shell commands do, for the crew this agent belongs to (or the project given), \
    as this agent: `status` for each member's state, `brief` for a member's role and \
    protocol, `send` to message members, `report` to report to the leader. The leader also \
    has the `mail_*` tools for its mailbox, and `set`, `recrew` and `restart`, which change \
    nothing without \"confirm\": true. `overview` and `projects` list every crew.";

/// The longest a tool's command may run: the commands time out on their
/// own well before, so this only makes certain a call ends.
const TIMEOUT: Duration = Duration::from_secs(120);

/// JSON-RPC's error codes.
const PARSE_ERROR: i64 = -32700;
const INVALID_REQUEST: i64 = -32600;
const METHOD_NOT_FOUND: i64 = -32601;
const INVALID_PARAMS: i64 = -32602;

/// One tool: its name, what it says, its arguments' schema, what it does
/// to the crew, and who may call it.
struct Tool {
    name: &'static str,
    title: &'static str,
    description: &'static str,
    /// (name, JSON type, description, required)
    params: &'static [(&'static str, &'static str, &'static str, bool)],
    read_only: bool,
    /// It may stop or remove something running (an agent, a pane).
    destructive: bool,
    /// For the leader of the project it acts on (or the user's own shell,
    /// outside any crew); a crew member, or another crew's leader, is
    /// refused. A guard that keeps an agent off the wrong tool, not a
    /// boundary: the CLI itself takes -p.
    leader_only: bool,
    /// It changes the crew only with "confirm": true; without it, it gives
    /// the dry run, or what it would do.
    confirm: bool,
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

const CONFIRM: (&str, &str, &str, bool) = (
    "confirm",
    "boolean",
    "true to make the change; without it nothing changes and the answer says what would",
    false,
);

const TOOLS: &[Tool] = &[
    Tool {
        name: "status",
        title: "Crew status",
        description: "Each member's pane, what its agent is doing (idle, working, blocked...), \
                      its effort and model, the model a Claude Code pane actually runs, the \
                      background shells and subagents it runs (tasks), and messages waiting; as `rex-crew status --json`.",
        params: &[PROJECT],
        read_only: true,
        leader_only: false,
        destructive: false,
        confirm: false,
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
        destructive: false,
        confirm: false,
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
        destructive: false,
        confirm: false,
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
        destructive: false,
        confirm: false,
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
        destructive: false,
        confirm: false,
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
        destructive: false,
        confirm: false,
        list_key: Some("messages"),
    },
    Tool {
        name: "overview",
        title: "Every crew",
        description: "Every crew project on this machine and its state: tab, members working, \
                      blocked or done, unread mail (attention first), and what each member runs on \
                      the side (members, tasks); as `rex-crew overview --json`.",
        params: &[(
            "all_hosts",
            "boolean",
            "also every host in `rex hosts`",
            false,
        )],
        read_only: true,
        leader_only: false,
        destructive: false,
        confirm: false,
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
        destructive: false,
        confirm: false,
        list_key: Some("projects"),
    },
    Tool {
        name: "send",
        title: "Send a message",
        description: "Type a message into crew members' prompts, as this agent (they see \
                      `[from NAME] ...` and how to answer); to `leader` it goes to the \
                      leader's mailbox. As `rex-crew send TO MESSAGE`. A message to an agent \
                      that waits for the user is held and delivered when it is free.",
        params: &[
            PROJECT,
            (
                "to",
                "string",
                "a crew member, a comma list, `leader`, or `all`",
                true,
            ),
            ("message", "string", "the message", true),
        ],
        read_only: false,
        leader_only: false,
        destructive: false,
        confirm: false,
        list_key: None,
    },
    Tool {
        name: "report",
        title: "Report to the leader",
        description: "A crew member's report to the leader, into its mailbox, as `rex-crew \
                      report MESSAGE`. Report once: the report is only in this message.",
        params: &[PROJECT, ("message", "string", "the report", true)],
        read_only: false,
        leader_only: false,
        destructive: false,
        confirm: false,
        list_key: None,
    },
    Tool {
        name: "set",
        title: "Set effort or model",
        description: "Set the crew's default effort or model, one member's or the leader's \
                      (`for`), or this machine's for every crew (`machine`), as `rex-crew set \
                      KEY VALUE`; it takes effect when the agent restarts. Needs confirm: \
                      true. For the leader.",
        params: &[
            PROJECT,
            ("key", "string", "`effort` or `model`", true),
            (
                "value",
                "string",
                "the level or model; \"default\" clears it",
                true,
            ),
            (
                "for",
                "string",
                "a crew member, or `leader` (default: the crew's default)",
                false,
            ),
            (
                "agent",
                "string",
                "for a default model: the agent it is for (default: the leader's)",
                false,
            ),
            (
                "machine",
                "boolean",
                "this machine's default, for every crew",
                false,
            ),
            (
                "force",
                "boolean",
                "take a model Claude Code or Codex doesn't seem to know",
                false,
            ),
            CONFIRM,
        ],
        read_only: false,
        leader_only: true,
        destructive: false,
        confirm: true,
        list_key: None,
    },
    Tool {
        name: "recrew",
        title: "Re-crew",
        description: "Re-plan the whole crew from a plan (the crew as it should be: members \
                      left out are removed), as `rex-crew recrew --plan`. Without confirm it \
                      is the dry run; with confirm: true it applies it, restarting changed \
                      members once idle. Get the user's approval of the plan first. For the \
                      leader.",
        params: &[
            PROJECT,
            (
                "plan",
                "object",
                "{\"crew\": [{\"name\": ..., \"agent\", \"role\", \"effort\", \"model\", \
                 \"cwd\", \"args\"}, ...], \"defaults\": {...}, \"leader\": {...}}",
                true,
            ),
            (
                "close",
                "boolean",
                "close removed members' panes (once idle)",
                false,
            ),
            (
                "force",
                "boolean",
                "take a model Claude Code or Codex doesn't seem to know",
                false,
            ),
            CONFIRM,
        ],
        read_only: false,
        leader_only: true,
        destructive: true,
        confirm: true,
        list_key: None,
    },
    Tool {
        name: "restart",
        title: "Restart agents",
        description: "Restart a member's agent (`name`), or every member on an older model \
                      or setting than it has now (`stale`) or every one (`all`), each once \
                      idle, as `rex-crew restart`. Without confirm it says who would restart; \
                      with confirm: true it does it. For the leader.",
        params: &[
            PROJECT,
            ("name", "string", "a crew member, or `leader`", false),
            (
                "stale",
                "boolean",
                "every member whose model or setting has moved on",
                false,
            ),
            ("all", "boolean", "every running agent", false),
            (
                "leaders",
                "boolean",
                "with stale or all: the leaders too, only when idle with an empty prompt",
                false,
            ),
            (
                "fresh",
                "boolean",
                "a new session, not the old one resumed",
                false,
            ),
            (
                "force",
                "boolean",
                "a named member even when it is working",
                false,
            ),
            (
                "all_projects",
                "boolean",
                "with stale or all: every crew on this machine",
                false,
            ),
            (
                "all_hosts",
                "boolean",
                "with stale or all: and every host in `rex hosts`",
                false,
            ),
            CONFIRM,
        ],
        read_only: false,
        leader_only: true,
        destructive: true,
        confirm: true,
        list_key: None,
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
            "destructiveHint": t.destructive,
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
                    "object" => v.is_object(),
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

/// What a tool call does: run a command line (after the program) with that
/// input, adding a note to its answer; or only say what it would run.
#[derive(Debug, PartialEq)]
enum Step {
    Run {
        argv: Vec<String>,
        input: Vec<u8>,
        note: Option<String>,
    },
    Preview(String),
}

fn text_arg(args: &Map<String, Value>, key: &str) -> Option<String> {
    args.get(key).and_then(Value::as_str).map(str::to_string)
}

/// Every crew a machine default would reach, in words.
fn reach_text(reach: &[(String, Vec<String>)], leaders: bool) -> String {
    if reach.is_empty() {
        return "It would reach no crew: there are none on this machine yet.".into();
    }
    let mut takes = Vec::new();
    let mut keep = Vec::new();
    for (crew, names) in reach {
        if names.is_empty() {
            keep.push(crew.as_str());
        } else if leaders {
            takes.push(crew.clone());
        } else {
            takes.push(format!("{} ({})", crew, names.join(", ")));
        }
    }
    let mut text = String::from("It would reach, at their next start: ");
    text.push_str(&if takes.is_empty() {
        "nobody".to_string()
    } else if leaders {
        format!("the leaders of {}", takes.join(", "))
    } else {
        takes.join("; ")
    });
    text.push('.');
    if !keep.is_empty() {
        text.push_str(&format!(" Nobody in {} takes it.", keep.join(", ")));
    }
    text
}

/// Every crew and host a restart dry run would touch, in words, from its
/// --json answer.
fn restart_reach(doc: &Value) -> String {
    let crews = |projects: Option<&Value>, prefix: &str| -> Vec<String> {
        let mut out = Vec::new();
        for p in projects.and_then(Value::as_array).into_iter().flatten() {
            let name = p.get("name").and_then(Value::as_str).unwrap_or("?");
            if let Some(err) = p.get("error").and_then(Value::as_str) {
                out.push(format!("{}{} (skipped: {})", prefix, name, err));
                continue;
            }
            let members: Vec<String> = p
                .get("members")
                .and_then(Value::as_array)
                .into_iter()
                .flatten()
                .map(|m| {
                    let who = m.get("name").and_then(Value::as_str).unwrap_or("?");
                    match m.get("action").and_then(Value::as_str) {
                        Some("would restart") | None => who.to_string(),
                        Some(action) => format!("{} {}", who, action),
                    }
                })
                .collect();
            out.push(match members.is_empty() {
                true => format!("{}{} (nobody)", prefix, name),
                false => format!("{}{} ({})", prefix, name, members.join(", ")),
            });
        }
        out
    };
    let mut parts = crews(doc.get("projects"), "");
    for h in doc
        .get("hosts")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
    {
        let host = h.get("host").and_then(Value::as_str).unwrap_or("?");
        match h.get("error").and_then(Value::as_str) {
            Some(err) => parts.push(format!("host {} skipped: {}", host, err)),
            None => {
                let there = crews(h.get("projects"), &format!("{}: ", host));
                if there.is_empty() {
                    parts.push(format!("host {}: no open crew tabs", host));
                }
                parts.extend(there);
            }
        }
    }
    match parts.is_empty() {
        true => "It would touch no crew: no open crew tabs.".into(),
        false => format!("It would touch: {}.", parts.join("; ")),
    }
}

/// The note on a dry run's answer.
fn dry_run_note(t: &Tool) -> String {
    format!(
        "This was the dry run: nothing changed. Call {} again with \"confirm\": true to do it.",
        t.name
    )
}

/// What a tool call runs. A value from the arguments is never a word of
/// its own that could read as an option: the project goes as
/// --project=VALUE, other options as --OPTION=VALUE, and positionals after
/// "--".
fn step(t: &Tool, args: &Map<String, Value>) -> Step {
    let text = |key: &str| args.get(key).and_then(Value::as_str).map(str::to_string);
    let flag = |key: &str| args.get(key).and_then(Value::as_bool).unwrap_or(false);
    let number = |key: &str| args.get(key).and_then(Value::as_i64);
    let confirmed = flag("confirm");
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
        "send" => &["send"],
        "report" => &["report"],
        "set" => &["set"],
        "recrew" => &["recrew", "--plan", "-", "--json"],
        "restart" => &["restart"],
        _ => &[],
    };
    argv.extend(words.iter().map(|w| w.to_string()));
    let mut input = Vec::new();
    let mut note = None;
    // Flags named as the tool's boolean arguments (all_hosts: --all-hosts).
    let flags = |argv: &mut Vec<String>, names: &[&str]| {
        for name in names {
            if flag(name) {
                argv.push(format!("--{}", name.replace('_', "-")));
            }
        }
    };
    let rest = |argv: &mut Vec<String>, words: &[Option<String>]| {
        argv.push("--".into());
        argv.extend(words.iter().flatten().cloned());
    };
    match t.name {
        "brief" => {
            if let Some(name) = text("name") {
                rest(&mut argv, &[Some(name)]);
            }
        }
        "mail_read" => argv.extend(number("id").map(|n| n.to_string())),
        "mail_all" => {
            if let Some(n) = number("lines") {
                argv.push(format!("--lines={}", n));
            }
        }
        "overview" => flags(&mut argv, &["all_hosts"]),
        "projects" => flags(&mut argv, &["all_hosts", "tabs"]),
        "send" => rest(&mut argv, &[text("to"), text("message")]),
        "report" => rest(&mut argv, &[text("message")]),
        "set" => {
            for key in ["for", "agent"] {
                if let Some(value) = text(key) {
                    argv.push(format!("--{}={}", key, value));
                }
            }
            flags(&mut argv, &["machine", "force"]);
            rest(&mut argv, &[text("key"), text("value")]);
        }
        "recrew" => {
            let plan = args.get("plan").cloned().unwrap_or(Value::Null);
            input = format!("{}\n", dumps(&plan, Shape::Compact, false)).into_bytes();
            flags(&mut argv, &["close", "force"]);
            if !confirmed {
                argv.push("--dry-run".into());
                note = Some(dry_run_note(t));
            }
        }
        "restart" => {
            flags(
                &mut argv,
                &[
                    "fresh",
                    "force",
                    "stale",
                    "all",
                    "leaders",
                    "all_projects",
                    "all_hosts",
                ],
            );
            if flag("stale") || flag("all") {
                argv.push("--json".into());
                if !confirmed {
                    argv.push("--dry-run".into());
                    note = Some(dry_run_note(t));
                }
            }
            if let Some(name) = text("name") {
                rest(&mut argv, &[Some(name)]);
            }
        }
        _ => {}
    }
    // A change with no dry run of its own: say what it would run (and, for
    // this machine's default, every crew it would reach).
    if t.confirm && !confirmed && note.is_none() {
        let words: Vec<String> = argv.iter().map(|w| shlex_quote(w)).collect();
        let mut text = format!(
            "Nothing changed yet. With \"confirm\": true, {} runs: rex-crew {}",
            t.name,
            words.join(" ")
        );
        if t.name == "set" && flag("machine") {
            let key = text_arg(args, "key");
            let agent = text_arg(args, "agent").unwrap_or_else(|| "claude".into());
            let leaders = text_arg(args, "for").as_deref() == Some("leader");
            text.push('\n');
            text.push_str(&reach_text(
                &crate::cmd::set::machine_reach(key.as_deref().unwrap_or(""), &agent, leaders),
                leaders,
            ));
        }
        return Step::Preview(text);
    }
    Step::Run { argv, input, note }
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

/// Why the caller may not use a leader's tool, or None: a crew member is
/// refused, and so is a leader for a project it doesn't lead; outside any
/// crew (the user's own shell) it runs as the CLI does.
fn not_the_leader(t: &Tool, args: &Map<String, Value>) -> Option<String> {
    let (project, name) = caller()?;
    if name.as_deref() != Some("leader") {
        return Some(format!(
            "{} is the leader's: {} is a crew member",
            t.name,
            name.as_deref().unwrap_or("this agent")
        ));
    }
    // The project it names; one that can't be found is the command's to
    // refuse, in its own words.
    let asked = args.get("project").and_then(Value::as_str)?;
    let target = resolve_project(Some(asked)).ok()?;
    (target.name != project).then(|| {
        format!(
            "{} is the leader's of {}: this agent leads {}",
            t.name, target.name, project
        )
    })
}

/// Why a message is refused when it would go to a crew other than the
/// caller's own: there the CLI can't tell who sent it, and a leader would
/// take it as the user's word. Outside any crew it runs as the CLI does.
fn another_crew(t: &Tool, args: &Map<String, Value>) -> Option<String> {
    let (project, name) = caller()?;
    let asked = args.get("project").and_then(Value::as_str)?;
    let target = resolve_project(Some(asked)).ok()?;
    (target.name != project).then(|| {
        format!(
            "{} goes to your own crew: this agent is {} of {}",
            t.name,
            name.as_deref().unwrap_or("a member"),
            project
        )
    })
}

/// The longest a tool's command may run: TIMEOUT, and for a restart on
/// every host, as long as each host may take too.
fn timeout_for(t: &Tool, args: &Map<String, Value>) -> Duration {
    let all_hosts = args.get("all_hosts").and_then(Value::as_bool) == Some(true);
    if t.name != "restart" || !all_hosts {
        return TIMEOUT;
    }
    let hosts = crate::rex::Rex::new()
        .map(|rex| crate::hosts::rex_hosts(&rex.bin, crate::hosts::HOST_TIMEOUT).len())
        .unwrap_or(0);
    // each host: two server ids, then crew_restart; and listing them first
    let per_host = crate::cmd::restart::HOST_RESTART_TIMEOUT + 2.0 * crate::hosts::HOST_TIMEOUT;
    TIMEOUT + Duration::from_secs_f64(crate::hosts::HOST_TIMEOUT + per_host * hosts as f64)
}

/// Why a restart is refused when it would restart the caller itself (its
/// tool call would end with it), or None.
fn restarts_itself(t: &Tool, args: &Map<String, Value>) -> Option<String> {
    let name = args.get("name").and_then(Value::as_str);
    if t.name != "restart" || name.is_none() {
        return None;
    }
    let (project, me) = caller()?;
    let target = match args.get("project").and_then(Value::as_str) {
        Some(asked) => resolve_project(Some(asked)).ok()?.name,
        None => project.clone(),
    };
    (target == project && name == me.as_deref()).then(|| {
        format!(
            "an agent can't restart itself through its own tool: run `rex-crew -p {} restart {}` \
             from another shell (or switch its model with /model in its pane)",
            shlex_quote(&project),
            name.unwrap_or_default()
        )
    })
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
    if t.leader_only {
        if let Some(why) = not_the_leader(t, &args) {
            return Ok(result(&why, true, None));
        }
    }
    if let Some(why) = restarts_itself(t, &args) {
        return Ok(result(&why, true, None));
    }
    if t.name == "send" || t.name == "report" {
        if let Some(why) = another_crew(t, &args) {
            return Ok(result(&why, true, None));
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
    let (argv, input, note) = match step(t, &args) {
        Step::Preview(text) => return Ok(result(&text, false, None)),
        Step::Run { argv, input, note } => (argv, input, note),
    };
    let mut cmd = Command::new(exe);
    cmd.args(argv);
    // Its own input (maybe none), never the server's stdin (the client's
    // messages).
    let limit = timeout_for(t, &args);
    let ran = match proc::run(cmd, Some(&input), limit) {
        Ok(ran) => ran,
        Err(RunError::Timeout) => {
            let mut why = format!(
                "rex-crew didn't answer {} in {} s, and was stopped",
                t.name,
                limit.as_secs()
            );
            if !t.read_only {
                why.push_str(
                    "; it may have done part of it: check with status (or overview) before \
                     calling it again",
                );
            }
            return Ok(result(&why, true, None));
        }
        Err(RunError::Os(e)) => {
            return Ok(result(&format!("can't run rex-crew: {}", e), true, None))
        }
    };
    let out = String::from_utf8_lossy(&ran.stdout);
    if ran.code == Some(0) {
        let mut notes = String::from_utf8_lossy(&ran.stderr).into_owned();
        if let Some(mut note) = note {
            if t.name == "restart" {
                if let Ok(doc) = jsonfmt::loads(out.trim()) {
                    note = format!("{}\n{}", restart_reach(&doc), note);
                }
            }
            if !notes.is_empty() && !notes.ends_with('\n') {
                notes.push('\n');
            }
            notes.push_str(&note);
        }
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

    fn argv(t: &str, args: Value) -> Vec<String> {
        match step(tool(t).unwrap(), args.as_object().unwrap()) {
            Step::Run { argv, .. } => argv,
            other => panic!("{}: {:?}", t, other),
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
                        "object" => json!({"crew": []}),
                        _ => json!(2),
                    },
                );
            }
            assert_eq!(bad_arguments(t, &args), None, "{}", t.name);
            let Step::Run { argv, .. } = step(t, &args) else {
                panic!("{} with confirm", t.name);
            };
            let takes_project = t.params.iter().any(|(name, ..)| *name == "project");
            assert_eq!(argv[0] == "--project=x", takes_project, "{}", t.name);
            // every value from the arguments is one word: after "--" or
            // glued to its option
            assert!(!argv.iter().any(|a| a == "x" || a == "2") || argv.contains(&"--".into()));
            assert_eq!(t.confirm, t.params.contains(&CONFIRM), "{}", t.name);
        }
        assert_eq!(
            argv("mail_read", json!({"project": "demo", "id": 7})),
            ["--project=demo", "mail", "--json", "--", "read", "7"]
        );
        assert_eq!(
            argv("brief", json!({"project": "-h", "name": "--help"})),
            ["--project=-h", "brief", "--", "--help"]
        );
        assert_eq!(
            argv("send", json!({"to": "dev", "message": "--force -n 5"})),
            ["send", "--", "dev", "--force -n 5"]
        );
        assert_eq!(
            argv("report", json!({"message": "-h"})),
            ["report", "--", "-h"]
        );
        assert_eq!(
            argv(
                "set",
                json!({"key": "model", "value": "-x", "for": "-n", "force": true,
                               "confirm": true})
            ),
            ["set", "--for=-n", "--force", "--", "model", "-x"]
        );
        assert_eq!(
            argv("restart", json!({"stale": true, "all_projects": true})),
            [
                "restart",
                "--stale",
                "--all-projects",
                "--json",
                "--dry-run"
            ]
        );
        assert_eq!(
            argv(
                "restart",
                json!({"name": "-h", "fresh": true, "confirm": true})
            ),
            ["restart", "--fresh", "--", "-h"]
        );
        let Step::Run { argv, input, note } = step(
            tool("recrew").unwrap(),
            json!({"plan": {"crew": [{"name": "dev"}]}, "close": true})
                .as_object()
                .unwrap(),
        ) else {
            panic!("recrew")
        };
        assert_eq!(
            argv,
            ["recrew", "--plan", "-", "--json", "--close", "--dry-run"]
        );
        assert_eq!(input, b"{\"crew\": [{\"name\": \"dev\"}]}\n");
        assert!(note.unwrap().contains("dry run"));
        // a change with no dry run of its own says what it would run
        let preview = |t: &str, args: Value| step(tool(t).unwrap(), args.as_object().unwrap());
        assert_eq!(
            preview(
                "set",
                json!({"key": "model", "value": "it's", "for": "dev"})
            ),
            Step::Preview(
                "Nothing changed yet. With \"confirm\": true, set runs: rex-crew set \
                 --for=dev -- model 'it'\"'\"'s'"
                    .into()
            )
        );
        assert!(matches!(
            preview("restart", json!({"name": "dev"})),
            Step::Preview(_)
        ));
    }

    #[test]
    fn what_a_change_would_reach() {
        let reach = vec![
            ("a".to_string(), vec!["dev".to_string(), "qa".to_string()]),
            ("b".to_string(), vec![]),
            ("c".to_string(), vec!["rev".to_string()]),
        ];
        assert_eq!(
            reach_text(&reach, false),
            "It would reach, at their next start: a (dev, qa); c (rev). Nobody in b takes it."
        );
        let leaders = vec![("a".to_string(), vec!["leader".to_string()])];
        assert_eq!(
            reach_text(&leaders, true),
            "It would reach, at their next start: the leaders of a."
        );
        assert_eq!(
            reach_text(&[], false),
            "It would reach no crew: there are none on this machine yet."
        );
        let doc = json!({"dry_run": true, "projects": [
            {"name": "a", "members": [{"name": "dev", "action": "would restart"},
                                      {"name": "leader", "action": "restart by hand"}]},
            {"name": "b", "members": []},
            {"name": "c", "error": "no tab"}],
            "hosts": [{"host": "pro", "projects": [{"name": "d", "members": [
                {"name": "qa", "action": "would restart"}]}]},
                      {"host": "old", "error": "no answer"},
                      {"host": "idle", "projects": []}]});
        assert_eq!(
            restart_reach(&doc),
            "It would touch: a (dev, leader restart by hand); b (nobody); c (skipped: no tab); \
             pro: d (qa); host old skipped: no answer; host idle: no open crew tabs."
        );
    }
}
