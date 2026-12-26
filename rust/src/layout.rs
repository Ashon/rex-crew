//! A project's tab in Rex: its layout of panes, opened or repaired, and the
//! agents started in them, as bin/rex-crew's ensure_up() does it for `up`
//! (and, with chunk D, `open`).

use std::process::{Command, Stdio};

use serde_json::{json, Map, Value};

use crate::agents::{leader_cfg, member_cwd, name_of};
use crate::claudeline::CLAUDE_STATUSLINE_MARK;
use crate::cmd::log::py_str;
use crate::crew_err;
use crate::error::Result;
use crate::fsx::{makedirs, read_json, write_json};
use crate::mail::py_float_str;
use crate::out;
use crate::paths::{dirname, join, join_all, var_set};
use crate::project::{get_str, register, Locked, Project};
use crate::pyrepr::{py_eq, short, str_repr};
use crate::relay::ensure_relay_locked;
use crate::rex::{is_shell_process, Placed, Rex, World};
use crate::sessions::sync_sessions;
use crate::start::{
    claude_statusline_setting, fill, launch, member_preset, session_values, shell_join,
};
use crate::tabs::project_window;
use crate::timefmt::now_iso;

const TERMINAL_FLAVOR: &str = "com.superlogical.terminal.shell";
const DEFAULT_LEADER_RATIO: f64 = 0.5;
/// Crew panes per column before a second column is used.
const MAX_STACK: usize = 4;
/// Where the crew status line goes, under the project's root.
const STATUSLINE_SETTINGS: &str = ".claude/settings.local.json";

/// round(x, 4): the double nearest the decimal correctly rounded to four
/// places, ties to even, as Python's round() gives it.
fn round4(x: f64) -> f64 {
    format!("{:.4}", x).parse().unwrap_or(x)
}

/// project.leader_ratio(): the leader pane's share of the tab, 0.1 to 0.9.
/// A "layout" of another shape, or a ratio that isn't a number, is the
/// default (the Python gives a traceback over a "layout" that isn't an
/// object).
pub fn leader_ratio(project: &Project) -> f64 {
    let ratio = match project.config.get("layout") {
        Some(Value::Object(layout)) => match layout.get("leader_ratio") {
            None => Some(DEFAULT_LEADER_RATIO),
            Some(Value::Number(n)) => n.as_f64(),
            Some(Value::Bool(b)) => Some(f64::from(u8::from(*b))),
            Some(Value::String(s)) => py_float_str(s),
            Some(_) => None,
        },
        _ => None,
    };
    let ratio = ratio.unwrap_or(DEFAULT_LEADER_RATIO);
    // min(0.9, max(0.1, ratio)), NaN included: max() keeps 0.1 then.
    let ratio = if ratio > 0.1 { ratio } else { 0.1 };
    if ratio < 0.9 {
        ratio
    } else {
        0.9
    }
}

fn block_node(label: &str, cwd: &str, env: Map<String, Value>) -> Value {
    json!({"block": {"flavor": TERMINAL_FLAVOR, "label": label,
                     "options": {"cwd": cwd, "env": env}}})
}

fn split_node(direction: &str, before: Value, after: Value, ratio: f64) -> Value {
    json!({"split": {"direction": direction, "ratio": round4(ratio),
                     "before": before, "after": after}})
}

/// stack(nodes): the nodes top to bottom in equal parts.
fn stack(mut nodes: Vec<Value>) -> Value {
    if nodes.len() <= 1 {
        return nodes.pop().unwrap_or(Value::Null);
    }
    let ratio = 1.0 / nodes.len() as f64;
    let rest = nodes.split_off(1);
    let first = nodes.pop().unwrap_or(Value::Null);
    split_node("vertical", first, stack(rest), ratio)
}

/// crew_area(nodes): one column of up to MAX_STACK panes, or two side by
/// side.
fn crew_area(mut nodes: Vec<Value>) -> Value {
    if nodes.len() <= MAX_STACK {
        return stack(nodes);
    }
    let right = nodes.split_off(nodes.len().div_ceil(2));
    split_node("horizontal", stack(nodes), stack(right), 0.5)
}

