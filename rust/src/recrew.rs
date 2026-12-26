//! What a re-crew leaves for later, done once each member can take it: the
//! restarts of members that were busy, the panes of removed members to
//! close, and the role notes that follow a restart (the Python's
//! apply_recrew_pending and its helpers). The relay applies them every
//! tick; native `recrew` adds its plan, diff and --close side here.

use serde_json::{json, Map, Value};

use crate::agents::{cli, known_preset};
use crate::cmd::log::py_str;
use crate::crew_err;
use crate::error::Result;
use crate::msglog::is_plain_shell;
use crate::project::Project;
use crate::rex::{is_shell_process, Rex, World};
use crate::selfstart::shlex_quote;
use crate::sessions::learn_session;
use crate::start::{background_tasks, launch, shell_join, stop_agent};

/// The states in which a member can be restarted or its pane closed.
pub const READY_STATES: [&str; 4] = ["idle", "done", "shell", "missing"];

/// What was done for one pending entry: its name and the action, one of
/// "restart", "close", "stop" (now a plain shell pane, its old agent
/// stopped) or "exited" (its old agent had exited); a restart also says
/// whether it began a new session, and the command typed.
pub struct Done {
    pub name: String,
    pub action: &'static str,
    pub restart: Option<(bool, String)>,
}

impl Done {
    fn new(name: &str, action: &'static str) -> Done {
        Done {
            name: name.to_string(),
            action,
            restart: None,
        }
    }

    /// The record `recrew --apply-pending --json` prints.
    pub fn json(&self) -> Value {
        let mut d = Map::new();
        d.insert("name".into(), Value::String(self.name.clone()));
        d.insert("action".into(), Value::String(self.action.into()));
        if let Some((fresh, command)) = &self.restart {
            d.insert("fresh".into(), Value::Bool(*fresh));
            d.insert("command".into(), Value::String(command.clone()));
        }
        Value::Object(d)
    }

    pub fn fresh(&self) -> bool {
        self.restart.as_ref().is_some_and(|r| r.0)
    }
}

/// recrew_done_text(d).
pub fn recrew_done_text(d: &Done) -> String {
    match d.action {
        "restart" => format!("restarted {}", d.name),
        "close" => format!("closed {}", d.name),
        "stop" => format!("stopped the old agent of {}", d.name),
        _ => format!("the old agent of {} has exited", d.name),
    }
}

fn slot_str(project: &Project, name: &str, key: &str) -> Option<String> {
    project
        .slot(name)
        .and_then(|slot| slot.get(key))
        .and_then(Value::as_str)
        .map(str::to_string)
}

fn member_agent(project: &Project, name: &str) -> Option<String> {
    project
        .member(name)
        .and_then(|m| m.get("agent"))
        .and_then(Value::as_str)
        .map(str::to_string)
}

fn slot_mut<'a>(project: &'a mut Project, name: &str) -> Option<&'a mut Map<String, Value>> {
    project.ensure_slot(name);
    let rec = if name == "leader" {
        project.state.get_mut("leader")
    } else {
        project.state.get_mut("crew").and_then(|c| c.get_mut(name))
    };
    rec.and_then(Value::as_object_mut)
}

/// The slot forgets the agent it was started with: from now on it holds
/// `agent` (the crew's, a plain shell's), and no session.
fn settle_agent(project: &mut Project, name: &str, agent: Option<String>) {
    if let Some(slot) = slot_mut(project, name) {
        if let Some(agent) = agent {
            slot.insert("agent".into(), Value::String(agent));
        }
        slot.shift_remove("session");
        slot.shift_remove("started_at");
    }
}

/// old_agent_in_pane(project, name): the agent a member's pane was started
/// with, when the crew now makes it a plain shell pane (a re-crew changed
/// it) and that agent wasn't stopped yet.
pub fn old_agent_in_pane(project: &Project, name: &str) -> Result<Option<String>> {
    if !is_plain_shell(project, name)? {
        return Ok(None);
    }
    let Some(was) = slot_str(project, name, "agent").filter(|a| !a.is_empty()) else {
        return Ok(None);
    };
    if Some(&was) == member_agent(project, name).as_ref() {
        return Ok(None);
    }
    let starts = known_preset(project, &was)
        .and_then(|p| p.get("start").cloned())
        .is_some_and(|s| crate::pyrepr::truthy(&s));
    Ok(starts.then_some(was))
}

/// recrew_state(rex, world, project, name): whether a member can be
/// restarted or closed now: idle, done, shell (no agent runs), missing (no
/// pane), or what it's doing (working, blocked, unknown when it reports
/// nothing, background tasks).
pub fn recrew_state(rex: &Rex, world: &World, project: &mut Project, name: &str) -> Result<String> {
    project.ensure_slot(name);
    let block = slot_str(project, name, "block_id");
    if !world.alive(block.as_deref()) {
        return Ok("missing".into());
    }
    let Some(block) = block else {
        return Ok("missing".into());
    };
    let Some(proc) = world.proc(Some(&block))? else {
        return Ok("unknown".into());
    };
    if is_shell_process(Some(&proc)) {
        if old_agent_in_pane(project, name)?.is_some() {
            // The old agent has exited: from now on this is a plain shell
            // pane, and an agent the user starts in it is theirs, never
            // stopped.
            let agent = member_agent(project, name);
            settle_agent(project, name, agent);
        }
        return Ok("shell".into());
    }
    let is_member = project.member(name).is_some();
    if is_member && is_plain_shell(project, name)? && old_agent_in_pane(project, name)?.is_none() {
        // A plain shell pane running a command: never type into it. (With
        // the old agent still there, its own report judges it.)
        return Ok("working".into());
    }
    let session = slot_str(project, name, "session");
    let st = rex.program_state(&block, session.as_deref())?;
    let state = st
        .as_ref()
        .and_then(|st| st.get("state"))
        .filter(|s| crate::pyrepr::truthy(s))
        .map(|s| py_str(Some(s)))
        .unwrap_or_else(|| "unknown".into());
    if state == "idle" || state == "done" {
        let agent = slot_str(project, name, "agent")
            .filter(|a| !a.is_empty())
            .or_else(|| member_agent(project, name))
            .unwrap_or_default();
        if background_tasks(rex, &block, st.as_ref(), &agent)? > 0 {
            return Ok("background tasks".into()); // idle, but a restart would kill them
        }
    }
    Ok(state)
}

