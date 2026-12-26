//! `rex-crew overview`: every crew project and its state (tab, members
//! working/blocked/done, unread mail), attention first; with --all-hosts,
//! each host's too, asked in parallel within one shared budget, a host that
//! doesn't answer in time showing its last answer, marked stale.

use std::collections::HashMap;
use std::sync::{Arc, Condvar, Mutex};
use std::time::Instant;

use serde_json::{json, Map, Value};

use crate::args::{self, Arg, Spec, Val};
use crate::cli::Invocation;
use crate::cmd::log::py_str;
use crate::error::{CrewError, Result};
use crate::fsx::{read_json, write_json};
use crate::hosts::{
    host_action, host_projects, host_short, is_local_host, label_row, local_host_id, rex_hosts,
    LOCAL,
};
use crate::jsonfmt::{self, Shape};
use crate::mail::{read_snapshot, unread_mail_count};
use crate::out;
use crate::paths::{join, state_home};
use crate::project::{home_crews, load_project_by_name, load_registry, Project};
use crate::pyrepr::{percent_g, truthy};
use crate::rex::{find_rex, Rex, World};
use crate::rows;
use crate::tabs::project_window;
use crate::timefmt::{duration, mono, wall};

const USAGE: &str = "usage: rex-crew overview [-h] [--json] [--all-hosts] [--tasks]
                         [--budget BUDGET]";

const HELP: &str = "every crew project and its state: tab, members working/blocked/done, unread
mail (attention first)

options:
  -h, --help       show this help message and exit
  --json
  --all-hosts      also every host in `rex hosts` (a host that doesn't answer
                   in time shows its last answer, marked stale)
  --tasks          each crew's members too, and the background shells and
                   subagents each one runs
  --budget BUDGET  seconds the other hosts share (default 1.5)
";

/// Seconds the other hosts share.
const OVERVIEW_BUDGET: f64 = 1.5;
/// Seconds a host's last answer is kept to show as stale.
const OVERVIEW_KEEP: f64 = 7.0 * 86400.0;
const OVERVIEW_ORDER: [&str; 6] = ["working", "blocked", "done", "idle", "stopped", "error"];
const OVERVIEW_GROUPS: [&str; 6] = ["attention", "working", "idle", "open", "closed", "host"];

type Row = Map<String, Value>;

pub fn spec() -> Spec {
    Spec::new(USAGE, HELP)
        .arg(Arg::flag(&["--json"]))
        .arg(Arg::flag(&["--all-hosts"]))
        .arg(Arg::flag(&["--tasks"]))
        .arg(
            Arg::opt(&["--budget"])
                .seconds()
                .default(Val::Num(OVERVIEW_BUDGET)),
        )
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    let budget = args.num("budget").unwrap_or(OVERVIEW_BUDGET);
    super::ended((|| -> Result<()> {
        let (rex_bin, hosts) = if args.flag("all_hosts") {
            let rex_bin = find_rex()?;
            let hosts = rex_hosts(&rex_bin, budget);
            (Some(rex_bin), hosts)
        } else {
            (None, Vec::new())
        };
        let rows = overview_rows(
            rex_bin.as_deref(),
            &hosts,
            budget,
            args.flag("json") || args.flag("tasks"),
        )?;
        if args.flag("json") {
            let rows = Value::Array(rows.into_iter().map(with_elapsed).collect());
            out::print(&format!(
                "{}\n",
                jsonfmt::dumps(&rows, Shape::Pretty, false)
            ));
            return Ok(());
        }
        if rows.is_empty() {
            out::print("no projects yet; run `rex-crew init` in a project root\n");
            return Ok(());
        }
        let mut text = String::new();
        for r in &rows {
            let host = match r.get("host_name") {
                Some(h) if truthy(h) => py_str(Some(h)),
                _ => LOCAL.to_string(),
            };
            text += &format!(
                "{:<20} {:<14} {}\n",
                py_str(r.get("name")),
                host,
                py_str(r.get("text"))
            );
            let members = r.get("members").and_then(Value::as_array);
            if let Some(members) = members.filter(|_| args.flag("tasks")) {
                for m in members {
                    text += &format!("  {:<18} {}\n", py_str(m.get("name")), state_text(m));
                    for line in crate::tasks::lines(m.get("tasks"), "    ") {
                        text += &format!("{}\n", line);
                    }
                }
            } else if let Some(Value::Array(crew)) = r.get("crew").filter(|c| truthy(c)) {
                let names: Vec<String> = crew.iter().map(|c| py_str(Some(c))).collect();
                text += &format!("{:<20} {:<14} crew: {}\n", "", "", names.join(", "));
            }
        }
        out::print(&text);
        Ok(())
    })())
}