/// pane_env(project, name): the pane's environment: who it is, rex-crew's
/// own homes when set, and the preset's "env" filled in (an empty value is
/// left out; one that isn't a string too, where the Python gives a
/// traceback). `up --lead` starts its leader with the leader's, too.
pub fn pane_env(project: &Project, name: &str) -> Map<String, Value> {
    let mut env = Map::new();
    env.insert("REX_CREW_PROJECT".into(), json!(project.name));
    env.insert("REX_CREW_NAME".into(), json!(name));
    for var in ["REX_CREW_HOME", "REX_CREW_CONFIG_HOME"] {
        if let Some(value) = var_set(var) {
            env.insert(var.into(), json!(value));
        }
    }
    let member = if name == "leader" {
        Some(leader_cfg(project))
    } else {
        project.member(name).cloned()
    };
    if let Some(member) = member {
        let values = session_values(project, &member, None);
        let own = member_preset(project, &member).ok();
        if let Some(Value::Object(preset_env)) = own.as_ref().and_then(|p| p.get("env")) {
            for (key, value) in preset_env {
                let Some(value) = value.as_str() else {
                    continue;
                };
                let filled = fill(&[value], &values).pop().unwrap_or_default();
                if !filled.is_empty() {
                    env.insert(key.clone(), json!(filled));
                }
            }
        }
    }
    env
}

/// crew_nodes(project, members): a pane for each, refused before any pane
/// opens when one can't be started.
fn crew_nodes(project: &Project, members: &[Value]) -> Result<Vec<Value>> {
    let names: Vec<&str> = members.iter().map(name_of).collect();
    project.check_startable(&names)?;
    Ok(members
        .iter()
        .map(|m| {
            block_node(
                name_of(m),
                &member_cwd(project, m),
                pane_env(project, name_of(m)),
            )
        })
        .collect())
}

/// The panes Rex answered it made, in the layout's order.
fn block_ids(answer: &Map<String, Value>) -> Vec<Value> {
    match answer.get("block_ids") {
        Some(Value::Array(ids)) => ids.clone(),
        _ => Vec::new(),
    }
}

/// create_window(rex, project, session_id, members, focus): a new tab with
/// the leader's pane and the crew's beside it; the window's id.
fn create_window(
    rex: &Rex,
    project: &mut Project,
    session_id: &Value,
    members: &[Value],
    focus: bool,
) -> Result<Value> {
    let leader = leader_cfg(project);
    let lead_node = block_node("leader", &project.root, pane_env(project, "leader"));
    let layout = if members.is_empty() {
        lead_node
    } else {
        let crew = crew_area(crew_nodes(project, members)?);
        split_node("horizontal", lead_node, crew, leader_ratio(project))
    };
    let payload = json!({"window_label": project.name, "layout": layout, "focus": focus});
    let res = rex
        .api(
            "session.new_window",
            Some(&payload),
            session_id.as_str(),
            true,
        )?
        .unwrap_or_default();
    let blocks = block_ids(&res);
    // The Python gives a traceback (IndexError) over an answer without panes.
    let Some(lead_block) = blocks.first() else {
        return Err(crew_err!(
            "rex api call session.new_window: no panes in the answer"
        ));
    };
    let window_id = res.get("window_id").cloned().unwrap_or(Value::Null);
    project
        .state
        .insert("session_id".into(), session_id.clone());
    project.state.insert("window_id".into(), window_id.clone());
    project.set_slot("leader", "block_id", lead_block.clone());
    project.set_slot(
        "leader",
        "agent",
        leader.get("agent").cloned().unwrap_or_default(),
    );
    for (m, b) in members.iter().zip(&blocks[1..]) {
        project.set_slot(name_of(m), "block_id", b.clone());
        project.set_slot(
            name_of(m),
            "agent",
            m.get("agent").cloned().unwrap_or_default(),
        );
    }
    Ok(window_id)
}

fn slot_block(project: &Project, name: &str) -> Option<String> {
    project
        .slot(name)
        .and_then(|s| s.get("block_id"))
        .and_then(Value::as_str)
        .map(str::to_string)
}