/// recrew_restart(rex, project, world, member, fresh, cd): restart a
/// member's agent with its new settings (under the project's lock): stop
/// it, cd to its new folder if it moved, start it (a new session when
/// fresh). The command typed; None when it is a plain shell pane now.
pub fn recrew_restart(
    rex: &Rex,
    project: &mut Project,
    world: &World,
    member: &Value,
    fresh: bool,
    cd: Option<&str>,
) -> Result<Option<Vec<String>>> {
    let name = crate::agents::name_of(member).to_string();
    project.check_startable(&[&name])?; // before its agent is stopped
    project.ensure_slot(&name);
    let block = slot_str(project, &name, "block_id").unwrap_or_default();
    let proc = world.proc(Some(&block))?;
    if !fresh {
        learn_session(rex, project, member, proc.as_ref())?;
    }
    if proc.is_some() && !is_shell_process(proc.as_ref()) && !stop_agent(rex, &block)? {
        return Err(crew_err!("could not stop the agent in {}'s pane", name));
    }
    world.forget(&block);
    if fresh {
        settle_agent(project, &name, None);
    }
    let agent = crate::agents::agent_of(member).to_string();
    if crate::agents::preset(project, &agent)?
        .get("start")
        .is_none_or(Value::is_null)
    {
        // Now a plain shell pane: the old agent is stopped and nothing is
        // typed (a cd typed there would be the only command; it opens there
        // next time).
        settle_agent(project, &name, Some(agent));
        return Ok(None);
    }
    if let Some(cd) = cd {
        rex.key(&block, "ctrl+e")?;
        rex.key(&block, "ctrl+u")?;
        rex.type_text(&block, &format!("cd {}", shlex_quote(cd)))?;
        rex.key(&block, "enter")?;
    }
    launch(rex, project, member, fresh)
}

/// role_message(project, name).
pub fn role_message(project: &Project, name: &str) -> String {
    let role = project
        .member(name)
        .and_then(|m| m.get("role"))
        .filter(|r| crate::pyrepr::truthy(r))
        .map_or_else(|| "(none set)".to_string(), |r| py_str(Some(r)));
    format!(
        "Your role in the crew changed. It is now: {}\nYour brief (`{} brief {}`) has it; carry \
         on with it in mind.",
        role,
        cli(project),
        name
    )
}

/// tell_role(project, name, tell, notes): queue the role message for a
/// member, unless it is a plain shell pane: what is typed there runs as a
/// command.
pub fn tell_role(
    project: &Project,
    name: &str,
    tell: &mut Vec<Tell>,
    notes: &mut Vec<String>,
) -> Result<()> {
    if is_plain_shell(project, name)? {
        notes.push(format!(
            "{} is a plain shell pane: its new role is in crew.json; no message, which the \
             shell would run",
            name
        ));
        return Ok(());
    }
    tell.push((name.to_string(), role_message(project, name)));
    Ok(())
}

/// A message for a member: (name, text), sent once the lock is released.
pub type Tell = (String, String);

/// What became of one pending entry.
enum Outcome {
    /// It is moot: dropped.
    Moot,
    /// Not yet, and why (its state, or what went wrong).
    Wait(String),
    Done(Done),
}

fn flag(p: &Map<String, Value>, key: &str) -> bool {
    p.get(key).is_some_and(crate::pyrepr::truthy)
}

/// recrew_pending_step(rex, project, world, name, p, tell).
fn recrew_pending_step(
    rex: &Rex,
    project: &mut Project,
    world: &World,
    name: &str,
    p: &Map<String, Value>,
    tell: &mut Vec<Tell>,
) -> Result<Outcome> {
    let member = project.member(name).cloned();
    if p.get("action").and_then(Value::as_str) == Some("close") {
        if member.is_some() {
            return Ok(Outcome::Moot); // it was added back: nothing to close
        }
        let block = p.get("block_id").and_then(Value::as_str).unwrap_or("");
        let drop_slot = |project: &mut Project| {
            if let Some(Value::Object(crew)) = project.state.get_mut("crew") {
                crew.shift_remove(name);
            }
        };
        if !world.alive(Some(block)) {
            drop_slot(project);
            return Ok(Outcome::Moot);
        }
        let state = recrew_state(rex, world, project, name)?;
        if !READY_STATES.contains(&state.as_str()) {
            return Ok(Outcome::Wait(state));
        }
        if let Some(err) = rex.close_block(block)? {
            return Ok(Outcome::Wait(err));
        }
        drop_slot(project);
        return Ok(Outcome::Done(Done::new(name, "close")));
    }
    let Some(member) = member else {
        return Ok(Outcome::Moot);
    };
    let state = recrew_state(rex, world, project, name)?;
    if state == "missing" {
        return Ok(Outcome::Moot); // it starts with its settings when its pane opens
    }
    if !READY_STATES.contains(&state.as_str()) {
        return Ok(Outcome::Wait(state));
    }
    let fresh = flag(p, "fresh");
    let cd = p
        .get("cd")
        .filter(|c| crate::pyrepr::truthy(c))
        .map(|c| py_str(Some(c)));
    let argv = match recrew_restart(rex, project, world, &member, fresh, cd.as_deref()) {
        Ok(argv) => argv,
        Err(e) => return Ok(Outcome::Wait(e.to_string())),
    };
    if argv.is_none() && is_plain_shell(project, name)? {
        let action = if state == "shell" { "exited" } else { "stop" };
        return Ok(Outcome::Done(Done::new(name, action)));
    }
    if flag(p, "role") && !fresh {
        tell_role(project, name, tell, &mut Vec::new())?;
    }
    let command = argv.map_or_else(|| "(shell)".to_string(), |a| shell_join(&a));
    Ok(Outcome::Done(Done {
        restart: Some((fresh, command)),
        ..Done::new(name, "restart")
    }))
}

/// apply_recrew_pending(rex, project, world): restart (or close) the
/// members a re-crew left for later, those now idle. Under the project's
/// lock. What was done, what still waits ({"name", "action", "state"}),
/// and the messages to send once the lock is released.
/// The state is saved after each member, and one member's failure stays
/// its own: a member already restarted is never restarted again on the
/// next try.
pub fn apply_recrew_pending(
    rex: &Rex,
    project: &mut Project,
    world: &World,
) -> Result<(Vec<Done>, Vec<Value>, Vec<Tell>)> {
    // read_project_state() left out entries that aren't objects.
    let pend: Vec<(String, Map<String, Value>)> = match project.state.get("recrew_pending") {
        Some(Value::Object(pend)) => pend
            .iter()
            .filter_map(|(name, p)| Some((name.clone(), p.as_object()?.clone())))
            .collect(),
        _ => Vec::new(),
    };
    let (mut done, mut waiting, mut tell) = (Vec::new(), Vec::new(), Vec::new());
    for (name, p) in pend {
        // Any failure (the Python catches every exception) only makes it wait.
        let outcome = recrew_pending_step(rex, project, world, &name, &p, &mut tell)
            .unwrap_or_else(|e| Outcome::Wait(format!("failed: {}", e)));
        match outcome {
            Outcome::Wait(why) => {
                waiting.push(json!({"name": name, "action": p.get("action").cloned()
                    .unwrap_or(Value::Null), "state": why}));
                continue;
            }
            Outcome::Moot => {}
            Outcome::Done(d) => done.push(d),
        }
        drop_pending(project, &name);
        project.save_state()?;
    }
    if matches!(project.state.get("recrew_pending"), Some(Value::Object(p)) if p.is_empty()) {
        project.state.shift_remove("recrew_pending");
    }
    Ok((done, waiting, tell))
}

