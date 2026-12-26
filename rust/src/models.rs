//! What model each Claude Code pane actually runs, and what each model
//! setting started the last time an agent started with it, in one file for
//! this machine: state_home()/models.json.
//!
//! `statusline --claude` gets the running model from Claude Code on every
//! refresh and calls seen(); the file is written only when a pane's model
//! or launch changes. A setting such as "opus" (or none: "(default)")
//! resolves to whatever Claude's newest is when the agent starts, so the
//! newest start with a setting says what it gives now; a pane started
//! before that, with the same setting, runs an older model (stale).
//!
//! A model switched inside the session (Claude's /model) is the user's
//! choice: the first model a launch reports (started_id) is what judges it
//! stale, and teaches what its setting starts.
//!
//! {"running": {"PROJECT/NAME": {"id", "name", "started_id", "started_at",
//!                               "seen_at"}},
//!  "newest": {"claude": {"SETTING": {"id", "name", "started_at"}}}}

use std::fs::OpenOptions;

use serde_json::{json, Map, Value};

use crate::fsx::{makedirs_named, read_json, write_json};
use crate::paths::{join, state_home};
use crate::project::Project;
use crate::timefmt::now_iso;

/// The setting key of an agent started with no model of its own.
pub const DEFAULT_KEY: &str = "(default)";

pub fn path() -> String {
    join(&state_home(), "models.json")
}

/// The file, empty when it is missing or isn't a JSON object.
pub fn load() -> Map<String, Value> {
    match read_json(&path()) {
        Ok(Some(Value::Object(m))) => m,
        _ => Map::new(),
    }
}

fn text(v: Option<&Value>) -> &str {
    v.and_then(Value::as_str).unwrap_or("")
}

fn obj<'a>(m: &'a mut Map<String, Value>, key: &str) -> &'a mut Map<String, Value> {
    if !m.get(key).is_some_and(Value::is_object) {
        m.insert(key.to_string(), json!({}));
    }
    m.get_mut(key).and_then(Value::as_object_mut).unwrap()
}

/// The setting a pane's agent was started with, from its launch record:
/// the model, or DEFAULT_KEY; None without a record (an agent rex-crew
/// didn't start and hasn't read yet).
fn launched_setting(slot: &Map<String, Value>) -> Option<String> {
    let rec = slot.get("launched")?.as_object()?;
    Some(match text(rec.get("model")) {
        "" => DEFAULT_KEY.to_string(),
        model => model.to_string(),
    })
}

/// seen(project, name, id, display): pane `name` of `project` runs model
/// `id` (Claude's model.id; display is its display_name). Writes only what
/// changed: the pane's record, and the newest start of its setting.
pub fn seen(project: &Project, name: &str, id: &str, display: &str) -> std::io::Result<()> {
    if id.is_empty() {
        return Ok(());
    }
    let slot = project.slot(name).cloned().unwrap_or_default();
    let started = text(slot.get("started_at")).to_string();
    let key = format!("{}/{}", project.name, name);
    let same = |m: &Map<String, Value>| {
        m.get("running")
            .and_then(|r| r.get(&key))
            .is_some_and(|rec| text(rec.get("id")) == id && text(rec.get("started_at")) == started)
    };
    if same(&load()) {
        return Ok(()); // every refresh but the first after a change
    }
    let lock_path = join(&state_home(), "models.lock");
    makedirs_named(&state_home()).map_err(|e| e.err)?;
    let lock = OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(true)
        .open(&lock_path)?;
    lock.lock()?;
    let mut m = load();
    if same(&m) {
        return Ok(());
    }
    // The same launch reporting another model: switched in the session.
    let before = m
        .get("running")
        .and_then(|r| r.get(&key))
        .filter(|rec| text(rec.get("started_at")) == started)
        .map(|rec| match text(rec.get("started_id")) {
            "" => text(rec.get("id")).to_string(),
            first => first.to_string(),
        });
    let first_sight = before.is_none();
    let started_id = before.unwrap_or_else(|| id.to_string());
    let running = obj(&mut m, "running");
    running.insert(
        key,
        json!({"id": id, "name": display, "started_id": started_id, "started_at": started,
               "seen_at": now_iso()}),
    );
    prune(running, project);
    if let (true, false, Some(setting)) = (first_sight, started.is_empty(), launched_setting(&slot))
    {
        let newest = obj(obj(&mut m, "newest"), "claude");
        let later = newest
            .get(&setting)
            .is_none_or(|rec| text(rec.get("started_at")) < started.as_str());
        if later {
            newest.insert(
                setting,
                json!({"id": id, "name": display, "started_at": started}),
            );
        }
    }
    write_json(&path(), &Value::Object(m)).map_err(|e| e.err)
}

/// prune(running, project): drop the records of panes that are gone: this
/// project's members that left, and projects this machine no longer has.
fn prune(running: &mut Map<String, Value>, project: &Project) {
    let mut known: std::collections::BTreeSet<String> = match crate::project::load_registry() {
        Ok(reg) => reg.keys().cloned().collect(),
        Err(_) => return, // can't tell: keep everything
    };
    known.extend(crate::project::home_crews().into_keys());
    known.insert(project.name.clone());
    running.retain(|key, _| {
        let Some((p, name)) = key.split_once('/') else {
            return false;
        };
        if p == project.name {
            name == "leader" || project.member(name).is_some()
        } else {
            known.contains(p)
        }
    });
}

/// What a Claude Code pane runs, for its status row: {"id", "name"}, plus
/// "newest": {"id", "name"} when its setting (`setting`, as it is now; None
/// for no model) started a different model since its own start, or
/// "switched": true when the model was changed inside the session (never
/// stale then). None when the pane's model isn't known for its current
/// launch. A pane without a launch record (an adopted leader, before its
/// command line is read) is never judged stale: what it was started with
/// isn't known.
pub fn runs(
    models: &Map<String, Value>,
    project: &Project,
    name: &str,
    setting: Option<&str>,
) -> Option<Value> {
    let key = format!("{}/{}", project.name, name);
    let rec = models.get("running")?.get(&key)?.as_object()?;
    let started = project
        .slot(name)
        .map(|s| text(s.get("started_at")))
        .unwrap_or("");
    if text(rec.get("started_at")) != started {
        return None; // from an earlier launch of the pane
    }
    let id = text(rec.get("id"));
    let mut out = json!({"id": id, "name": text(rec.get("name"))});
    let first = match text(rec.get("started_id")) {
        "" => id,
        first => first,
    };
    if first != id {
        out["switched"] = json!(true);
        return Some(out);
    }
    if project.slot(name).and_then(|s| s.get("launched")).is_none() {
        return Some(out);
    }
    let setting = setting.filter(|s| !s.is_empty()).unwrap_or(DEFAULT_KEY);
    if let Some(newest) = models
        .get("newest")
        .and_then(|n| n.get("claude"))
        .and_then(|c| c.get(setting))
        .and_then(Value::as_object)
    {
        let newer = text(newest.get("id"));
        if !newer.is_empty() && newer != id {
            out["newest"] = json!({"id": newer, "name": text(newest.get("name"))});
        }
    }
    Some(out)
}

/// A model for a narrow table cell: Claude's display name, else its id
/// without "claude-".
pub fn short(model: &Value) -> String {
    match text(model.get("name")) {
        "" => {
            let id = text(model.get("id"));
            id.strip_prefix("claude-").unwrap_or(id).to_string()
        }
        name => name.to_string(),
    }
}