/// The row for --json: each task with a start time also says for how long
/// it has run ("elapsed"), as --tasks shows it: the picker has no clock maths.
fn with_elapsed(mut row: Row) -> Value {
    let members = row.get_mut("members").and_then(Value::as_array_mut);
    for m in members.into_iter().flatten() {
        let tasks = m.get_mut("tasks").and_then(Value::as_array_mut);
        for task in tasks.into_iter().flatten() {
            if let Some(ran) = crate::tasks::ran(task) {
                task["elapsed"] = json!(ran);
            }
        }
    }
    Value::Object(row)
}

/// A member's state in the tree, "-" when there is none.
fn state_text(member: &Value) -> String {
    match member.get("state").and_then(Value::as_str) {
        Some(state) if !state.is_empty() => state.to_string(),
        _ => "-".to_string(),
    }
}

/// overview_counts(states): members per state, in the order first seen
/// (running counts as working, a shell as idle, "-" and none not at all).
fn overview_counts<'a>(states: impl Iterator<Item = &'a Value>) -> Map<String, Value> {
    let mut counts = Map::new();
    for st in states {
        let Some(st) = st.as_str() else { continue };
        let key = match st {
            "running" => "working",
            "shell" => "idle",
            "-" | "" => continue,
            other => other,
        };
        let n = counts.get(key).and_then(Value::as_i64).unwrap_or(0);
        counts.insert(key.to_string(), json!(n + 1));
    }
    counts
}

/// A count as Python's int() takes it from a cleaned row: a JSON int.
fn int_of(v: Option<&Value>) -> i128 {
    match v {
        Some(Value::Number(n)) if n.is_i64() => n.as_i64().map_or(0, i128::from),
        Some(Value::Number(n)) if n.is_u64() => n.as_u64().map_or(0, i128::from),
        _ => 0,
    }
}

/// overview_finish(row): the row with "group" and "text" added (also one
/// from another host).
fn overview_finish(mut row: Row) -> Row {
    let counts = match row.get("counts") {
        Some(Value::Object(c)) => c.clone(),
        _ => Map::new(),
    };
    let count = |k: &str| int_of(counts.get(k));
    let count_of = |k: &str| int_of(row.get(k));
    let mail = count_of("mail");
    let leader = row
        .get("leader")
        .and_then(Value::as_str)
        .map(str::to_string);
    let tab = row.get("tab").cloned().unwrap_or(Value::Null);
    let (group, mut text) = if row.get("error").is_some_and(truthy) {
        ("host", py_str(row.get("error")))
    } else if row.get("plain").is_some_and(truthy) {
        // An older rex-crew there: its projects, without their state.
        let group = if tab == Value::Bool(false) {
            "closed"
        } else {
            "open"
        };
        let text = match tab {
            Value::Bool(true) => "open",
            Value::Bool(false) => "closed",
            _ => "tab unknown",
        };
        (group, text.to_string())
    } else if !truthy(&tab) {
        // No tab: closed (`rex-crew close`, a Rex restart, or never
        // opened). Unread mail waits for the user either way.
        (
            if mail != 0 { "attention" } else { "closed" },
            "closed".to_string(),
        )
    } else {
        let bad_leader = matches!(leader.as_deref(), Some("blocked") | Some("error"));
        let group = if count("blocked") != 0 || count("error") != 0 || mail != 0 || bad_leader {
            "attention"
        } else if count("working") != 0 || leader.as_deref() == Some("working") {
            "working"
        } else {
            "idle"
        };
        let mut parts: Vec<String> = OVERVIEW_ORDER
            .iter()
            .filter(|k| count(k) != 0)
            .map(|k| format!("{} {}", count(k), k))
            .collect();
        if count_of("tasks") > 0 {
            let tasks = u64::try_from(count_of("tasks")).unwrap_or(0);
            parts.push(crate::tasks::counted(tasks));
        }
        if bad_leader {
            parts.insert(0, format!("leader {}", leader.unwrap_or_default()));
        }
        let text = if parts.is_empty() {
            "open".to_string()
        } else {
            parts.join(" \u{b7} ")
        };
        (group, text)
    };
    if mail != 0 {
        text += &format!(" \u{b7} \u{2709} {}", mail);
    }
    if row.get("stale").is_some_and(truthy) {
        text += " (stale)";
    }
    row.insert("group".into(), group.into());
    row.insert("text".into(), text.into());
    row
}