/// The entry `name` leaves the pending list; an empty list goes.
fn drop_pending(project: &mut Project, name: &str) {
    let empty = match project.state.get_mut("recrew_pending") {
        Some(Value::Object(pend)) => {
            pend.shift_remove(name);
            pend.is_empty()
        }
        _ => false,
    };
    if empty {
        project.state.shift_remove("recrew_pending");
    }
}

// ---------------------------------------------------------------------------
// The plan: what `recrew --plan` asks for, how it differs from the crew as it
// is, and bringing the running crew in line (the Python's plan_config,
// recrew_diff, recrew_lines and apply_recrew).

/// The keys a plan's member may give.
pub const PLAN_MEMBER_KEYS: [&str; 6] = ["agent", "role", "effort", "model", "cwd", "args"];
const SETTINGS: [&str; 2] = ["effort", "model"];
const COSTLY_EFFORTS: [&str; 3] = ["xhigh", "max", "ultra"];
/// Seconds a removed member's reports are still taken.
const RECREW_REMOVED_KEEP: f64 = 7.0 * 86400.0;

fn truthy(v: &Value) -> bool {
    crate::pyrepr::truthy(v)
}

/// project_with_config(project, cfg): the same project with another
/// crew.json (read as read_member_fields() reads it, in place).
pub fn with_config(project: &Project, cfg: &mut Value) -> Project {
    let read_as = crate::project::read_member_fields(cfg, &project.state);
    Project {
        config_path: project.config_path.clone(),
        definition_dir: project.definition_dir.clone(),
        kind: project.kind,
        config: cfg.clone(),
        root: project.root.clone(),
        name: project.name.clone(),
        state_path: project.state_path.clone(),
        state: project.state.clone(),
        read_as,
    }
}

fn shape_error() -> crate::error::CrewError {
    crew_err!("plan: each member is a JSON object with a \"name\" (a string)")
}

/// "a, b and c".
fn and_list(items: &[&str]) -> String {
    match items.split_last() {
        Some((last, rest)) if !rest.is_empty() => format!("{} and {}", rest.join(", "), last),
        Some((last, _)) => last.to_string(),
        None => String::new(),
    }
}