/// add_crew_panes(rex, project, world, session_id, window_id, missing):
/// split new crew panes into the project's window.
pub fn add_crew_panes(
    rex: &Rex,
    project: &mut Project,
    world: &mut World,
    session_id: &Value,
    window_id: &Value,
    missing: &[Value],
) -> Result<()> {
    if missing.is_empty() {
        return Ok(());
    }
    let lead = slot_block(project, "leader");
    // Only panes in that window can anchor the split. A crew pane left in
    // another tab (one that wouldn't close) isn't in this session's window,
    // and splitting next to it would fail.
    let existing: Vec<String> = project
        .members()
        .iter()
        .filter_map(|m| slot_block(project, name_of(m)))
        .filter(|b| {
            world
                .blocks
                .get(b)
                .is_some_and(|p| p.window_id == *window_id)
        })
        .collect();
    let (anchor, direction, ratio, layout) = if let Some(last) = existing.last() {
        let ratio = 1.0 / (missing.len() + 1) as f64;
        (
            last.clone(),
            "vertical",
            ratio,
            stack(crew_nodes(project, missing)?),
        )
    } else if let Some(lead) = lead.filter(|b| world.alive(Some(b))) {
        let layout = crew_area(crew_nodes(project, missing)?);
        (lead, "horizontal", leader_ratio(project), layout)
    } else {
        return Err(crew_err!(
            "no pane of project {} is open to split",
            str_repr(&project.name)
        ));
    };
    let payload = json!({"anchor_id": anchor, "direction": direction, "side": "after",
                         "ratio": round4(ratio), "layout": layout});
    let res = rex
        .api(
            "session.new_split",
            Some(&payload),
            session_id.as_str(),
            true,
        )?
        .unwrap_or_default();
    let anchor_window = world
        .blocks
        .get(&anchor)
        .map_or(Value::Null, |p| p.window_id.clone());
    for (m, b) in missing.iter().zip(block_ids(&res)) {
        project.set_slot(name_of(m), "block_id", b.clone());
        project.set_slot(
            name_of(m),
            "agent",
            m.get("agent").cloned().unwrap_or_default(),
        );
        if let Some(b) = b.as_str() {
            let placed = Placed {
                session_id: session_id.clone(),
                window_id: anchor_window.clone(),
                label: json!(name_of(m)),
            };
            world.blocks.insert(b.to_string(), placed);
        }
    }
    Ok(())
}

/// The leader's config, then each member's.
fn everyone(project: &Project) -> Vec<Value> {
    let mut all = vec![leader_cfg(project)];
    all.extend(project.members().iter().cloned());
    all
}

/// heal(rex, project, world, include_leader, fresh): start the agent in
/// every project pane that only runs a shell. (name, command) of each.
fn heal(
    rex: &Rex,
    project: &mut Project,
    world: &World,
    include_leader: bool,
    fresh: bool,
) -> Result<Vec<(String, Vec<String>)>> {
    let members = if include_leader {
        everyone(project)
    } else {
        project.members().to_vec()
    };
    let mut shells = Vec::new();
    for m in members {
        let block = slot_block(project, name_of(&m));
        if world.alive(block.as_deref()) {
            let proc = world.proc(block.as_deref())?;
            if proc.is_some() && is_shell_process(proc.as_ref()) {
                shells.push(m);
            }
        }
    }
    let names: Vec<&str> = shells.iter().map(name_of).collect();
    project.check_startable(&names)?; // before any is started
    let mut started = Vec::new();
    for m in &shells {
        let block = slot_block(project, name_of(m));
        if let Some(argv) = launch(rex, project, m, fresh)? {
            started.push((name_of(m).to_string(), argv));
            if let Some(block) = block {
                world.forget(&block);
            }
        }
    }
    Ok(started)
}

/// label_panes(rex, project, world): each pane named for who is in it.
pub fn label_panes(rex: &Rex, project: &Project, world: &World) -> Result<()> {
    for m in everyone(project) {
        let name = name_of(&m);
        let Some(b) = slot_block(project, name) else {
            continue;
        };
        let Some(placed) = world.blocks.get(&b) else {
            continue;
        };
        if placed.label.as_str() != Some(name) {
            let payload = json!({"block_id": b, "label": name});
            rex.api("session.set_block_label", Some(&payload), Some(&b), false)?;
        }
    }
    Ok(())
}