/// A crew of this machine: its open tab's window, and that tab's snapshot
/// from the relay, when there is one.
struct Crew {
    project: Project,
    window: Option<Value>,
    snap: Option<Map<String, Value>>,
}

impl Crew {
    fn new(project: Project, world: Option<&World>) -> Crew {
        let window = world
            .and_then(|world| project_window(&project, world))
            .map(|(_, window)| window);
        let snap = window
            .as_ref()
            .and_then(|w| read_snapshot(&project).filter(|s| s.get("window_id") == Some(w)));
        Crew {
            project,
            window,
            snap,
        }
    }

    fn snap_members(&self) -> impl Iterator<Item = &Value> {
        let members = self.snap.as_ref().and_then(|s| s.get("members"));
        members.and_then(Value::as_array).into_iter().flatten()
    }
}

/// How many members Rex is asked about at a time.
const ASKED_AT_ONCE: usize = 8;

/// The tasks each member runs now, by crew and member, asked of Rex: the
/// snapshots have only their kinds. Each question is a rex of its own (some
/// 30 ms), so they run side by side. A member is left out when there is no
/// answer, or none about tasks.
fn live_tasks(rex: &Rex, world: &World, crews: &[Crew]) -> HashMap<(String, String), Value> {
    let mut asks = Vec::new();
    for crew in crews {
        for m in crew.snap_members() {
            // A count with no tasks is from the agent's screen: Rex has no
            // records to ask for.
            let records = m.get("tasks").and_then(Value::as_array);
            if records.is_none_or(|t| t.is_empty()) {
                continue;
            }
            let name = py_str(m.get("name"));
            let Some(slot) = crew.project.slot(&name) else {
                continue;
            };
            let text = |key: &str| slot.get(key).and_then(Value::as_str).map(str::to_string);
            if let Some(block) = text("block_id").filter(|b| world.alive(Some(b))) {
                asks.push((
                    (crew.project.name.clone(), name.clone()),
                    block,
                    text("session"),
                ));
            }
        }
    }
    let next = Mutex::new(asks.into_iter());
    let found = Mutex::new(HashMap::new());
    let ask = |rex: Rex| {
        while let Some((who, block, session)) = next.lock().ok().and_then(|mut n| n.next()) {
            let Ok(Some(st)) = rex.program_state(&block, session.as_deref()) else {
                continue;
            };
            let tasks = st.get("task_list").cloned().unwrap_or(json!([]));
            if let Ok(mut found) = found.lock() {
                found.insert(who, tasks);
            }
        }
    };
    let left = next.lock().map_or(0, |n| n.len());
    std::thread::scope(|s| {
        for _ in 0..left.min(ASKED_AT_ONCE) {
            let rex = rex.another();
            s.spawn(|| ask(rex));
        }
    });
    found.into_inner().unwrap_or_default()
}