/// plan_config(project, plan, dry_run, force): (the crew.json the plan asks
/// for, notes). A copy of the current one with the plan's changes; keys the
/// plan doesn't know are kept. Err for a bad plan, before anything changes:
/// a model the plan changes that its agent doesn't seem to know, too,
/// unless `force`.
pub fn plan_config(
    project: &Project,
    plan: &Map<String, Value>,
    dry_run: bool,
    force: bool,
) -> Result<(Value, Vec<String>)> {
    let mut cfg = project.config.clone();
    let mut old: Map<String, Value> = Map::new();
    for m in project.members() {
        old.insert(crate::agents::name_of(m).to_string(), m.clone());
    }
    let specs = match plan.get("crew") {
        Some(Value::Array(specs)) => specs.as_slice(),
        _ => &[],
    };
    let (mut crew, mut seen, mut dropped) = (Vec::new(), Vec::new(), Vec::new());
    for spec in specs {
        let Value::Object(spec) = spec else {
            return Err(shape_error());
        };
        let Some(Value::String(name)) = spec.get("name") else {
            return Err(shape_error());
        };
        if name.is_empty()
            || !crate::project::name_ok(name)
            || crate::project::RESERVED_NAMES.contains(&name.as_str())
        {
            return Err(crew_err!(
                "plan: bad member name {} (a-z, 0-9, - and _; not {})",
                crate::pyrepr::str_repr(name),
                crate::project::RESERVED_NAMES.join(", ")
            ));
        }
        if seen.contains(name) {
            return Err(crew_err!("plan: {} appears twice", name));
        }
        seen.push(name.clone());
        let mut unknown: Vec<&str> = spec
            .keys()
            .map(String::as_str)
            .filter(|k| *k != "name" && !PLAN_MEMBER_KEYS.contains(k))
            .collect();
        unknown.sort_unstable();
        if !unknown.is_empty() {
            return Err(crew_err!(
                "plan: {} has unknown key(s) {} (it takes {})",
                name,
                unknown.join(", "),
                PLAN_MEMBER_KEYS.join(", ")
            ));
        }
        let mut member = match old.get(name) {
            Some(Value::Object(m)) => m.clone(),
            _ => match json!({"name": name, "agent": "claude", "role": ""}) {
                Value::Object(m) => m,
                _ => Map::new(),
            },
        };
        for key in PLAN_MEMBER_KEYS {
            let Some(value) = spec.get(key) else {
                continue;
            };
            let empty = value.is_null()
                || value.as_str() == Some("")
                || value.as_array().is_some_and(Vec::is_empty);
            if key == "role" {
                let role = match value {
                    Value::Null => String::new(),
                    Value::String(r) => r.clone(),
                    _ => return Err(crew_err!("plan: {}'s role must be a string", name)),
                };
                member.insert("role".into(), Value::String(role));
            } else if empty {
                member.shift_remove(key);
            } else if key == "args"
                && !value
                    .as_array()
                    .is_some_and(|a| a.iter().all(Value::is_string))
            {
                return Err(crew_err!("plan: {}'s args must be a list of strings", name));
            } else if key != "args" && !value.is_string() {
                return Err(crew_err!("plan: {}'s {} must be a string", name, key));
            } else {
                member.insert(key.into(), value.clone());
            }
        }
        member
            .entry("agent")
            .or_insert_with(|| Value::String("claude".into()));
        let new_agent = spec
            .get("agent")
            .and_then(Value::as_str)
            .filter(|a| !a.is_empty());
        if let (Some(was), Some(agent)) = (old.get(name), new_agent) {
            if was.get("agent").and_then(Value::as_str) != Some(agent) {
                // Another agent: the old one's effort, model and args (those
                // the plan doesn't give again) mean nothing to a plain shell.
                let shell = crate::agents::known_preset(project, agent)
                    .is_some_and(|p| !crate::agents::present(&p, "start"));
                if shell {
                    let gone: Vec<&str> = ["effort", "model", "args"]
                        .into_iter()
                        .filter(|k| {
                            !spec.contains_key(*k)
                                && member.shift_remove(*k).is_some_and(|v| !v.is_null())
                        })
                        .collect();
                    if !gone.is_empty() {
                        let verb = if dry_run {
                            "will be"
                        } else if gone.len() == 1 {
                            "was"
                        } else {
                            "were"
                        };
                        dropped.push(format!(
                            "{} is a plain shell pane now: its {} {} dropped",
                            name,
                            and_list(&gone),
                            verb
                        ));
                    }
                }
            }
        }
        crew.push(Value::Object(member));
    }
    if let Some(c) = cfg.as_object_mut() {
        c.insert("crew".into(), Value::Array(crew));
    }
    for section in ["defaults", "leader"] {
        let Some(given) = plan.get(section) else {
            continue;
        };
        let Value::Object(given) = given else {
            return Err(crew_err!(
                "plan: {} must be an object",
                crate::pyrepr::str_repr(section)
            ));
        };
        let mut unknown: Vec<&str> = given
            .keys()
            .map(String::as_str)
            .filter(|k| !SETTINGS.contains(k))
            .collect();
        unknown.sort_unstable();
        if !unknown.is_empty() {
            return Err(crew_err!(
                "plan: {} takes {}, not {}",
                section,
                SETTINGS.join(", "),
                unknown.join(", ")
            ));
        }
        let Some(c) = cfg.as_object_mut() else {
            continue;
        };
        let target = c.entry(section).or_insert_with(|| json!({}));
        if let Some(target) = target.as_object_mut() {
            for (key, value) in given {
                let empty = value.is_null()
                    || value.as_str() == Some("")
                    || value.as_object().is_some_and(Map::is_empty);
                if empty {
                    target.shift_remove(key);
                } else {
                    target.insert(key.clone(), value.clone());
                }
            }
        }
        if section == "defaults"
            && c.get(section)
                .and_then(Value::as_object)
                .is_some_and(Map::is_empty)
        {
            c.shift_remove("defaults");
        }
    }
    let mut cfg = crate::project::validate_config(cfg, &project.config_path)?;
    let new = with_config(project, &mut cfg);
    let mut notes = dropped;
    let mut everyone = vec![crate::agents::leader_cfg(&new)];
    everyone.extend(new.members().iter().cloned());
    // Only models the plan changes are checked: one already in crew.json
    // was taken before.
    let model_of = |m: &Value| {
        (
            crate::agents::agent_of(m).to_string(),
            crate::agents::member_setting(project, m, "model").map(|(v, _)| v),
        )
    };
    let mut had: Vec<(String, (String, Option<String>))> = vec![(
        "leader".to_string(),
        model_of(&crate::agents::leader_cfg(project)),
    )];
    for m in project.members() {
        had.push((crate::agents::name_of(m).to_string(), model_of(m)));
    }
    for (i, m) in everyone.iter().enumerate() {
        let name = if i == 0 {
            "leader"
        } else {
            crate::agents::name_of(m)
        };
        let now = (
            crate::agents::agent_of(m).to_string(),
            crate::agents::member_setting(&new, m, "model").map(|(v, _)| v),
        );
        let before = had.iter().find(|(n, _)| n == name).map(|(_, v)| v);
        if let (Some(model), false) = (&now.1, before == Some(&now)) {
            crate::agents::check_model(&now.0, model, force)
                .map_err(|e| crew_err!("plan: {}: {}", name, e))?;
        }
    }
    for m in &everyone {
        let agent = crate::agents::agent_of(m);
        crate::agents::preset(&new, agent)?; // an agent nobody defined
        for key in SETTINGS {
            if let Some(value) = m.get(key).filter(|v| truthy(v)) {
                let value = py_str(Some(value));
                if let Some(note) = crate::agents::check_setting(&new, agent, key, &value)? {
                    notes.push(format!("{}: {}", crate::agents::name_of(m), note));
                }
            }
        }
        // Only for an agent that takes an effort (not OpenCode, not a shell).
        let takes = crate::agents::known_preset(&new, agent).is_some_and(|p| {
            crate::agents::present(&p, "start") && crate::agents::setting_supported(&p, "effort")
        });
        if let Some((effort, _)) =
            crate::agents::member_setting(&new, m, "effort").filter(|_| takes)
        {
            if COSTLY_EFFORTS.contains(&effort.as_str()) {
                notes.push(format!(
                    "{} runs at effort {}, the costliest; keep it only if asked",
                    crate::agents::name_of(m),
                    effort
                ));
            }
        }
    }
    let effort = cfg
        .get("defaults")
        .and_then(|d| d.get("effort"))
        .filter(|e| truthy(e))
        .map(|e| py_str(Some(e)));
    if let Some(effort) = effort {
        for m in new.members() {
            if m.get("effort").is_some_and(truthy) {
                continue;
            }
            let levels: Vec<String> = crate::agents::known_preset(&new, crate::agents::agent_of(m))
                .map(|p| {
                    crate::agents::effort_levels(&p)
                        .iter()
                        .map(|l| l.to_string())
                        .collect()
                })
                .unwrap_or_default();
            if !levels.is_empty() && !levels.contains(&effort) {
                notes.push(format!(
                    "{}: {} doesn't take the default effort {}; it starts without it",
                    crate::agents::name_of(m),
                    crate::agents::agent_of(m),
                    crate::pyrepr::str_repr(&effort)
                ));
            }
        }
    }
    Ok((cfg, notes))
}

/// launch_view(project, member): what a member's start command depends on,
/// with the crew's defaults applied; a change in any of it needs a restart.
fn launch_view(project: &Project, member: &Value) -> Result<Vec<(&'static str, Value)>> {
    let preset = crate::agents::preset(project, crate::agents::agent_of(member))?;
    let agent = member.get("agent").cloned().unwrap_or(Value::Null);
    let cwd = Value::String(crate::agents::member_cwd(project, member));
    if !crate::agents::present(&preset, "start") {
        // A plain shell pane: no agent to pass an effort, model or args to.
        return Ok(vec![
            ("agent", agent),
            ("effort", Value::Null),
            ("model", Value::Null),
            ("cwd", cwd),
            ("args", json!([])),
        ]);
    }
    let args = member
        .get("args")
        .filter(|a| truthy(a))
        .cloned()
        .unwrap_or_else(|| json!([]));
    let mut view = vec![("agent", agent), ("cwd", cwd), ("args", args)];
    for key in SETTINGS {
        // A setting the agent doesn't take changes nothing it starts with.
        let value = if crate::agents::setting_supported(&preset, key) {
            crate::agents::member_setting(project, member, key)
                .map_or(Value::Null, |(v, _)| Value::String(v))
        } else {
            Value::Null
        };
        view.push((key, value));
    }
    Ok(view)
}

