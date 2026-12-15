//! `rex-crew set`: the crew's default effort or model, or one member's or
//! the leader's.

use std::ffi::OsStr;
use std::os::unix::ffi::OsStrExt;

use serde_json::json;

use crate::agents::{apply_default, apply_setting, clears, default_reach, settings_summary};
use crate::args::{self, Arg, Args, Spec};
use crate::cli::Invocation;
use crate::crew_err;
use crate::error::Result;
use crate::out;
use crate::project::Locked;
use crate::pyrepr::os_repr;

const USAGE: &str = "usage: rex-crew set [-h] [--for NAME] [--agent AGENT] {effort,model} value";
const HELP: &str = "set the crew's default effort or model, or one member's or the leader's (takes
effect when the agent restarts)

positional arguments:
  {effort,model}
  value           the level or model; \"default\" clears it

options:
  -h, --help      show this help message and exit
  --for NAME      a crew member or \"leader\" (default: the crew default)
  --agent AGENT   for a default model: the agent it is for (default: the
                  leader's agent); model names differ between agents
";

/// What runs under the project's lock: the change, saved. The notes.
fn change(
    project: &mut Locked,
    key: &str,
    value: &str,
    who: Option<&OsStr>,
    agent: Option<&OsStr>,
) -> Result<Vec<String>> {
    let agent = agent.filter(|a| !a.is_empty());
    let Some(who) = who else {
        let lossy;
        let agent = match agent {
            // An agent that isn't UTF-8 is nobody's name.
            Some(a) if key == "model" && a.to_str().is_none() => {
                return Err(crew_err!(
                    "unknown agent {}; define it under \"agents\" in {}",
                    os_repr(a.as_bytes()),
                    project.config_path
                ))
            }
            Some(a) => {
                lossy = a.to_string_lossy();
                Some(&*lossy)
            }
            None => None,
        };
        let notes = apply_default(project, key, value, agent)?;
        project.save_config()?;
        return Ok(notes);
    };
    if agent.is_some() {
        return Err(crew_err!(
            "--agent goes with the crew default; --for already names who"
        ));
    }
    let name = who
        .to_str()
        .filter(|w| *w == "leader" || project.member(w).is_some());
    let Some(person) = name.and_then(|name| project.person_mut(name)) else {
        return Err(crew_err!("no crew member {}", os_repr(who.as_bytes())));
    };
    if name == Some("leader") && !person.contains_key("agent") {
        person.insert("agent".to_string(), json!("claude"));
    }
    let mut target = person.clone();
    let notes = apply_setting(project, &mut target, key, value)?;
    if let Some(person) = name.and_then(|name| project.person_mut(name)) {
        *person = target;
    }
    project.save_config()?;
    Ok(notes)
}

fn set(inv: &Invocation, args: &Args) -> Result<()> {
    let mut project = super::resolve(inv)?;
    let key = args.text("key").and_then(OsStr::to_str).unwrap_or_default();
    let Some(value) = args.text("value").unwrap_or_default().to_str() else {
        return Err(crew_err!("the value isn't valid UTF-8"));
    };
    let (who, agent) = (args.text("target"), args.text("agent"));
    let notes = {
        let mut locked = project.lock()?;
        change(&mut locked, key, value, who, agent)?
    };
    let shown = if clears(value) { "cleared" } else { value };
    let mut text = match who.and_then(OsStr::to_str) {
        None => format!(
            "crew default {}: {}, for {}. They pick it up on `rex-crew restart NAME`.\n",
            key,
            shown,
            default_reach(&project, key, agent.and_then(OsStr::to_str))
        ),
        Some("leader") => format!(
            "leader {}: {}. It applies when rex-crew next starts the leader (a running leader \
             is not changed).\n",
            key, shown
        ),
        Some(who) => format!(
            "{} {}: {}. It takes effect on `rex-crew restart {}`.\n",
            who, key, shown, who
        ),
    };
    for note in notes {
        text.push_str(&format!("  note: {}\n", note));
    }
    for line in settings_summary(&project) {
        text.push_str(&format!("  {}\n", line));
    }
    out::print(&text);
    Ok(())
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP)
        .arg(Arg::pos("key").choices(&["effort", "model"]))
        .arg(Arg::pos("value"))
        .arg(Arg::opt(&["--for"]).dest("target").metavar("NAME"))
        .arg(Arg::opt(&["--agent"]))
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    super::ended(set(inv, &args));
}