/// project_overview(project, rex, world): one project's row (this machine).
/// live: its members' tasks in full, from live_tasks().
fn project_overview(
    crew: &Crew,
    rx: Option<(&Rex, &World)>,
    live: &HashMap<(String, String), Value>,
) -> Result<Row> {
    let (project, window) = (&crew.project, crew.window.as_ref());
    let names: Vec<Value> = project
        .members()
        .iter()
        .map(|m| m.get("name").cloned().unwrap_or(Value::Null))
        .collect();
    // A mailbox that can't be read (a folder, no permission): none unread.
    let mail = unread_mail_count(project).unwrap_or(0);
    let mut row = Map::new();
    row.insert("name".into(), project.name.clone().into());
    row.insert("root".into(), project.root.clone().into());
    row.insert("kind".into(), project.kind.word().into());
    row.insert("crew".into(), Value::Array(names));
    row.insert("tab".into(), window.is_some().into());
    row.insert("counts".into(), json!({}));
    row.insert("mail".into(), mail.into());
    row.insert("leader".into(), Value::Null);
    if let (Some(_), Some((rex, world))) = (window, rx) {
        let mut states: Map<String, Value> = Map::new();
        let mut members = Vec::new();
        let mut add = |name: String, state: Value, from: Option<&Value>, n: Option<&Value>| {
            members.push(json!({"name": name, "state": state,
                                "tasks": from.cloned().unwrap_or(json!([]))}));
            states.insert(name, state);
            n.and_then(Value::as_u64).unwrap_or(0)
        };
        let mut tasks = 0;
        match &crew.snap {
            Some(_) => {
                for m in crew.snap_members() {
                    let name = py_str(m.get("name"));
                    let state = m.get("state").cloned().unwrap_or(Value::Null);
                    match live.get(&(project.name.clone(), name.clone())) {
                        Some(live) => {
                            let n = json!(live.as_array().map_or(0, Vec::len));
                            tasks += add(name, state, Some(live), Some(&n));
                        }
                        None => tasks += add(name, state, m.get("tasks"), m.get("background")),
                    }
                }
            }
            None => {
                // No relay snapshot for this tab: ask Rex.
                for r in rows::member_rows(rex, project, world, None)? {
                    let state = rows::row_state(&r);
                    tasks += add(
                        py_str(r.get("name")),
                        state,
                        r.get("tasks"),
                        r.get("background"),
                    );
                }
            }
        }
        let leader = states.shift_remove("leader").unwrap_or(Value::Null);
        row.insert("leader".into(), leader);
        row.insert(
            "counts".into(),
            Value::Object(overview_counts(states.values())),
        );
        row.insert("tasks".into(), json!(tasks));
        row.insert("members".into(), Value::Array(members));
    }
    Ok(label_row(row, None))
}

/// local_overview_rows(): this machine's rows, by project name. A project
/// whose config is gone is left out (`projects` lists it as missing).
/// titles: with each member's tasks in full, which asks Rex about those that
/// run some.
fn local_overview_rows(titles: bool) -> Result<Vec<Row>> {
    // Rex out of reach: no tab is known to be open.
    let rex = Rex::new().ok();
    let world = rex.as_ref().and_then(|r| World::new(r).ok());
    let rx = rex.as_ref().zip(world.as_ref());
    let mut names: Vec<String> = load_registry()?.keys().cloned().collect();
    names.extend(home_crews().into_keys());
    names.sort();
    names.dedup();
    let crews: Vec<Crew> = names
        .iter()
        .filter_map(|name| load_project_by_name(name).ok())
        .map(|project| Crew::new(project, world.as_ref()))
        .collect();
    let live = match rx.filter(|_| titles) {
        Some((rex, world)) => live_tasks(rex, world, &crews),
        None => HashMap::new(),
    };
    let mut rows = Vec::new();
    for crew in &crews {
        if let Ok(row) = project_overview(crew, rx, &live) {
            rows.push(overview_finish(row));
        }
    }
    Ok(rows)
}