fn view_get<'a>(view: &'a [(&'static str, Value)], key: &str) -> &'a Value {
    view.iter()
        .find(|(k, _)| *k == key)
        .map_or(&Value::Null, |(_, v)| v)
}

/// setting_text(value, source, where).
fn setting_text(value: &str, source: &str, place: Option<&str>) -> String {
    if value.is_empty() {
        return "-".into();
    }
    if source == "user default" {
        return format!("{} (from {})", value, place.unwrap_or("None"));
    }
    format!("{} ({})", value, source)
}

/// shown_setting(project, member, key, value): a setting for the diff: the
/// value, or what the agent runs with instead when the crew sets none.
fn shown_setting(project: &Project, member: &Value, key: &str, value: &Value) -> Value {
    if truthy(value) || !SETTINGS.contains(&key) {
        return value.clone();
    }
    match crate::agents::effective_setting(project, member, key) {
        (Some(v), source, place) if !v.is_empty() => {
            Value::String(setting_text(&v, source, place.as_deref()))
        }
        _ => Value::Null,
    }
}

fn effective_pair(project: &Project, member: &Value, key: &str) -> Value {
    let (value, source, _) = crate::agents::effective_setting(project, member, key);
    json!([value, source])
}

fn by_name(members: &[Value]) -> Map<String, Value> {
    let mut found = Map::new();
    for m in members {
        found.insert(crate::agents::name_of(m).to_string(), m.clone());
    }
    found
}

/// recrew_diff(project, cfg): how the plan's crew.json differs from the
/// current one, as the Python's dict: added, removed, changed, role, same,
/// leader.
pub fn recrew_diff(project: &Project, cfg: &mut Value) -> Result<Value> {
    let new = with_config(project, cfg);
    let old_members = by_name(project.members());
    let new_members = by_name(new.members());
    let (mut added, mut changed, mut roles, mut same) = (vec![], vec![], vec![], vec![]);
    for (name, m) in &new_members {
        let Some(was) = old_members.get(name) else {
            added.push(json!({
                "name": name,
                "agent": m.get("agent").cloned().unwrap_or(Value::Null),
                "role": m.get("role").cloned().unwrap_or_else(|| json!("")),
                "effort": effective_pair(&new, m, "effort"),
                "model": effective_pair(&new, m, "model"),
            }));
            continue;
        };
        let (before, after) = (launch_view(project, was)?, launch_view(&new, m)?);
        let mut fields = Map::new();
        for (k, b) in &before {
            let a = view_get(&after, k);
            if b != a {
                fields.insert(
                    k.to_string(),
                    json!([
                        shown_setting(project, was, k, b),
                        shown_setting(&new, m, k, a)
                    ]),
                );
            }
        }
        let role_of = |m: &Value| {
            m.get("role")
                .filter(|r| truthy(r))
                .cloned()
                .unwrap_or(json!(""))
        };
        let (old_role, new_role) = (role_of(was), role_of(m));
        let mut entry = Map::new();
        entry.insert("name".into(), json!(name));
        if old_role != new_role {
            entry.insert("role".into(), json!([old_role, new_role]));
        }
        if !fields.is_empty() {
            // Another agent's session can't be resumed, nor one begun in
            // another folder (Claude Code keeps them per folder).
            let fresh = fields.contains_key("agent") || fields.contains_key("cwd");
            let cd = if fields.contains_key("cwd") {
                view_get(&after, "cwd").clone()
            } else {
                Value::Null
            };
            entry.insert("fields".into(), Value::Object(fields));
            entry.insert("fresh".into(), json!(fresh));
            entry.insert("cd".into(), cd);
            changed.push(Value::Object(entry));
        } else if entry.contains_key("role") {
            roles.push(Value::Object(entry));
        } else {
            same.push(json!(name));
        }
    }
    let removed: Vec<Value> = old_members
        .keys()
        .filter(|n| !new_members.contains_key(*n))
        .map(|n| json!(n))
        .collect();
    let (old_lead, new_lead) = (
        crate::agents::leader_cfg(project),
        crate::agents::leader_cfg(&new),
    );
    let (before, after) = (
        launch_view(project, &old_lead)?,
        launch_view(&new, &new_lead)?,
    );
    let mut leader = Map::new();
    for k in SETTINGS {
        let (b, a) = (view_get(&before, k), view_get(&after, k));
        if b != a {
            leader.insert(
                k.to_string(),
                json!([
                    shown_setting(project, &old_lead, k, b),
                    shown_setting(&new, &new_lead, k, a)
                ]),
            );
        }
    }
    Ok(
        json!({"added": added, "removed": removed, "changed": changed, "role": roles,
              "same": same, "leader": leader}),
    )
}

/// recrew_pending_label(project, name, action): how a pending re-crew
/// action reads: a restart of a member that is a plain shell pane now only
/// stops its old agent.
pub fn recrew_pending_label(project: &Project, name: &str, action: &Value) -> Result<String> {
    if action.as_str() == Some("restart")
        && project.member(name).is_some()
        && is_plain_shell(project, name)?
    {
        return Ok("agent stop".into());
    }
    Ok(py_str(Some(action)))
}

/// A field's value in the diff's text: "-" for none, args as shell words
/// (JSON when crew.json holds ones that aren't strings).
fn field_text(v: &Value) -> String {
    match v {
        _ if !truthy(v) => "-".into(),
        Value::Array(items) => match items.iter().map(Value::as_str).collect::<Option<Vec<_>>>() {
            Some(words) => {
                let words: Vec<String> = words.iter().map(|w| w.to_string()).collect();
                shell_join(&words)
            }
            None => crate::jsonfmt::dumps(v, crate::jsonfmt::Shape::CompactAscii, false),
        },
        _ => py_str(Some(v)),
    }
}

fn str_field<'a>(v: &'a Value, key: &str) -> &'a str {
    v.get(key).and_then(Value::as_str).unwrap_or("")
}

fn list<'a>(v: &'a Value, key: &str) -> &'a [Value] {
    v.get(key)
        .and_then(Value::as_array)
        .map_or(&[], Vec::as_slice)
}

/// The text for a member that becomes a plain shell pane, by its state.
fn stop_text(state: &str) -> String {
    match state {
        "shell" => "its agent has exited already".into(),
        "missing" => "no pane".into(),
        "unknown" => "what runs there reports no state: stop it yourself".into(),
        s if READY_STATES.contains(&s) => "its agent stops now".into(),
        s => format!("its agent stops once idle (now {})", s),
    }
}

