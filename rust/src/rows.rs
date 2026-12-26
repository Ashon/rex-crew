//! One row per member, as `status`, the status snapshot and (later) the
//! overview and re-crew read a crew: member_rows(), row_state(), and the
//! launch record a row learns on the way (launched_record(),
//! remember_launched()), as bin/rex-crew has them.

use serde_json::{json, Map, Value};

use crate::agents::{
    agent_family, agent_of, agent_own_default, effective_setting, known_preset, leader_cfg,
    name_of, present, preset, str_list,
};
use crate::error::Result;
use crate::msglog::is_plain_shell;
use crate::project::{Project, SETTINGS};
use crate::pyrepr::{is_space, py_eq, truthy};
use crate::relay::process_command;
use crate::rex::{is_shell_process, Rex, World, TASK_RECORD_APPS};
use crate::screen::background_on_screen;

pub type Row = Map<String, Value>;

/// A launch record member_rows() read: whose, the block it was read from,
/// and the record.
pub type Learned = (String, Value, Map<String, Value>);

/// States in which an agent can be restarted or told something.
pub const QUIET_STATES: [&str; 2] = ["idle", "done"];

/// row_state(row): the one-word state `status` shows for a member row.
pub fn row_state(row: &Row) -> Value {
    if row.get("pane").and_then(Value::as_str) != Some("open") {
        return json!("-");
    }
    if !row.get("running").is_some_and(truthy) {
        return json!("stopped");
    }
    match row.get("state") {
        Some(state) if truthy(state) => state.clone(),
        _ => json!("running"),
    }
}

/// flag_value(command, flags): the value a command line gives one of flags
/// (--effort high, --effort=high, -c model_reasoning_effort="high"), or
/// None. Some("") is a flag with an empty value.
pub fn flag_value(command: &str, flags: &[&str]) -> Option<String> {
    let words: Vec<&str> = command.split(is_space).filter(|w| !w.is_empty()).collect();
    let bare = |word: &str| word.trim_matches(['\'', '"']).to_string();
    for (i, word) in words.iter().enumerate() {
        for f in flags {
            if word == f && i + 1 < words.len() {
                return Some(bare(words[i + 1]));
            }
            if let Some(value) = word.strip_prefix(f).and_then(|w| w.strip_prefix('=')) {
                return Some(bare(value));
            }
        }
    }
    None
}

/// recrew_pending_label(project, name, action): how a pending re-crew
/// action reads: a restart of a member that is a plain shell pane now only
/// stops its old agent.
pub fn recrew_pending_label(
    project: &Project,
    name: &str,
    action: Option<&Value>,
) -> Result<Value> {
    if action.and_then(Value::as_str) == Some("restart")
        && project.member(name).is_some()
        && is_plain_shell(project, name)?
    {
        return Ok(json!("agent stop"));
    }
    Ok(action.cloned().unwrap_or(Value::Null))
}

/// launched_record(project, member, slot, proc): (what a running agent was
/// started with, as {"pid", "effort", "model"}; whether that was learned
/// just now and should be saved), or (None, false) when there is no
/// command line to read.
///
/// rex-crew records it when it launches an agent (the pid is filled in at
/// the first look). An agent started otherwise, or before rex-crew
/// recorded it, is read from its command line once (one ps for all
/// settings): a setting's flag, else the agent's own default. A new pid
/// (the agent was restarted by hand) is read again.
pub fn launched_record(
    project: &Project,
    member: &Value,
    slot: Option<&Map<String, Value>>,
    proc: Option<&Value>,
) -> (Option<Map<String, Value>>, bool) {
    let pid = proc
        .and_then(|p| p.get("foreground"))
        .and_then(|fg| fg.get("pid"))
        .cloned()
        .unwrap_or(Value::Null);
    if let Some(Value::Object(rec)) = slot.and_then(|s| s.get("launched")) {
        let theirs = rec.get("pid").filter(|p| !p.is_null());
        if theirs.is_none_or(|p| py_eq(p, &pid)) {
            if theirs.is_none() && truthy(&pid) {
                let mut rec = rec.clone();
                rec.insert("pid".to_string(), pid);
                return (Some(rec), true);
            }
            return (Some(rec.clone()), false);
        }
    }
    // Rex gives a pid as a whole number; anything else has no command line.
    let command = pid
        .as_i64()
        .filter(|pid| *pid != 0)
        .map(process_command)
        .unwrap_or_default();
    if command.is_empty() {
        return (None, false);
    }
    let preset = known_preset(project, agent_of(member)).unwrap_or_default();
    let mut rec = Map::new();
    rec.insert("pid".to_string(), pid);
    for key in SETTINGS {
        let flags = str_list(preset.get(&format!("{}_flags", key)));
        if !flags.is_empty() {
            let value = flag_value(&command, &flags)
                .filter(|v| !v.is_empty())
                .or_else(|| agent_own_default(project, member, key).map(|(value, _)| value));
            rec.insert(key.to_string(), json!(value));
        }
    }
    (Some(rec), true)
}