fn overview_cache_path() -> String {
    join(&state_home(), "overview-hosts.json")
}

/// plain_overview_rows(rows): overview rows from crew_projects rows (an
/// older rex-crew without crew_overview): open or not, no member states.
fn plain_overview_rows(rows: Vec<Row>) -> Vec<Value> {
    rows.into_iter()
        .filter(|r| r.get("config") != Some(&Value::Bool(false)))
        .map(|r| {
            let crew = match r.get("crew") {
                Some(c) if truthy(c) => c.clone(),
                _ => json!([]),
            };
            let tab = r.get("tab").map_or(Value::Null, |t| truthy(t).into());
            json!({"name": r.get("name"), "root": r.get("root"), "kind": r.get("kind"),
                   "crew": crew, "plain": true, "tab": tab,
                   "counts": {}, "mail": 0, "leader": null})
        })
        .collect()
}

fn is_int(v: &Value) -> bool {
    matches!(v, Value::Number(n) if n.is_i64() || n.is_u64())
}

/// clean_overview_row(r): a row from another host (its answer, or our cache
/// of it) with the fields overview uses, each of the right type; None for
/// one without a name. Another host's rex-crew may be older, newer, or broken.
fn clean_overview_row(r: &Value) -> Option<Row> {
    let r = r.as_object()?;
    let name = r
        .get("name")
        .and_then(Value::as_str)
        .filter(|n| !n.is_empty())?;
    let text = |k: &str| match r.get(k) {
        Some(v @ Value::String(_)) => v.clone(),
        _ => Value::Null,
    };
    let crew: Vec<Value> = match r.get("crew") {
        Some(Value::Array(c)) => c.iter().filter(|x| x.is_string()).cloned().collect(),
        _ => Vec::new(),
    };
    let tab = match r.get("tab") {
        None | Some(Value::Null) => Value::Null,
        Some(t @ Value::Bool(_)) => t.clone(),
        Some(t) => truthy(t).into(),
    };
    let counts: Map<String, Value> = match r.get("counts") {
        Some(Value::Object(c)) => c
            .iter()
            .filter(|(_, v)| is_int(v))
            .map(|(k, v)| (k.clone(), v.clone()))
            .collect(),
        _ => Map::new(),
    };
    let mail = r
        .get("mail")
        .filter(|m| is_int(m))
        .cloned()
        .unwrap_or(json!(0));
    let mut row = Map::new();
    row.insert("name".into(), name.into());
    row.insert("root".into(), text("root"));
    row.insert("kind".into(), text("kind"));
    row.insert("crew".into(), Value::Array(crew));
    row.insert("tab".into(), tab);
    row.insert("counts".into(), Value::Object(counts));
    row.insert("mail".into(), mail);
    row.insert("leader".into(), text("leader"));
    if let Some(tasks) = r.get("tasks").filter(|t| is_int(t)) {
        row.insert("tasks".into(), tasks.clone());
    }
    if let Some(Value::Array(members)) = r.get("members") {
        let members = members.iter().filter_map(clean_member).collect();
        row.insert("members".into(), Value::Array(members));
    }
    if r.get("plain") == Some(&Value::Bool(true)) {
        row.insert("plain".into(), true.into());
    }
    Some(row)
}

/// One of another host's members: its name, state and tasks as plain text.
fn clean_member(m: &Value) -> Option<Value> {
    let text = |k: &str| m.get(k).and_then(Value::as_str).map(crate::tasks::plain);
    let name = text("name").filter(|n| !n.is_empty())?;
    Some(json!({"name": name, "state": text("state"),
                "tasks": crate::tasks::clean(m.get("tasks"))}))
}

fn clean_overview_rows(rows: &[Value]) -> Vec<Row> {
    rows.iter().filter_map(clean_overview_row).collect()
}