/// recrew_lines(project, diff, states, notes, dry_run): the plan's effect,
/// as text (project: with the plan's crew.json).
pub fn recrew_lines(
    project: &Project,
    diff: &Value,
    states: &Map<String, Value>,
    notes: &[String],
    dry_run: bool,
) -> Result<Vec<String>> {
    use crate::agents::padded;
    use crate::pyrepr::short;
    let show = |pair: &Value| {
        let (v, source) = (pair.get(0).cloned().unwrap_or_default(), pair.get(1));
        if truthy(&v) {
            format!("{} ({})", py_str(Some(&v)), py_str(source))
        } else {
            format!("- ({})", py_str(source))
        }
    };
    let state_of = |name: &str| {
        states
            .get(name)
            .map_or_else(|| "unknown".to_string(), |s| py_str(Some(s)))
    };
    let or_none = |v: Option<&Value>| match v.filter(|v| truthy(v)) {
        Some(v) => py_str(Some(v)),
        None => "(none)".to_string(),
    };
    let mut lines = Vec::new();
    for a in list(diff, "added") {
        lines.push(format!(
            "  + {} {} effort {}, model {}; opens as `up` would. Role: {}",
            padded(str_field(a, "name"), 12),
            padded(&py_str(a.get("agent")), 9),
            show(a.get("effort").unwrap_or(&Value::Null)),
            show(a.get("model").unwrap_or(&Value::Null)),
            short(&or_none(a.get("role")), 60)
        ));
    }
    for name in list(diff, "removed") {
        let name = py_str(Some(name));
        let state = state_of(&name);
        let pane = if state == "missing" {
            "isn't open".to_string()
        } else {
            format!("closes with --close when idle (now {})", state)
        };
        lines.push(format!(
            "  - {} removed; its pane {}",
            padded(&name, 12),
            pane
        ));
    }
    for ch in list(diff, "changed") {
        let name = str_field(ch, "name");
        let state = state_of(name);
        let empty = Map::new();
        let fields = ch
            .get("fields")
            .and_then(Value::as_object)
            .unwrap_or(&empty);
        let pair = |v: &Value, i: usize| v.get(i).cloned().unwrap_or_default();
        let mut parts: Vec<String> = fields
            .iter()
            .filter(|(k, _)| k.as_str() != "cwd")
            .map(|(k, v)| {
                format!(
                    "{} {} -> {}",
                    k,
                    field_text(&pair(v, 0)),
                    field_text(&pair(v, 1))
                )
            })
            .collect();
        if let Some(cwd) = fields.get("cwd") {
            let t = |v: Value| crate::agents::tilde(&py_str(Some(&v)));
            parts.push(format!("cwd {} -> {}", t(pair(cwd, 0)), t(pair(cwd, 1))));
        }
        if ch.get("role").is_some() {
            parts.push("role changed".into());
        }
        let parts = parts.join("; ");
        if fields.len() == 1 && fields.contains_key("cwd") && is_plain_shell(project, name)? {
            lines.push(format!(
                "  ~ {} {}; a plain shell pane: opens there next time, nothing typed",
                padded(name, 12),
                parts
            ));
            continue;
        }
        let new_agent = fields.get("agent").map(|v| pair(v, 1));
        let new_shell = new_agent
            .as_ref()
            .and_then(Value::as_str)
            .filter(|a| !a.is_empty())
            .and_then(|a| crate::agents::known_preset(project, a))
            .is_some_and(|p| !crate::agents::present(&p, "start"));
        if new_shell {
            // An agent member made a plain shell pane: its agent stops.
            lines.push(format!(
                "  ~ {} {}; {}, then it stays a plain shell (nothing typed)",
                padded(name, 12),
                parts,
                stop_text(&state)
            ));
            continue;
        }
        let when = if state == "missing" {
            "no pane: starts with these when it opens".to_string()
        } else if READY_STATES.contains(&state.as_str()) {
            "restart now".to_string()
        } else {
            format!("restart pending (now {})", state)
        };
        let session = if ch.get("fresh").is_some_and(truthy) {
            ", new session"
        } else {
            ", session resumed"
        };
        lines.push(format!(
            "  ~ {} {}; {}{}",
            padded(name, 12),
            parts,
            when,
            session
        ));
    }
    for ch in list(diff, "role") {
        let name = str_field(ch, "name");
        let role = |i: usize| short(&or_none(ch.get("role").and_then(|r| r.get(i))), 40);
        let how = if is_plain_shell(project, name)? {
            "a plain shell pane: no message"
        } else {
            "told in one message, no restart"
        };
        lines.push(format!(
            "  r {} role: {} -> {}; {}",
            padded(name, 12),
            role(0),
            role(1),
            how
        ));
    }
    for name in list(diff, "same") {
        lines.push(format!("  = {} unchanged", padded(&py_str(Some(name)), 12)));
    }
    if let Some(Value::Object(leader)) = diff.get("leader") {
        for (key, pair) in leader {
            let side = |i: usize| match pair.get(i).filter(|v| truthy(v)) {
                Some(v) => py_str(Some(v)),
                None => "-".into(),
            };
            lines.push(format!(
                "  leader {} {} -> {}: applies when the leader restarts (re-crew doesn't \
                 restart it)",
                key,
                side(0),
                side(1)
            ));
        }
    }
    if lines.is_empty() {
        lines.push("  (no members)".into());
    }
    let head = format!(
        "re-crew {}{}:",
        project.name,
        if dry_run {
            " (dry run; nothing changed)"
        } else {
            ""
        }
    );
    let mut all = vec![head];
    all.extend(lines);
    all.extend(notes.iter().map(|n| format!("  note: {}", n)));
    Ok(all)
}

/// recrew_state(), or "unknown" when Rex is out of reach.
pub fn state_or_unknown(
    rex: Option<&Rex>,
    world: Option<&World>,
    project: &mut Project,
    name: &str,
) -> Result<String> {
    match (rex, world) {
        (Some(rex), Some(world)) => recrew_state(rex, world, project, name),
        _ => Ok("unknown".into()),
    }
}

/// What apply_recrew() did; `tell` is sent once the lock is released.
#[derive(Default)]
pub struct Applied {
    pub restarted: Vec<Value>,
    pub stopped: Vec<String>,
    pub exited: Vec<String>,
    pub pending: Vec<Value>,
    pub opened: Vec<String>,
    pub started: Vec<String>,
    pub tell: Vec<Tell>,
    pub closed: Vec<String>,
    pub left_open: Vec<Value>,
    pub orphaned: Vec<Value>,
    pub notes: Vec<String>,
}