/// panes_to_start(project, world, adopt_block): who ensure_up() would start
/// a pane or agent for: the leader (unless this pane is adopted as it) and
/// each member, when the tab is new or its pane is missing or only runs a
/// shell; and, when the leader moves to another tab, the members whose
/// panes it closes and opens again there.
fn panes_to_start(project: &Project, world: &World, adopt: Option<&str>) -> Result<Vec<String>> {
    let here = match adopt.filter(|b| world.alive(Some(b))) {
        Some(b) => world.blocks.get(b).map(|p| p.window_id.clone()),
        None => project_window(project, world).map(|(_, window)| window),
    };
    let runs_agent = |block: Option<&str>| -> Result<bool> {
        let proc = world.proc(block)?;
        Ok(proc.is_some() && !is_shell_process(proc.as_ref()))
    };
    let mut names = Vec::new();
    let lead = slot_block(project, "leader");
    if adopt.is_none() && (here.is_none() || !runs_agent(lead.as_deref())?) {
        names.push("leader".to_string());
    }
    for m in project.members() {
        let block = slot_block(project, name_of(m));
        let elsewhere = || {
            adopt.is_some()
                && block
                    .as_deref()
                    .and_then(|b| world.blocks.get(b))
                    .is_some_and(|p| Some(&p.window_id) != here.as_ref())
        };
        if here.is_none() || !runs_agent(block.as_deref())? || elsewhere() {
            names.push(name_of(m).to_string());
        }
    }
    Ok(names)
}

/// What ensure_up() did, for report_up().
pub struct Up {
    pub json: Map<String, Value>,
}

/// ensure_up()'s refusal to lead from a second tab: the Python's CrewError
/// with code 2.
pub struct Refused(pub String);

/// Options of ensure_up() beyond the project.
pub struct UpAsk<'a> {
    pub adopt_block: Option<&'a str>,
    /// The command that leads from here anyway, named when another tab
    /// leads (`up` and `rex-crew` alone differ: `up --lead --force`).
    pub force_command: &'a str,
    pub session_hint: Option<&'a str>,
    pub fresh: bool,
    pub focus_new: bool,
}