/// host_overview(rex_bin, host, timeout): (host_id, rows) from another
/// host's crew_overview, or from its crew_projects when its rex-crew is
/// older (plain rows).
fn host_overview(rex_bin: &str, host: &str, timeout: f64) -> Result<(Option<Value>, Vec<Row>)> {
    let started = mono();
    let result = match host_action(rex_bin, host, "crew_overview", None, timeout) {
        Ok(result) => result,
        Err(e) if e.to_string().contains("no crew_overview action") => {
            let left = (timeout - (mono() - started)).max(0.3);
            let (host_id, rows) = host_projects(rex_bin, host, left, true)?;
            return Ok((host_id, clean_overview_rows(&plain_overview_rows(rows))));
        }
        Err(e) => return Err(e),
    };
    let unexpected = || crate::crew_err!("{}: unexpected answer from crew_overview", host);
    let Some(Value::Object(result)) = result else {
        return Err(unexpected());
    };
    let mut rows = result.get("overview").cloned().unwrap_or(Value::Null);
    if let Value::String(text) = &rows {
        rows = jsonfmt::loads(text).map_err(|_| {
            crate::crew_err!("{}: crew_overview returned something that isn't JSON", host)
        })?;
    }
    if matches!(&rows, Value::Object(o) if o.is_empty()) {
        rows = json!([]);
    }
    let Value::Array(rows) = rows else {
        return Err(unexpected());
    };
    let host_id = result.get("host_id").cloned().filter(|v| !v.is_null());
    Ok((host_id, clean_overview_rows(&rows)))
}

type Answer = std::result::Result<(Option<Value>, Vec<Row>), String>;

/// What the host threads found by the deadline: each host's answer, and
/// this machine's host_id.
#[derive(Default)]
struct Found {
    answers: HashMap<String, Answer>,
    me: Option<Value>,
    /// Which threads have ended, in the order they started.
    ended: Vec<bool>,
}