/// remember_launched(project, learned): save the launch records
/// member_rows() learned, for panes that still hold the same block. Takes
/// the project's lock.
pub fn remember_launched(project: &mut Project, learned: Vec<Learned>) -> Result<()> {
    if learned.is_empty() {
        return Ok(());
    }
    let mut locked = project.lock()?;
    for (name, block, rec) in learned {
        locked.ensure_slot(&name);
        let same = locked
            .slot(&name)
            .and_then(|slot| slot.get("block_id"))
            .is_some_and(|theirs| py_eq(theirs, &block));
        if same {
            locked.set_slot(&name, "launched", Value::Object(rec));
        }
    }
    locked.save_state()
}

/// background_tasks(rex, block, st, agent) for a member whose state has no
/// task records: Claude Code's footer (a version that doesn't report its
/// background tasks as records shows them only there).
pub fn background_in_footer(
    rex: &Rex,
    block: &str,
    st: Option<&Map<String, Value>>,
    agent: &str,
) -> Result<u64> {
    let app = st.and_then(|st| st.get("app")).and_then(Value::as_str);
    if app.is_some_and(|app| TASK_RECORD_APPS.contains(&app)) || agent == "claude" {
        return Ok(background_on_screen(rex.screen_vt(block)?.as_deref()));
    }
    Ok(0)
}