/// ensure_up(rex, project, world, ...): make sure the project's tab exists
/// with every pane, and agents run in them. Under the project's lock.
pub fn ensure_up(
    rex: &Rex,
    project: &mut Locked<'_>,
    world: &mut World,
    ask: &UpAsk,
) -> Result<std::result::Result<Up, Refused>> {
    register(&project.name, &project.root, &project.config_path)?;
    // The Python's project.slot() is a setdefault: panes_to_start() leaves
    // a record, empty if need be, for the leader and every member, which the
    // state keeps even when Rex makes fewer panes than asked.
    project.ensure_slot("leader");
    let names: Vec<String> = project
        .members()
        .iter()
        .map(|m| name_of(m).to_string())
        .collect();
    for name in &names {
        project.ensure_slot(name);
    }
    let start = panes_to_start(project, world, ask.adopt_block)?;
    let start: Vec<&str> = start.iter().map(String::as_str).collect();
    project.check_startable(&start)?; // before any change
    let mut created = false;
    if let Some(adopt) = ask.adopt_block {
        let current = slot_block(project, "leader").filter(|b| !b.is_empty());
        if let Some(current) = current.as_deref().filter(|c| *c != adopt) {
            if let Some(placed) = world.blocks.get(current) {
                let name = &project.name;
                return Ok(Err(Refused(format!(
                    "project {} already has a leader pane in another tab ({}); run \
                     `rex-crew open {}` to go there, or `{}` to lead from here",
                    str_repr(name),
                    py_str(Some(&placed.window_id)),
                    name,
                    ask.force_command
                ))));
            }
        }
        if current.as_deref() != Some(adopt) {
            // A new leader pane. Keep the old leader's session so `up --lead`
            // can resume it; an agent already running here reports its own.
            let mut kept = Map::new();
            if let Some(session) = project.slot("leader").and_then(|l| l.get("session")) {
                kept.insert("session".into(), session.clone());
            }
            project.state.insert("leader".into(), Value::Object(kept));
        }
        let agent = leader_cfg(project)
            .get("agent")
            .cloned()
            .unwrap_or_default();
        project.set_slot("leader", "block_id", json!(adopt));
        project.set_slot("leader", "agent", agent);
        project.set_slot("leader", "adopted", json!(true));
        if !project
            .slot("leader")
            .is_some_and(|l| l.contains_key("started_at"))
        {
            project.set_slot("leader", "started_at", json!(now_iso()));
        }
    }
    let (session_id, window_id) = match project_window(project, world) {
        Some(found) => found,
        None => {
            let session_id = open_session(rex, project, ask.session_hint)?;
            // Panes from an older tab are gone; start over.
            let crew = match project.state.get("crew") {
                Some(Value::Object(crew)) => crew
                    .iter()
                    .map(|(n, rec)| {
                        let mut kept = Map::new();
                        if let Some(session) = rec.get("session") {
                            kept.insert("session".into(), session.clone());
                        }
                        (n.clone(), Value::Object(kept))
                    })
                    .collect(),
                _ => Map::new(),
            };
            project.state.insert("crew".into(), Value::Object(crew));
            let keep = project
                .slot("leader")
                .and_then(|l| l.get("session"))
                .filter(|s| crate::pyrepr::truthy(s))
                .cloned();
            let mut lead = Map::new();
            if let Some(session) = keep {
                lead.insert("session".into(), session);
            }
            project.state.insert("leader".into(), Value::Object(lead));
            let members = project.members().to_vec();
            let window_id = create_window(rex, project, &session_id, &members, ask.focus_new)?;
            world.blocks = rex.blocks_index()?;
            created = true;
            (session_id, window_id)
        }
    };
    project
        .state
        .insert("session_id".into(), session_id.clone());
    project.state.insert("window_id".into(), window_id.clone());
    let mut moved = Vec::new();
    if ask.adopt_block.is_some() {
        // The leader now works from this tab. Crew panes left in another tab
        // would run the same sessions twice: close them, and they open again
        // here and resume their sessions.
        let mut names: Vec<String> = match project.state.get("crew") {
            Some(Value::Object(crew)) => crew.keys().cloned().collect(),
            _ => Vec::new(),
        };
        names.sort();
        for name in names {
            let Some(b) = slot_block(project, &name) else {
                continue;
            };
            let Some(placed) = world.blocks.get(&b) else {
                continue;
            };
            if placed.window_id == window_id {
                continue;
            }
            if let Some(err) = rex.close_block(&b)? {
                // It stays where it is, still this member's pane.
                out::eprint(&format!(
                    "rex-crew: couldn't move {}'s pane here: {}\n",
                    name, err
                ));
                continue;
            }
            world.blocks.remove(&b);
            world.forget(&b);
            if let Some(Value::Object(rec)) =
                project.state.get_mut("crew").and_then(|c| c.get_mut(&name))
            {
                rec.shift_remove("block_id");
            }
            moved.push(name);
        }
    }
    let missing: Vec<Value> = project
        .members()
        .iter()
        .filter(|m| !world.alive(slot_block(project, name_of(m)).as_deref()))
        .cloned()
        .collect();
    add_crew_panes(rex, project, world, &session_id, &window_id, &missing)?;
    if !created {
        let payload = json!({"window_id": window_id, "label": project.name});
        rex.api(
            "session.set_window_label",
            Some(&payload),
            session_id.as_str(),
            false,
        )?;
        label_panes(rex, project, world)?;
    }
    sync_sessions(rex, project, world)?;
    let started = heal(rex, project, world, ask.adopt_block.is_none(), ask.fresh)?;
    project.save_state()?;
    let claude = everyone(project)
        .iter()
        .any(|m| m.get("agent") == Some(&json!("claude")));
    let statusline = if claude {
        install_project_statusline(project)?
    } else {
        None
    };
    ensure_relay_locked(project, Some(&rex.bin), true)?;
    let mut json = Map::new();
    json.insert("project".into(), json!(project.name));
    json.insert("root".into(), json!(project.root));
    json.insert("session_id".into(), session_id);
    json.insert("window_id".into(), window_id);
    json.insert("created_window".into(), json!(created));
    json.insert("statusline".into(), json!(statusline));
    let added: Vec<&str> = missing.iter().map(name_of).collect();
    json.insert("added".into(), json!(added));
    json.insert("moved".into(), json!(moved));
    let started: Vec<Value> = started
        .iter()
        .map(|(name, argv)| json!({"name": name, "command": shell_join(argv)}))
        .collect();
    json.insert("started".into(), json!(started));
    Ok(Ok(Up { json }))
}