/// overview_rows(rex_bin, hosts, budget): every crew's row: this
/// machine's, then each host's that answers within the budget (they share
/// it), else its last answer marked stale, or one row saying the host isn't
/// answering. Sorted: attention first, then working, idle, closed; this
/// machine before the hosts.
fn overview_rows(
    rex_bin: Option<&str>,
    hosts: &[String],
    budget: f64,
    titles: bool,
) -> Result<Vec<Row>> {
    let now = wall();
    let hosts: Vec<String> = hosts
        .iter()
        .filter(|h| !is_local_host(Some(h)))
        .cloned()
        .collect();
    let shared = Arc::new((Mutex::new(Found::default()), Condvar::new()));
    let threads = hosts.len() + usize::from(rex_bin.is_some() && !hosts.is_empty());
    if let Ok(mut found) = shared.0.lock() {
        found.ended = vec![false; threads];
    }
    for (i, h) in hosts.iter().enumerate() {
        let (shared, h, bin) = (
            Arc::clone(&shared),
            h.clone(),
            rex_bin.unwrap_or("").to_string(),
        );
        std::thread::spawn(move || {
            let answer = host_overview(&bin, &h, budget).map_err(|e| e.to_string());
            let (lock, cv) = &*shared;
            if let Ok(mut found) = lock.lock() {
                found.answers.insert(h, answer);
                found.ended[i] = true;
                cv.notify_all();
            }
        });
    }
    if let Some(bin) = rex_bin.filter(|_| !hosts.is_empty()) {
        let (shared, bin, i) = (Arc::clone(&shared), bin.to_string(), hosts.len());
        std::thread::spawn(move || {
            let me = local_host_id(&bin, budget);
            let (lock, cv) = &*shared;
            if let Ok(mut found) = lock.lock() {
                found.me = me;
                found.ended[i] = true;
                cv.notify_all();
            }
        });
    }
    let deadline = mono() + budget;
    let mut rows = local_overview_rows(titles)?; // meanwhile

    // `for t in threads: t.join(max(0.0, deadline - mono()))`: each thread
    // in turn, for what is left of the budget then (real time: under the
    // test clock, mono() stands still). One still asking is left.
    let (answers, me) = {
        let failed = || CrewError("a host thread failed".into());
        let (lock, cv) = &*shared;
        let mut found = lock.lock().map_err(|_| failed())?;
        for i in 0..threads {
            let until = Instant::now() + duration(deadline - mono());
            while !found.ended[i] {
                let now = Instant::now();
                if now >= until {
                    break;
                }
                found = cv.wait_timeout(found, until - now).map_err(|_| failed())?.0;
            }
        }
        (std::mem::take(&mut found.answers), found.me.take())
    };
    let mut cache: Map<String, Value> = if hosts.is_empty() {
        Map::new()
    } else {
        // Not JSON: our own cache, best effort; the next answer rewrites it.
        match read_json(&overview_cache_path()) {
            Ok(Some(Value::Object(c))) => c,
            _ => Map::new(),
        }
    };
    let mut changed = false;
    for (order, h) in hosts.iter().enumerate() {
        let answer = answers
            .get(h)
            .cloned()
            .unwrap_or_else(|| Err(format!("{}: no answer within {}s", h, percent_g(budget))));
        if let Ok((Some(id), _)) = &answer {
            if truthy(id) && me.as_ref().is_some_and(|m| truthy(m) && m == id) {
                continue; // this machine under another name
            }
        }
        let got: Vec<Row> = match answer {
            Ok((_, host_rows)) => {
                let got = host_rows
                    .iter()
                    .map(|r| {
                        let mut r = r.clone();
                        r.insert("stale".into(), false.into());
                        label_row(r, Some(h))
                    })
                    .collect();
                // Kept for when the host is away: of its members' tasks only
                // how many (a title never goes to disk; see tasks::kinds()).
                let kept: Vec<Value> = host_rows
                    .into_iter()
                    .map(|mut r| {
                        r.shift_remove("members");
                        Value::Object(r)
                    })
                    .collect();
                cache.insert(h.clone(), json!({"at": now, "rows": kept}));
                changed = true;
                got
            }
            Err(why) => {
                let old = match cache.get(h) {
                    Some(Value::Object(o)) => o.clone(),
                    _ => Map::new(),
                };
                let at = old
                    .get("at")
                    .filter(|a| is_int(a) || a.is_f64())
                    .and_then(Value::as_f64);
                match (old.get("rows"), at) {
                    (Some(Value::Array(kept)), Some(at))
                        if (0.0..OVERVIEW_KEEP).contains(&(now - at)) =>
                    {
                        clean_overview_rows(kept)
                            .into_iter()
                            .map(|mut r| {
                                r.insert("stale".into(), true.into());
                                r.insert("stale_why".into(), why.clone().into());
                                label_row(r, Some(h))
                            })
                            .collect()
                    }
                    _ => {
                        let mut r = Map::new();
                        r.insert("name".into(), host_short(h).into());
                        r.insert("error".into(), "host not answering".into());
                        r.insert("why".into(), why.into());
                        r.insert("crew".into(), json!([]));
                        vec![label_row(r, Some(h))]
                    }
                }
            }
        };
        for mut r in got {
            r.insert("host_order".into(), json!(order + 1));
            rows.push(overview_finish(r));
        }
    }
    if changed {
        let _ = write_json(&overview_cache_path(), &Value::Object(cache));
    }
    let rank = |r: &Row| {
        r.get("group")
            .and_then(Value::as_str)
            .and_then(|g| OVERVIEW_GROUPS.iter().position(|x| *x == g))
            .unwrap_or(9)
    };
    rows.sort_by(|a, b| {
        (rank(a), int_of(a.get("host_order")), py_str(a.get("name"))).cmp(&(
            rank(b),
            int_of(b.get("host_order")),
            py_str(b.get("name")),
        ))
    });
    Ok(rows)
}