/// member_rows(rex, project, world, learned): one row per member (leader
/// first): its pane, agent state and pending messages. learned collects
/// the launch records read on the way, for remember_launched().
pub fn member_rows(
    rex: &Rex,
    project: &Project,
    world: &World,
    mut learned: Option<&mut Vec<Learned>>,
) -> Result<Vec<Row>> {
    let log = crate::msglog::pending_log(project)?;
    let pending: Vec<&Map<String, Value>> = log
        .iter()
        .map(|(_, e)| e)
        .filter(|e| !e.get("control").is_some_and(truthy))
        .collect();
    let mut everyone = vec![leader_cfg(project)];
    everyone.extend(project.members().iter().cloned());
    let models = crate::models::load();
    let mut rows = Vec::new();
    for m in &everyone {
        let name = name_of(m);
        let agent = agent_of(m);
        let slot = project.slot(name);
        let field = |key: &str| {
            slot.and_then(|s| s.get(key))
                .cloned()
                .unwrap_or(Value::Null)
        };
        let block = field("block_id");
        let alive = world.alive(block.as_str());
        let waiting = pending
            .iter()
            .filter(|e| e.get("to").and_then(Value::as_str) == Some(name))
            .count();
        let mut row = Row::new();
        row.insert("name".into(), json!(name));
        row.insert("agent".into(), json!(agent));
        row.insert("role".into(), m.get("role").cloned().unwrap_or(json!("")));
        row.insert("block_id".into(), block.clone());
        row.insert("pane".into(), json!(if alive { "open" } else { "missing" }));
        row.insert("running".into(), json!(false));
        row.insert("state".into(), Value::Null);
        row.insert("msg".into(), Value::Null);
        row.insert("session".into(), field("session"));
        row.insert("state_reported".into(), Value::Null);
        row.insert("pending".into(), json!(waiting));
        for key in SETTINGS {
            let (value, source, place) = effective_setting(project, m, key);
            let mut setting = Map::new();
            setting.insert("value".into(), json!(value));
            setting.insert("source".into(), json!(source));
            if let Some(place) = place.filter(|p| !p.is_empty()) {
                setting.insert("from".into(), json!(place));
            }
            row.insert(key.to_string(), Value::Object(setting));
        }
        if let Some(wait) = project
            .state
            .get("recrew_pending")
            .and_then(|pend| pend.get(name))
        {
            let label = recrew_pending_label(project, name, wait.get("action"))?;
            row.insert("recrew_pending".into(), label);
        }
        let failed = crate::start::failed_model(project, name);
        if let Some(model) = &failed {
            row.insert("model_failed".into(), json!(model));
        }
        if let Some(block) = block.as_str().filter(|_| alive) {
            let proc = world.proc(Some(block))?;
            let plain = !present(&preset(project, agent)?, "start");
            let running = plain || (proc.is_some() && !is_shell_process(proc.as_ref()));
            row.insert("running".into(), json!(running));
            row.insert("shell".into(), json!(plain));
            if plain && proc.is_some() && is_shell_process(proc.as_ref()) {
                row.insert("state".into(), json!("shell"));
            }
            let st = if plain {
                None
            } else {
                rex.program_state(block, slot.and_then(|s| s.get("session")?.as_str()))?
            };
            if !plain && running {
                let reported = st.as_ref().and_then(|st| st.get("state"));
                row.insert("state_reported".into(), json!(reported.is_some_and(truthy)));
            }
            if let Some(st) = &st {
                row.insert(
                    "state".into(),
                    st.get("state").cloned().unwrap_or(Value::Null),
                );
                row.insert("msg".into(), st.get("msg").cloned().unwrap_or(Value::Null));
                if let Some(tasks) = st.get("tasks").filter(|t| truthy(t)) {
                    row.insert("background".into(), tasks.clone());
                    let list = st.get("task_list").cloned().unwrap_or(json!([]));
                    row.insert("tasks".into(), list);
                }
            }
            let quiet = st
                .as_ref()
                .and_then(|st| st.get("state"))
                .and_then(Value::as_str)
                .is_some_and(|state| QUIET_STATES.contains(&state));
            if row.get("recrew_pending").is_some_and(truthy)
                && running
                && !plain
                && !row.contains_key("background")
                && quiet
            {
                // Why an idle member's restart still waits: a version
                // without task records shows them only on screen.
                let n = background_in_footer(rex, block, st.as_ref(), agent)?;
                if n > 0 {
                    row.insert("background".into(), json!(n));
                }
            }
            if !plain && running {
                let (rec, new) = launched_record(project, m, slot, proc.as_ref());
                if let (true, Some(rec), Some(learned)) = (new, &rec, learned.as_deref_mut()) {
                    learned.push((name.to_string(), json!(block), rec.clone()));
                }
                for key in SETTINGS {
                    let Some(ran) = rec.as_ref().and_then(|rec| rec.get(key)) else {
                        continue;
                    };
                    let Some(Value::Object(setting)) = row.get_mut(key) else {
                        continue;
                    };
                    let source = setting.get("source").and_then(Value::as_str);
                    if matches!(source, Some("plain shell" | "not taken")) {
                        continue;
                    }
                    let value = setting.get("value").unwrap_or(&Value::Null);
                    // A model it couldn't start with is left out on purpose
                    // ([model failed: X] says so): no restart brings it.
                    let left_out = key == "model"
                        && value.as_str().is_some()
                        && failed.as_deref() == value.as_str();
                    if !py_eq(ran, value) && !left_out {
                        // The new one applies on restart.
                        setting.insert("running".into(), ran.clone());
                    }
                }
                // The model the pane actually runs, as its Claude Code
                // status line last said, and the newer one its setting
                // starts now.
                if agent_family(project, m) == Some("claude") {
                    if let Some(Value::Object(setting)) = row.get_mut("model") {
                        let value = setting.get("value").and_then(Value::as_str);
                        if let Some(runs) = crate::models::runs(&models, project, name, value) {
                            setting.insert("runs".into(), runs);
                        }
                    }
                }
            }
        }
        rows.push(row);
    }
    Ok(rows)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn row_state_fixture() {
        let path = format!(
            "{}/../tests/fixtures/pure/row_state.json",
            env!("CARGO_MANIFEST_DIR")
        );
        let v: Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
        let cases = v["cases"].as_array().unwrap();
        for case in cases {
            let row = case["args"][0].as_object().unwrap();
            assert_eq!(row_state(row), case["want"], "{}", case["name"]);
        }
        assert!(cases.len() >= 4);
    }

    #[test]
    fn flags_on_a_command_line() {
        let got = |command, flags: &[&str]| flag_value(command, flags);
        assert_eq!(
            got("claude --effort high", &["--effort"]),
            Some("high".into())
        );
        assert_eq!(
            got("claude --effort=high x", &["--effort"]),
            Some("high".into())
        );
        assert_eq!(
            got(
                "codex -c model_reasoning_effort=\"high\"",
                &["model_reasoning_effort"]
            ),
            Some("high".into())
        );
        assert_eq!(
            got("codex -m 'gpt-6'", &["-m", "--model", "model"]),
            Some("gpt-6".into())
        );
        assert_eq!(got("codex --model", &["-m", "--model"]), None);
        assert_eq!(got("claude --effort= x", &["--effort"]), Some("".into()));
        assert_eq!(got("claude --efforts high", &["--effort"]), None);
        assert_eq!(
            got("a\u{a0}--effort\thigh", &["--effort"]),
            Some("high".into())
        );
        // The first word that names a flag wins, whichever flag.
        assert_eq!(
            got("x --model a -m b", &["-m", "--model"]),
            Some("a".into())
        );
        assert_eq!(got("", &["--effort"]), None);
    }
}