/// The Rex session a new tab goes in: the hint (this pane's, or --session),
/// else the one the state names, when Rex has it; else Rex's first; else a
/// new one.
fn open_session(rex: &Rex, project: &Project, hint: Option<&str>) -> Result<Value> {
    let hint = hint.filter(|h| !h.is_empty()).map(|h| json!(h));
    let wanted = hint.or_else(|| project.state.get("session_id").cloned());
    let known = |id: &Value| -> Result<bool> {
        Ok(rex
            .sessions()?
            .iter()
            .any(|s| s.get("session_id").is_some_and(|s| py_eq(s, id))))
    };
    if let Some(wanted) = wanted.filter(crate::pyrepr::truthy) {
        if known(&wanted)? {
            return Ok(wanted);
        }
    }
    let sessions = rex.sessions()?;
    if let Some(first) = sessions.first() {
        return Ok(first.get("session_id").cloned().unwrap_or(Value::Null));
    }
    let payload = json!({"label": project.name});
    let created = rex
        .api("session.create", Some(&payload), None, true)?
        .unwrap_or_default();
    rex.forget_sessions(); // the cached list doesn't have the new session
    Ok(created.get("session_id").cloned().unwrap_or(Value::Null))
}

/// report_up(result, as_json).
pub fn report_up(up: &Up, as_json: bool) {
    let r = &up.json;
    if as_json {
        let text = crate::jsonfmt::dumps(
            &Value::Object(r.clone()),
            crate::jsonfmt::Shape::Pretty,
            false,
        );
        out::print(&format!("{}\n", text));
        return;
    }
    let names = |key: &str| -> Vec<String> {
        match r.get(key) {
            Some(Value::Array(a)) => a.iter().map(|v| py_str(Some(v))).collect(),
            _ => Vec::new(),
        }
    };
    let where_ = match r
        .get("host")
        .and_then(Value::as_str)
        .filter(|h| !h.is_empty())
    {
        Some(host) => format!(" on {}", host),
        None => String::new(),
    };
    let created = r.get("created_window") == Some(&json!(true));
    let mut text = format!(
        "project {}{}: {} {}\n",
        py_str(r.get("project")),
        where_,
        if created { "opened new tab" } else { "tab" },
        py_str(r.get("window_id"))
    );
    let moved = names("moved");
    if !moved.is_empty() {
        text.push_str(&format!(
            "  moved here from the old tab: {}\n",
            moved.join(", ")
        ));
    }
    let added = names("added");
    if !added.is_empty() {
        text.push_str(&format!("  added panes: {}\n", added.join(", ")));
    }
    let started = match r.get("started") {
        Some(Value::Array(s)) => s.clone(),
        _ => Vec::new(),
    };
    for s in &started {
        let name = get_str(s, "name").unwrap_or_default();
        let command = get_str(s, "command").unwrap_or_default();
        text.push_str(&format!("  started {:<12} {}\n", name, short(command, 100)));
    }
    if started.is_empty() && added.is_empty() {
        text.push_str("  every pane is already running\n");
    }
    if let Some(note) = r
        .get("statusline")
        .and_then(Value::as_str)
        .filter(|n| !n.is_empty())
    {
        text.push_str(&format!("  {}\n", note));
    }
    out::print(&text);
}

/// install_project_statusline(project): show the crew status line in every
/// Claude Code session in the project, through the project's
/// .claude/settings.local.json. A note for the user, or None when nothing
/// changed.
pub fn install_project_statusline(project: &Project) -> Result<Option<String>> {
    let path = join(&project.root, STATUSLINE_SETTINGS);
    let rel = STATUSLINE_SETTINGS;
    let settings = match read_json(&path) {
        Err(_) => return Ok(Some(format!("left {} alone: it isn't valid JSON", rel))),
        Ok(None) => Map::new(),
        Ok(Some(Value::Object(settings))) => settings,
        Ok(Some(_)) => {
            return Ok(Some(format!(
                "left {} alone: it doesn't hold a JSON object",
                rel
            )))
        }
    };
    let wanted = claude_statusline_setting();
    let current = settings.get("statusLine");
    if current.is_some_and(|c| py_eq(c, &wanted)) {
        return Ok(None);
    }
    // A statusLine of another shape than an object isn't ours (the Python
    // gives a traceback over one that is true but no object).
    let ours = match current {
        Some(Value::Object(line)) => py_str(line.get("command")).contains(CLAUDE_STATUSLINE_MARK),
        _ => false,
    };
    if current.is_some_and(crate::pyrepr::truthy) && !ours {
        return Ok(Some(format!(
            "kept the statusLine already in {}, so Claude Code panes started outside \
             rex-crew won't show the crew line",
            rel
        )));
    }
    let mut settings = settings;
    settings.insert("statusLine".into(), wanted);
    write_json(&path, &Value::Object(settings))?;
    exclude_from_git(&project.root, rel);
    Ok(Some(format!("crew status line: added to {}", rel)))
}

