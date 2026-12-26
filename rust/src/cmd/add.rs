//! `rex-crew add`: add a crew member, or update one.

use std::ffi::OsStr;
use std::os::unix::ffi::OsStrExt;

use serde_json::{json, Map, Value};

use crate::agents::{apply_setting, check_model, check_setting, preset};
use crate::args::{self, Arg, Args, Spec};
use crate::cli::Invocation;
use crate::crew_err;
use crate::error::Result;
use crate::out;
use crate::project::{get_str, name_ok, RESERVED_NAMES, SETTINGS};
use crate::pyrepr::{os_repr, truthy};

/// `add` notes it past this many agent members (not the leader, not plain
/// shells); see docs/research/multi-agent-crews.md.
const CREW_HINT_SIZE: usize = 3;

const USAGE: &str = "usage: rex-crew add [-h] [--agent AGENT] [--role ROLE] [--cwd CWD] [--arg ARG]
                    [--effort EFFORT] [--model MODEL] [--force]
                    name";
const HELP: &str = "add or update a crew member

positional arguments:
  name

options:
  -h, --help       show this help message and exit
  --agent AGENT    claude, codex, opencode, shell, or one from \"agents\"
  --role ROLE      what this member is responsible for
  --cwd CWD        working directory: relative to the crew's root, or an
                   absolute path (a crew can span several repos)
  --arg ARG        extra argument for the agent command (repeatable), such as
                   --arg=--verbose
  --effort EFFORT  reasoning effort for this member, such as medium (\"default\"
                   clears it: the crew default applies)
  --model MODEL    model for this member, such as sonnet (\"default\" clears it)
  --force          a model Claude Code or Codex doesn't seem to know, as it is
";

/// An option's value as text; refused, by the name the Python gives it,
/// when it isn't valid UTF-8 (a JSON file can't hold it).
fn utf8<'a>(label: &str, value: Option<&'a OsStr>) -> Result<Option<&'a str>> {
    match value.map(OsStr::to_str) {
        Some(None) => Err(crew_err!("{} isn't valid UTF-8", label)),
        Some(text) => Ok(text),
        None => Ok(None),
    }
}

fn add(inv: &Invocation, args: &Args) -> Result<()> {
    let mut project = super::resolve(inv)?;
    let given = args.text("name").unwrap_or_default();
    let name = given
        .to_str()
        .filter(|n| name_ok(n) && !RESERVED_NAMES.contains(n));
    let Some(name) = name else {
        return Err(crew_err!("bad crew name {}", os_repr(given.as_bytes())));
    };
    let role = utf8("--role", args.text("role"))?;
    let cwd = utf8("--cwd", args.text("cwd"))?;
    let extra: Option<Vec<&str>> = match args.list("arg") {
        Some(list) => Some(
            list.iter()
                .map(|a| {
                    a.to_str()
                        .ok_or_else(|| crew_err!("--arg isn't valid UTF-8"))
                })
                .collect::<Result<_>>()?,
        ),
        None => None,
    };
    let given_settings = [
        utf8("--effort", args.text("effort"))?,
        utf8("--model", args.text("model"))?,
    ];
    // --agent isn't checked with the others: one that isn't UTF-8 is an
    // agent nobody defined.
    let agent: Option<&OsStr> = args.text("agent").filter(|a| !a.is_empty());
    let created = project.member(name).is_none();
    if created {
        let member = json!({"name": name, "agent": "claude", "role": ""});
        if let Some(crew) = project.config.get_mut("crew").and_then(Value::as_array_mut) {
            crew.push(member);
        }
    }
    if let Some(agent) = agent {
        let Some(agent) = agent.to_str() else {
            return Err(crew_err!(
                "unknown agent {}; define it under \"agents\" in {}",
                os_repr(agent.as_bytes()),
                project.config_path
            ));
        };
        project.set_field(name, "agent", json!(agent));
    }
    if let Some(role) = role {
        project.set_field(name, "role", json!(role));
    }
    if let Some(cwd) = cwd {
        project.set_field(name, "cwd", json!(cwd));
    }
    // A copy to check and change; it goes back before the file is written.
    let mut member: Map<String, Value> = match project.member(name) {
        Some(Value::Object(m)) => m.clone(),
        _ => Map::new(),
    };
    if let Some(extra) = extra {
        member.insert("args".to_string(), json!(extra));
    }
    let agent_now = get_str(&Value::Object(member.clone()), "agent")
        .unwrap_or_default()
        .to_string();
    preset(&project, &agent_now)?; // validates the agent name
                                   // A model the agent doesn't seem to know: the given one, or one kept
                                   // across an agent change.
    let model = given_settings[1].or_else(|| {
        agent.and(
            member
                .get("model")
                .filter(|v| truthy(v))
                .and_then(Value::as_str),
        )
    });
    if let Some(model) = model {
        check_model(&agent_now, model, args.flag("force"))?;
    }
    let mut notes = Vec::new();
    for (key, value) in SETTINGS.iter().zip(given_settings) {
        if let Some(value) = value {
            notes.extend(apply_setting(&project, &mut member, key, value)?);
        }
    }
    // An agent change can make a kept setting invalid.
    for (key, value) in SETTINGS.iter().zip(given_settings) {
        let kept = member
            .get(*key)
            .filter(|v| truthy(v))
            .and_then(Value::as_str);
        if let (Some(kept), None, Some(_)) = (kept, value, agent) {
            notes.extend(check_setting(&project, &agent_now, key, kept)?);
        }
    }
    if let Some(person) = project.person_mut(name) {
        *person = member;
    }
    project.save_config()?;
    if created {
        out::print(&format!(
            "added crew member {} ({}). Run `rex-crew up` to start it.\n",
            name, agent_now
        ));
        // Agent members: any preset that starts a program (the shell starts
        // none). An agent nobody defined, on another member, ends it here.
        let mut agents = 0;
        for m in project.members() {
            let agent = get_str(m, "agent").filter(|a| !a.is_empty());
            let preset = preset(&project, agent.unwrap_or("claude"))?;
            if preset.get("start").is_some_and(|s| !s.is_null()) {
                agents += 1;
            }
        }
        if agents > CREW_HINT_SIZE {
            notes.push(format!(
                "{} agents in the crew now. Past {}, coordination usually costs more than it \
                 adds on coding work: give each extra one its own parallel area (a directory or \
                 a worktree with --cwd), or keep the work with fewer members",
                agents, CREW_HINT_SIZE
            ));
        }
    } else {
        out::print(&format!(
            "updated crew member {} ({}). It takes effect on `rex-crew restart {}`.\n",
            name, agent_now, name
        ));
    }
    let notes: String = notes
        .iter()
        .map(|note| format!("  note: {}\n", note))
        .collect();
    out::print(&notes);
    Ok(())
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP)
        .arg(Arg::pos("name"))
        .arg(Arg::opt(&["--agent"]))
        .arg(Arg::opt(&["--role"]))
        .arg(Arg::opt(&["--cwd"]))
        .arg(Arg::opt(&["--arg"]).append())
        .arg(Arg::opt(&["--effort"]))
        .arg(Arg::opt(&["--model"]))
        .arg(Arg::flag(&["--force"]))
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    super::ended(add(inv, &args));
}