/// f(state[key]), state[key] made an object first when it isn't one
/// (setdefault).
fn with_obj<T>(
    project: &mut Project,
    key: &str,
    f: impl FnOnce(&mut Map<String, Value>) -> T,
) -> T {
    let entry = project
        .state
        .entry(key)
        .or_insert_with(|| Value::Object(Map::new()));
    if !entry.is_object() {
        *entry = Value::Object(Map::new());
    }
    let mut none = Map::new(); // not reached: it is an object now
    f(entry.as_object_mut().unwrap_or(&mut none))
}

fn drop_slot(project: &mut Project, name: &str) {
    if let Some(Value::Object(crew)) = project.state.get_mut("crew") {
        crew.shift_remove(name);
    }
}

fn pend_get(project: &Project, name: &str) -> Map<String, Value> {
    project
        .state
        .get("recrew_pending")
        .and_then(|p| p.get(name))
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default()
}

/// `a or b` for JSON values.
fn or_value(a: Option<&Value>, b: Option<&Value>) -> Value {
    match a.filter(|v| truthy(v)) {
        Some(a) => a.clone(),
        None => b.cloned().unwrap_or(Value::Null),
    }
}

/// OLD_AGENT_UNKNOWN.
fn old_agent_unknown(name: &str) -> String {
    format!(
        "{} is a plain shell pane now, but what runs in it reports no state: stop it yourself \
         (re-crew types nothing there); the pane then stays a plain shell",
        name
    )
}

/// apply_recrew(rex, project, world, cfg, diff, close): write the plan's
/// crew.json and bring the running crew in line, under the project's lock
/// (rex None when Rex is out of reach: only the config changes).
pub fn apply_recrew(
    rex: Option<&Rex>,
    project: &mut Project,
    world: Option<&mut World>,
    mut cfg: Value,
    diff: &Value,
    close: bool,
) -> Result<Applied> {
    let mut res = Applied::default();
    project.read_as = crate::project::read_member_fields(&mut cfg, &project.state);
    project.config = cfg;
    project.save_config()?; // written whole and renamed into place
    with_obj(project, "recrew_pending", |_| ());
    // Who left, so their last reports still reach the leader.
    let names = |key: &str| -> Vec<String> {
        list(diff, key)
            .iter()
            .map(|v| match v {
                Value::String(s) => s.clone(),
                _ => str_field(v, "name").to_string(),
            })
            .collect()
    };
    let (removed, added) = (names("removed"), names("added"));
    let now = crate::timefmt::now_iso();
    let cutoff = crate::timefmt::wall() - RECREW_REMOVED_KEEP;
    let none_left = with_obj(project, "recrew_removed", |gone| {
        for name in &removed {
            gone.insert(name.clone(), json!(now));
        }
        for name in &added {
            gone.shift_remove(name);
        }
        let old: Vec<String> = gone
            .iter()
            .filter(|(_, at)| {
                at.as_str()
                    .and_then(crate::mailbox::iso_time)
                    .unwrap_or(0.0)
                    < cutoff
            })
            .map(|(n, _)| n.clone())
            .collect();
        for name in old {
            gone.shift_remove(&name);
        }
        gone.is_empty()
    });
    if none_left {
        project.state.shift_remove("recrew_removed");
    }
    // Removed members.
    let mut entries = crate::cmd::log::read_log(project)?;
    let mut held = false;
    for name in &removed {
        for e in entries.iter_mut() {
            if e.get("to").and_then(Value::as_str) == Some(name)
                && e.get("status").and_then(Value::as_str) == Some("pending")
            {
                e.insert("status".into(), json!("orphaned"));
                e.insert(
                    "reason".into(),
                    json!(format!("{} left the crew (re-crew); not delivered", name)),
                );
                held = true;
                let text = e.get("text").and_then(Value::as_str).unwrap_or("");
                res.orphaned.push(json!({
                    "to": name,
                    "id": e.get("id").cloned().unwrap_or(Value::Null),
                    "from": e.get("from").cloned().unwrap_or(Value::Null),
                    "text": crate::pyrepr::short(text, 80),
                }));
            }
        }
        let state = state_or_unknown(rex, world.as_deref(), project, name)?;
        let block = project
            .slot(name)
            .and_then(|s| s.get("block_id"))
            .cloned()
            .unwrap_or(Value::Null);
        with_obj(project, "recrew_pending", |p| p.shift_remove(name));
        let Some(rex) = rex.filter(|_| state != "missing") else {
            drop_slot(project, name);
            continue;
        };
        if !close {
            drop_slot(project, name);
            res.left_open.push(json!({"name": name, "block_id": block,
                                      "why": "without --close the pane stays"}));
            continue;
        }
        if READY_STATES.contains(&state.as_str()) {
            match rex.close_block(block.as_str().unwrap_or(""))? {
                Some(err) => res
                    .left_open
                    .push(json!({"name": name, "block_id": block, "why": err})),
                None => res.closed.push(name.clone()),
            }
            drop_slot(project, name);
        } else {
            // Kept under its name until it can close; it isn't in crew.json.
            let entry = json!({"action": "close", "since": crate::timefmt::now_iso(),
                               "block_id": block});
            with_obj(project, "recrew_pending", |p| p.insert(name.clone(), entry));
            res.pending
                .push(json!({"name": name, "action": "close", "state": state}));
        }
    }
    if held {
        crate::msglog::rewrite_log(project, &entries)?;
    }
    let changed = list(diff, "changed").to_vec();
    for ch in &changed {
        if ch.get("fresh").is_some_and(truthy) {
            // Another agent's or folder's session can't be resumed: whatever
            // starts this member next (re-crew, `up`) starts a new one.
            if let Some(slot) = slot_mut(project, str_field(ch, "name")) {
                slot.shift_remove("session");
                slot.shift_remove("started_at");
            }
        }
    }
    let (Some(rex), Some(world)) = (rex, world) else {
        for ch in &changed {
            let name = str_field(ch, "name");
            let old = pend_get(project, name);
            let entry = json!({
                "action": "restart",
                "since": or_value(old.get("since"), Some(&json!(crate::timefmt::now_iso()))),
                "fresh": flag(&old, "fresh") || ch.get("fresh").is_some_and(truthy),
                "cd": or_value(ch.get("cd"), old.get("cd")),
            });
            with_obj(project, "recrew_pending", |p| {
                p.insert(name.to_string(), entry)
            });
        }
        res.notes.push(
            "Rex is out of reach: crew.json is written; changed members restart with `rex-crew \
             recrew --apply-pending`, new ones open with `rex-crew up` or `open`"
                .into(),
        );
        for ch in &changed {
            res.pending
                .push(json!({"name": str_field(ch, "name"), "action": "restart",
                                    "state": "unknown"}));
        }
        return Ok(res);
    };
    // New members open as `up` opens them, in the project's tab.
    if !added.is_empty() {
        match open_new_members(rex, project, world, &added)? {
            None => res.notes.push(format!(
                "the project's tab isn't open: {} open{} with `{} up` or `rex-crew open {}`",
                added.join(", "),
                if added.len() == 1 { "s" } else { "" },
                cli(project),
                project.name
            )),
            Some((opened, started, slow)) => {
                res.opened = opened;
                res.started = started;
                for name in slow {
                    res.notes.push(format!(
                        "{}'s pane opened but its shell wasn't ready; `{} up` starts it",
                        name,
                        cli(project)
                    ));
                }
            }
        }
    }
    // Changed members: now if idle, else later.
    for ch in &changed {
        let name = str_field(ch, "name").to_string();
        let old = pend_get(project, &name);
        with_obj(project, "recrew_pending", |p| p.shift_remove(&name));
        let fresh = ch.get("fresh").is_some_and(truthy) || flag(&old, "fresh");
        let cd = or_value(ch.get("cd"), old.get("cd"));
        let fields = ch.get("fields").and_then(Value::as_object);
        let cwd_only = fields.is_some_and(|f| f.len() == 1 && f.contains_key("cwd"));
        if cwd_only && is_plain_shell(project, &name)? {
            // Still a plain shell pane, in another folder: typing `cd` could
            // land in a command running there. The pane opens there next time.
            res.notes.push(format!(
                "{} is a plain shell pane: nothing is typed into it; it opens in {} next time",
                name,
                crate::agents::tilde(&py_str(Some(&cd)))
            ));
            continue;
        }
        let mut state = recrew_state(rex, world, project, &name)?;
        if state == "missing" {
            res.notes.push(format!(
                "{} has no pane; it starts with the new settings when it opens",
                name
            ));
            continue;
        }
        if READY_STATES.contains(&state.as_str()) {
            let member = project.member(&name).cloned().unwrap_or(Value::Null);
            let cd_text = cd.as_str().filter(|c| !c.is_empty()).map(str::to_string);
            match recrew_restart(rex, project, world, &member, fresh, cd_text.as_deref()) {
                Ok(argv) => {
                    if argv.is_none() && is_plain_shell(project, &name)? {
                        if state == "shell" {
                            res.exited.push(name);
                        } else {
                            res.stopped.push(name);
                        }
                        continue;
                    }
                    let command = argv.map_or_else(|| "(shell)".to_string(), |a| shell_join(&a));
                    res.restarted
                        .push(json!({"name": name, "fresh": fresh, "command": command}));
                    if ch.get("role").is_some() && !fresh {
                        tell_role(project, &name, &mut res.tell, &mut res.notes)?;
                    }
                    continue;
                }
                Err(e) => state = e.to_string(),
            }
        }
        let role = if ch.get("role").is_some() {
            json!(true)
        } else {
            old.get("role").cloned().unwrap_or(Value::Null)
        };
        let entry = json!({
            "action": "restart",
            "since": or_value(old.get("since"), Some(&json!(crate::timefmt::now_iso()))),
            "fresh": fresh,
            "cd": cd,
            "role": role,
        });
        with_obj(project, "recrew_pending", |p| p.insert(name.clone(), entry));
        res.pending
            .push(json!({"name": name, "action": "restart", "state": state}));
        if is_plain_shell(project, &name)? && state == "unknown" {
            res.notes.push(old_agent_unknown(&name));
        }
    }
    for ch in list(diff, "role") {
        tell_role(
            project,
            str_field(ch, "name"),
            &mut res.tell,
            &mut res.notes,
        )?;
    }
    if project
        .state
        .get("recrew_pending")
        .and_then(Value::as_object)
        .is_some_and(Map::is_empty)
    {
        project.state.shift_remove("recrew_pending");
    }
    Ok(res)
}