/// exclude_from_git(root, relpath): keep a local file out of git when
/// nothing ignores it yet. Any failure leaves it be.
fn exclude_from_git(root: &str, relpath: &str) {
    let git = |args: &[&str], stdout: Stdio| {
        Command::new("git")
            .arg("-C")
            .arg(root)
            .args(args)
            .stdout(stdout)
            .stderr(Stdio::null())
            .output()
            .ok()
    };
    let Some(ignored) = git(&["check-ignore", "-q", relpath], Stdio::null()) else {
        return;
    };
    if ignored.status.code() != Some(1) {
        return; // ignored already (0), or not a git work tree (128)
    }
    let Some(out) = git(&["rev-parse", "--git-path", "info/exclude"], Stdio::piped()) else {
        return;
    };
    let Ok(text) = String::from_utf8(out.stdout) else {
        return;
    };
    let path = crate::pyrepr::strip(&text);
    if !out.status.success() || path.is_empty() {
        return;
    }
    let path = if path.starts_with('/') {
        path.to_string()
    } else {
        join_all(&[root, path])
    };
    if makedirs(std::path::Path::new(&dirname(&path))).is_err() {
        return;
    }
    let line = format!("/{}\n", relpath);
    let _ = std::fs::OpenOptions::new()
        .append(true)
        .create(true)
        .open(&path)
        .and_then(|mut f| std::io::Write::write_all(&mut f, line.as_bytes()));
}

/// focus(rex, session_id, window_id, client): show the tab in Rex, and
/// with client, switch that Rex app to it.
pub fn focus(rex: &Rex, session_id: &Value, window_id: &Value, client: Option<&str>) -> Result<()> {
    let payload = json!({"window_id": window_id});
    rex.api(
        "session.focus_window",
        Some(&payload),
        session_id.as_str(),
        false,
    )?;
    if let Some(client) = client.filter(|c| !c.is_empty()) {
        let session = format!("session_id={}", py_str(Some(session_id)));
        let window = format!("window_id={}", py_str(Some(window_id)));
        let argv = ["-C", client, "do", "session.select", &session, &window];
        rex.run(&argv, None, false)?;
    }
    Ok(())
}

/// leader_argv(project, fresh): the command that starts or resumes the
/// leader agent, recorded in state.
pub fn leader_argv(project: &mut Project, fresh: bool) -> Result<Option<Vec<String>>> {
    project.check_startable(&["leader"])?;
    let leader = leader_cfg(project);
    crate::start::agent_argv(project, &leader, fresh)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rounded_as_python_rounds() {
        // round(x, 4) in Python: correctly rounded, ties to even.
        for (x, want) in [
            (0.5, 0.5),
            (1.0 / 3.0, 0.3333),
            (1.0 / 6.0, 0.1667),
            (0.15625, 0.1562),
            (0.12345, 0.1235),
            (0.9, 0.9),
            (0.1, 0.1),
        ] {
            assert_eq!(round4(x), want, "{}", x);
        }
    }

    fn leaf(n: &str) -> Value {
        json!(n)
    }

    #[test]
    fn columns_of_four() {
        let names = |n: usize| (0..n).map(|i| leaf(&i.to_string())).collect::<Vec<_>>();
        assert_eq!(crew_area(names(1)), json!("0"));
        let two = crew_area(names(2));
        assert_eq!(two["split"]["ratio"], json!(0.5));
        assert_eq!(two["split"]["direction"], json!("vertical"));
        let four = crew_area(names(4));
        assert_eq!(four["split"]["ratio"], json!(0.25));
        assert_eq!(four["split"]["after"]["split"]["ratio"], json!(0.3333));
        let five = crew_area(names(5));
        assert_eq!(five["split"]["direction"], json!("horizontal"));
        assert_eq!(five["split"]["before"]["split"]["ratio"], json!(0.3333));
        assert_eq!(five["split"]["after"]["split"]["ratio"], json!(0.5));
    }
}
