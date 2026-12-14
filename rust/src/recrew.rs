//! What a re-crew leaves for later, done once each member can take it: the
//! restarts of members that were busy, the panes of removed members to
//! close, and the role notes that follow a restart (the Python's
//! apply_recrew_pending and its helpers). The relay applies them every
//! tick; native `recrew` adds its plan, diff and --close side here.

use serde_json::{Map, Value};

use crate::agents::{cli, known_preset};
use crate::cmd::log::py_str;
use crate::crew_err;
use crate::error::Result;
use crate::msglog::is_plain_shell;
use crate::project::Project;
use crate::rex::{is_shell_process, Rex, World};
use crate::selfstart::shlex_quote;
use crate::sessions::learn_session;
use crate::start::{background_tasks, launch, stop_agent};

/// The states in which a member can be restarted or its pane closed.
pub const READY_STATES: [&str; 4] = ["idle", "done", "shell", "missing"];

/// What was done for one pending entry: its name and the action, one of
/// "restart", "close", "stop" (now a plain shell pane, its old agent
/// stopped) or "exited" (its old agent had exited).
pub struct Done {
    pub name: String,
    pub action: &'static str,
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
    /// Not yet (why).
    Wait,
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
            return Ok(Outcome::Wait);
        }
        if rex.close_block(block)?.is_some() {
            return Ok(Outcome::Wait);
        }
        drop_slot(project);
        return Ok(Outcome::Done(Done {
            name: name.to_string(),
            action: "close",
        }));
    }
    let Some(member) = member else {
        return Ok(Outcome::Moot);
    };
    let state = recrew_state(rex, world, project, name)?;
    if state == "missing" {
        return Ok(Outcome::Moot); // it starts with its settings when its pane opens
    }
    if !READY_STATES.contains(&state.as_str()) {
        return Ok(Outcome::Wait);
    }
    let fresh = flag(p, "fresh");
    let cd = p
        .get("cd")
        .filter(|c| crate::pyrepr::truthy(c))
        .map(|c| py_str(Some(c)));
    let Ok(argv) = recrew_restart(rex, project, world, &member, fresh, cd.as_deref()) else {
        return Ok(Outcome::Wait);
    };
    if argv.is_none() && is_plain_shell(project, name)? {
        let action = if state == "shell" { "exited" } else { "stop" };
        return Ok(Outcome::Done(Done {
            name: name.to_string(),
            action,
        }));
    }
    if flag(p, "role") && !fresh {
        tell_role(project, name, tell, &mut Vec::new())?;
    }
    Ok(Outcome::Done(Done {
        name: name.to_string(),
        action: "restart",
    }))
}

/// apply_recrew_pending(rex, project, world): restart (or close) the
/// members a re-crew left for later, those now idle. Under the project's
/// lock. What was done and the messages to send once the lock is released.
/// The state is saved after each member, and one member's failure stays
/// its own: a member already restarted is never restarted again on the
/// next try.
pub fn apply_recrew_pending(
    rex: &Rex,
    project: &mut Project,
    world: &World,
) -> Result<(Vec<Done>, Vec<Tell>)> {
    // read_project_state() left out entries that aren't objects.
    let pend: Vec<(String, Map<String, Value>)> = match project.state.get("recrew_pending") {
        Some(Value::Object(pend)) => pend
            .iter()
            .filter_map(|(name, p)| Some((name.clone(), p.as_object()?.clone())))
            .collect(),
        _ => Vec::new(),
    };
    let (mut done, mut tell) = (Vec::new(), Vec::new());
    for (name, p) in pend {
        // Any failure (the Python catches every exception) only makes it wait.
        let outcome =
            recrew_pending_step(rex, project, world, &name, &p, &mut tell).unwrap_or(Outcome::Wait);
        match outcome {
            Outcome::Wait => continue,
            Outcome::Moot => {}
            Outcome::Done(d) => done.push(d),
        }
        drop_pending(project, &name);
        project.save_state()?;
    }
    if matches!(project.state.get("recrew_pending"), Some(Value::Object(p)) if p.is_empty()) {
        project.state.shift_remove("recrew_pending");
    }
    Ok((done, tell))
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn done_texts() {
        let text = |action| {
            recrew_done_text(&Done {
                name: "dev".into(),
                action,
            })
        };
        assert_eq!(text("restart"), "restarted dev");
        assert_eq!(text("close"), "closed dev");
        assert_eq!(text("stop"), "stopped the old agent of dev");
        assert_eq!(text("exited"), "the old agent of dev has exited");
    }
}