/// Opened, started, and not started (its shell wasn't ready).
type Opened = (Vec<String>, Vec<String>, Vec<String>);

/// open_new_members(rex, project, world, names): panes for new members in
/// the project's tab, their agents started, every other pane left alone
/// (unlike `up`, which starts any idle shell). None when the tab isn't open.
fn open_new_members(
    rex: &Rex,
    project: &mut Project,
    world: &mut World,
    names: &[String],
) -> Result<Option<Opened>> {
    let Some((session, window)) = crate::tabs::project_window(project, world) else {
        return Ok(None);
    };
    let mut missing = Vec::new();
    for n in names {
        project.ensure_slot(n);
        if !world.alive(slot_str(project, n, "block_id").as_deref()) {
            if let Some(m) = project.member(n) {
                missing.push(m.clone());
            }
        }
    }
    crate::layout::add_crew_panes(rex, project, world, &session, &window, &missing)?;
    crate::layout::label_panes(rex, project, world)?;
    let mut started = Vec::new();
    let mut waiting = missing.clone();
    let deadline = crate::timefmt::wall() + 10.0;
    while !waiting.is_empty() {
        let mut still = Vec::new();
        for m in waiting {
            let name = crate::agents::name_of(&m).to_string();
            let block = slot_str(project, &name, "block_id").unwrap_or_default();
            world.forget(&block);
            let proc = world.proc(Some(&block))?;
            if proc.is_some() && is_shell_process(proc.as_ref()) {
                if launch(rex, project, &m, false)?.is_some() {
                    started.push(name);
                }
                world.forget(&block);
            } else {
                still.push(m);
            }
        }
        waiting = still;
        if waiting.is_empty() || crate::timefmt::wall() >= deadline {
            break;
        }
        crate::timefmt::nap(0.5);
    }
    let claude = |n: &String| {
        project
            .member(n)
            .is_some_and(|m| crate::agents::agent_of(m) == "claude")
    };
    if started.iter().any(claude) {
        crate::layout::install_project_statusline(project)?;
    }
    let names_of = |ms: &[Value]| -> Vec<String> {
        ms.iter()
            .map(|m| crate::agents::name_of(m).to_string())
            .collect()
    };
    Ok(Some((names_of(&missing), started, names_of(&waiting))))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn done_texts() {
        let text = |action| recrew_done_text(&Done::new("dev", action));
        assert_eq!(text("restart"), "restarted dev");
        assert_eq!(text("close"), "closed dev");
        assert_eq!(text("stop"), "stopped the old agent of dev");
        assert_eq!(text("exited"), "the old agent of dev has exited");
    }
}
