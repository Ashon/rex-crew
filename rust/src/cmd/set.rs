//! `rex-crew set`: the crew's default effort or model, or one member's or
//! the leader's.

use std::ffi::OsStr;
use std::os::unix::ffi::OsStrExt;

use serde_json::{json, Map, Value};

use crate::agents::{
    agent_of, apply_default, apply_setting, builtin_preset, check_model, clears, default_reach,
    effort_levels, leader_cfg, member_setting, name_of, setting_supported, settings_summary,
    Source,
};
use crate::args::{self, Arg, Args, Spec};
use crate::cli::Invocation;
use crate::crew_err;
use crate::error::Result;
use crate::out;
use crate::project::Locked;
use crate::pyrepr::{os_repr, str_repr};

const USAGE: &str = "usage: rex-crew set [-h] [--for NAME] [--agent AGENT] [--machine] [--force]
                    {effort,model} value";
const HELP: &str = "set the crew's default effort or model, or one member's or the leader's (takes
effect when the agent restarts)

positional arguments:
  {effort,model}
  value           the level or model; \"default\" clears it

options:
  -h, --help      show this help message and exit
  --for NAME      a crew member or \"leader\" (default: the crew default)
  --agent AGENT   for a default model: the agent it is for (default: the
                  leader's agent, or claude with --machine); model names
                  differ between agents
  --machine       this machine's default, for every crew (config.json): for
                  crew members, or with --for leader for leaders; a crew's
                  own default and a member's own setting win
  --force         a model Claude Code or Codex doesn't seem to know, as it is
";

/// Every built-in agent that takes `key`, with its preset.
fn builtin_takers(key: &str) -> Vec<(&'static str, Map<String, Value>)> {
    ["claude", "codex", "opencode"]
        .into_iter()
        .filter_map(|a| match builtin_preset(a) {
            Some(Value::Object(p)) if setting_supported(&p, key) => Some((a, p)),
            _ => None,
        })
        .collect()
}

/// Who a machine default for key would reach on this machine: for each
/// crew, the members (or, for leaders, the leader) that set none of their
/// own and whose crew sets none (for a model, those on that agent), as
/// (crew, names); crews where it reaches nobody have no names.
pub fn machine_reach(key: &str, agent: &str, leaders: bool) -> Vec<(String, Vec<String>)> {
    let mut names: Vec<String> = crate::project::load_registry()
        .map(|r| r.keys().cloned().collect())
        .unwrap_or_default();
    names.extend(crate::project::home_crews().into_keys());
    names.sort();
    names.dedup();
    let mut reach = Vec::new();
    for name in names {
        let Ok(project) = crate::project::load_project_by_name(&name) else {
            continue;
        };
        let members: Vec<Value> = if leaders {
            vec![leader_cfg(&project)]
        } else {
            project.members().to_vec()
        };
        let takes: Vec<String> = members
            .iter()
            .filter(|m| key != "model" || agent_of(m) == agent)
            .filter(|m| {
                matches!(
                    member_setting(&project, m, key),
                    None | Some((_, Source::Machine))
                )
            })
            .map(|m| name_of(m).to_string())
            .collect();
        reach.push((project.name.clone(), takes));
    }
    reach
}

/// `set ... --machine`: this machine's default in config.json, "defaults"
/// for crew members or "leader" for leaders (agents::machine_setting()),
/// and what it did, printed.
fn set_machine(
    key: &str,
    value: &str,
    who: Option<&OsStr>,
    agent: Option<&OsStr>,
    force: bool,
) -> Result<()> {
    let section = match who.map(|w| w.to_str()) {
        None => "defaults",
        Some(Some("leader")) => "leader",
        Some(_) => {
            return Err(crew_err!(
                "--machine sets this machine's default for crew members, or with --for leader \
                 for leaders; set one member's own in its crew (without --machine)"
            ))
        }
    };
    let agent = match agent.filter(|a| !a.is_empty()).map(|a| a.to_str()) {
        Some(None) => return Err(crew_err!("the agent isn't valid UTF-8")),
        Some(Some(_)) if key == "effort" => {
            return Err(crew_err!(
                "--agent goes with model; the effort default is shared and each agent checks it \
                 against its own levels"
            ))
        }
        Some(Some(a)) => a,
        None => "claude",
    };
    let mut notes = Vec::new();
    if !clears(value) {
        if key == "effort" {
            let takers = builtin_takers("effort");
            let takes = |p: &Map<String, Value>| {
                let levels = effort_levels(p);
                levels.is_empty() || levels.contains(&value)
            };
            if !takers.iter().any(|(_, p)| takes(p)) {
                let levels: Vec<String> = takers
                    .iter()
                    .map(|(a, p)| format!("{}: {}", a, effort_levels(p).join(", ")))
                    .collect();
                return Err(crew_err!(
                    "no agent takes effort {} ({})",
                    str_repr(value),
                    levels.join("; ")
                ));
            }
            for (a, p) in &takers {
                if !takes(p) {
                    notes.push(format!(
                        "{} doesn't take effort {}; its agents start without it",
                        a,
                        str_repr(value)
                    ));
                }
            }
        } else {
            match builtin_preset(agent) {
                Some(Value::Object(p)) if !setting_supported(&p, "model") => {
                    return Err(crew_err!("{} has no model option", agent));
                }
                Some(_) => {}
                None => notes.push(format!(
                    "{} isn't a built-in agent; it reaches the crews that define it",
                    agent
                )),
            }
            check_model(agent, value, force)?;
        }
    }
    crate::claudeline::edit_user_config(|cfg| {
        let mut part = match cfg.get(section) {
            Some(Value::Object(p)) => p.clone(),
            _ => Map::new(),
        };
        if key == "model" {
            let mut models = match part.get("model") {
                Some(Value::Object(m)) => m.clone(),
                _ => Map::new(),
            };
            if clears(value) {
                models.shift_remove(agent);
            } else {
                models.insert(agent.to_string(), json!(value));
            }
            if models.is_empty() {
                part.shift_remove("model");
            } else {
                part.insert("model".into(), Value::Object(models));
            }
        } else if clears(value) {
            part.shift_remove(key);
        } else {
            part.insert(key.into(), json!(value));
        }
        if part.is_empty() {
            cfg.shift_remove(section);
        } else {
            cfg.insert(section.into(), Value::Object(part));
        }
    })?;
    let shown = if clears(value) { "cleared" } else { value };
    let whom = match (section, key) {
        ("leader", "model") => format!("{} leaders", agent),
        ("leader", _) => "leaders".to_string(),
        (_, "model") => format!("{} crew members", agent),
        _ => "crew members".to_string(),
    };
    let unless = if section == "leader" {
        "the leader sets none"
    } else {
        "the crew and the member set none"
    };
    let mut text = format!(
        "machine default {}: {}, for {} of every crew on this machine ({}), where {}. \
         Running agents pick it up when they restart.\n",
        key,
        shown,
        whom,
        crate::claudeline::user_config_path(),
        unless
    );
    for note in notes {
        text.push_str(&format!("  note: {}\n", note));
    }
    out::print(&text);
    Ok(())
}

/// What runs under the project's lock: the change, saved. The notes.
fn change(
    project: &mut Locked,
    key: &str,
    value: &str,
    who: Option<&OsStr>,
    agent: Option<&OsStr>,
    force: bool,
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
        if key == "model" {
            let leader = agent_of(&leader_cfg(project)).to_string();
            check_model(agent.unwrap_or(&leader), value, force)?;
        }
        let notes = apply_default(project, key, value, agent)?;
        project.save_config()?;
        retry_failed(project, key, value)?;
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
    if key == "model" {
        check_model(agent_of(&Value::Object(target.clone())), value, force)?;
    }
    let notes = apply_setting(project, &mut target, key, value)?;
    if let Some(person) = name.and_then(|name| project.person_mut(name)) {
        *person = target;
    }
    project.save_config()?;
    retry_failed(project, key, value)?;
    Ok(notes)
}

/// A model set again that an agent failed to start with is tried once more
/// at its next start (the relay marks it again if it still fails).
fn retry_failed(project: &mut Locked, key: &str, value: &str) -> Result<()> {
    if key == "model" && !clears(value) && crate::start::clear_failed(project, value) {
        project.save_state()?;
    }
    Ok(())
}

fn set(inv: &Invocation, args: &Args) -> Result<()> {
    // The crew first (a missing one is named before a bad value); --machine
    // needs none.
    let machine = args.flag("machine");
    let project = if machine {
        None
    } else {
        Some(super::resolve(inv)?)
    };
    let key = args.text("key").and_then(OsStr::to_str).unwrap_or_default();
    let Some(value) = args.text("value").unwrap_or_default().to_str() else {
        return Err(crew_err!("the value isn't valid UTF-8"));
    };
    let (who, agent) = (args.text("target"), args.text("agent"));
    let Some(mut project) = project else {
        return set_machine(key, value, who, agent, args.flag("force"));
    };
    let notes = {
        let mut locked = project.lock()?;
        change(&mut locked, key, value, who, agent, args.flag("force"))?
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
        .arg(Arg::flag(&["--machine"]))
        .arg(Arg::flag(&["--force"]))
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    super::ended(set(inv, &args));
}
