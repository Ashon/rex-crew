//! `rex-crew restart`: stop the agent in a member's pane and start it again,
//! resuming its session unless --fresh. A working agent, or one with
//! background tasks, is left alone unless --force.
//!
//! With --stale (or --all) instead of a name, every member that runs an
//! older model than its setting starts now, or whose effort or model setting
//! changed since it started (every running agent with --all), is restarted
//! once it is idle: through the re-crew's pending list, which this run and
//! then the relay apply, with sessions resumed. --leaders includes the
//! leaders, but never queued: a leader's pane is the user's, so it restarts
//! only right then, when it is idle, has no draft at its prompt and isn't the
//! pane running this; else the command to restart it by hand is listed.
//! --all-projects every crew on this machine, --all-hosts every host in `rex
//! hosts` too; --dry-run only says who.

use std::ffi::OsStr;
use std::os::unix::ffi::OsStrExt;

use serde_json::{json, Map, Value};

use crate::agents::{cli, leader_cfg};
use crate::args::{self, Arg, Args, Spec};
use crate::cli::Invocation;
use crate::cmd::log::py_str;
use crate::cmd::send::send_message;
use crate::crew_err;
use crate::error::Result;
use crate::hosts::{
    host_action, host_short, is_local_host, rex_hosts, server_host_id, HOST_TIMEOUT,
};
use crate::jsonfmt::{self, dumps, Shape};
use crate::out;
use crate::project::{home_crews, load_project_by_name, load_registry, Project, SETTINGS};
use crate::pyrepr::{os_repr, truthy};
use crate::recrew::{apply_recrew_pending, Done};
use crate::relay::ensure_relay;
use crate::rex::{Rex, World};
use crate::rows::{member_rows, row_state, Row};
use crate::start::{restart_busy, restart_member, shell_join};
use crate::tabs::project_window;
use crate::timefmt::now_iso;

const USAGE: &str = "usage: rex-crew restart [-h] [--fresh] [--force] [--stale] [--all] [--leaders]
                        [--all-projects] [--all-hosts] [--dry-run] [--json]
                        [name]";
const HELP: &str = "restart the agent in a member's pane

positional arguments:
  name            crew name or `leader`

options:
  -h, --help      show this help message and exit
  --fresh         start a new session
  --force         restart even a working agent, or one with background tasks
  --stale         instead of a name: every member on an older model than its
                  setting starts now, or whose setting changed since it
                  started, each once it is idle
  --all           instead of a name: every running agent, each once it is idle
  --leaders       with --stale or --all: the leaders too, each only right now
                  if it is idle with no draft (else how to restart it by hand)
  --all-projects  with --stale or --all: every crew on this machine
  --all-hosts     with --stale or --all: every crew here and on every host in
                  `rex hosts`
  --dry-run       with --stale or --all: say who, change nothing
  --json          with --stale or --all: print the result as JSON
";

/// Seconds a host has to answer `crew_restart`.
pub const HOST_RESTART_TIMEOUT: f64 = 60.0;

/// cmd_restart(args).
fn restart(inv: &Invocation, name: &OsStr, fresh: bool, force: bool) -> Result<()> {
    let rex = Rex::new()?;
    let mut project = super::resolve(inv)?;
    // A name that isn't UTF-8 is nobody's.
    let member = match name.to_str() {
        Some("leader") => Some(leader_cfg(&project)),
        Some(name) => project.member(name).cloned(),
        None => None,
    };
    let (Some(member), Some(name)) = (member, name.to_str()) else {
        return Err(crew_err!(
            "no crew member named {}",
            os_repr(name.as_bytes())
        ));
    };
    let world = World::new(&rex)?;
    let argv = {
        let mut locked = project.lock()?;
        if !force {
            if let Some(why) = restart_busy(&rex, &mut locked, &world, &member)? {
                return Err(crew_err!("{} {}; use --force to restart anyway", name, why));
            }
        }
        let argv = restart_member(&rex, &mut locked, &world, &member, fresh)?;
        locked.save_state()?;
        argv
    };
    ensure_relay(&mut project, Some(&rex.bin), true)?;
    let typed = argv.map_or_else(|| "(shell)".to_string(), |argv| shell_join(&argv));
    out::print(&format!("restarted {}: {}\n", name, typed));
    Ok(())
}

/// What --stale or --all asks for.
struct Bulk {
    all: bool,
    leaders: bool,
    fresh: bool,
    dry_run: bool,
}

/// why_restart(row, bulk): why a member's row asks for a restart (the
/// reasons, shown), or None. Only a running agent (not a plain shell, not a
/// stopped one) is restarted.
fn why_restart(row: &Row, bulk: &Bulk) -> Option<Vec<String>> {
    if !row.get("running").is_some_and(truthy) || row.get("shell").is_some_and(truthy) {
        return None;
    }
    let mut why = Vec::new();
    let model = row.get("model");
    if let Some(runs) = model.and_then(|m| m.get("runs")) {
        if let Some(newest) = runs.get("newest") {
            why.push(format!(
                "runs {}; its setting starts {} now",
                crate::models::short(runs),
                crate::models::short(newest)
            ));
        }
    }
    for key in SETTINGS {
        let setting = row.get(key);
        if let Some(ran) = setting.and_then(|s| s.get("running")) {
            let now = setting.and_then(|s| s.get("value")).filter(|v| truthy(v));
            why.push(format!(
                "{} {}, started with {}",
                key,
                now.map_or("default".to_string(), |v| py_str(Some(v))),
                if truthy(ran) {
                    py_str(Some(ran))
                } else {
                    "default".to_string()
                }
            ));
        }
    }
    if why.is_empty() && !bulk.all {
        return None;
    }
    Some(why)
}

/// One project's --stale/--all: its members' rows, those that ask for a
/// restart queued as pending restarts (and applied at once for those
/// already idle); {"name", "members": [{"name", "why", "action", "state"?,
/// "command"?}]}.
fn bulk_project(rex: &Rex, project: &mut Project, world: &World, bulk: &Bulk) -> Result<Value> {
    let rows = member_rows(rex, project, world, None)?;
    let mut picked: Vec<(String, Vec<String>, String)> = Vec::new();
    for row in &rows {
        let name = row.get("name").and_then(Value::as_str).unwrap_or("");
        if name == "leader" && !bulk.leaders {
            continue;
        }
        if let Some(why) = why_restart(row, bulk) {
            picked.push((name.to_string(), why, py_str(Some(&row_state(row)))));
        }
    }
    let mut members = Vec::new();
    // The leader is never queued (the relay never restarts a leader).
    let leader = picked
        .iter()
        .position(|(name, _, _)| name == "leader")
        .map(|i| picked.remove(i));
    let leader = match leader {
        Some((_, why, state)) if bulk.dry_run => Some(json!({"name": "leader", "why": why,
            "action": "would restart", "state": state})),
        Some((_, why, _)) => Some(restart_leader_now(rex, project, world, bulk, why)?),
        None => None,
    };
    members.extend(leader);
    if bulk.dry_run || picked.is_empty() {
        for (name, why, state) in picked {
            members.push(json!({"name": name, "why": why, "action": "would restart",
                                "state": state}));
        }
        return Ok(json!({"name": project.name, "members": members}));
    }
    let (done, waiting, tell) = {
        let mut locked = project.lock()?;
        for (name, _, _) in &picked {
            let since = locked
                .state
                .get("recrew_pending")
                .and_then(|p| p.get(name))
                .and_then(|p| p.get("since"))
                .cloned()
                .unwrap_or_else(|| json!(now_iso()));
            let entry = json!({"action": "restart", "since": since, "fresh": bulk.fresh,
                               "cd": null});
            if !matches!(locked.state.get("recrew_pending"), Some(Value::Object(_))) {
                locked.state.insert("recrew_pending".into(), json!({}));
            }
            if let Some(Value::Object(pend)) = locked.state.get_mut("recrew_pending") {
                pend.insert(name.clone(), entry);
            }
        }
        locked.save_state()?;
        let applied = apply_recrew_pending(rex, &mut locked, world)?;
        locked.save_state()?;
        applied
    };
    for (name, text) in tell {
        send_message(project, "leader", &[name], &text, false)?;
    }
    ensure_relay(project, Some(&rex.bin), true)?;
    for (name, why, _) in picked {
        let mut m = json!({"name": name, "why": why});
        if let Some(d) = done.iter().find(|d: &&Done| d.name == name) {
            m["action"] = json!("restarted");
            if let Some((_, command)) = &d.restart {
                m["command"] = json!(command);
            }
        } else {
            let state = waiting
                .iter()
                .find(|w| w.get("name").and_then(Value::as_str) == Some(name.as_str()))
                .and_then(|w| w.get("state").cloned())
                .unwrap_or(Value::Null);
            m["action"] = json!("pending");
            m["state"] = state;
        }
        members.push(m);
    }
    Ok(json!({"name": project.name, "members": members}))
}

/// restart_leader_now(rex, project, world, bulk, why): a leader picked by
/// --leaders restarts right then only when that's clearly safe: not the pane
/// running this command, its program state idle or done (no background
/// tasks), and its prompt seen empty. Anything else, including what can't
/// be told, is "by hand", with the command.
fn restart_leader_now(
    rex: &Rex,
    project: &mut Project,
    world: &World,
    bulk: &Bulk,
    why: Vec<String>,
) -> Result<Value> {
    let leader = leader_cfg(project);
    let block = project
        .slot("leader")
        .and_then(|s| s.get("block_id"))
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    let agent = crate::agents::agent_of(&leader).to_string();
    let mut locked = project.lock()?;
    let own = std::env::var("REX_BLOCK").is_ok_and(|b| !b.is_empty() && b == block);
    let hold = if own {
        Some("this command runs in its pane".to_string())
    } else {
        match crate::recrew::recrew_state(rex, world, &mut locked, "leader")?.as_str() {
            "idle" | "done" => {
                if crate::mailbox::leader_prompt_empty(rex, &locked, &block, &agent) {
                    None
                } else {
                    Some("its prompt may hold a draft".to_string())
                }
            }
            "background tasks" => Some("it has background tasks".to_string()),
            state => Some(format!("it is {}", state)),
        }
    };
    if let Some(hold) = hold {
        let fresh = if bulk.fresh { " --fresh" } else { "" };
        let command = format!("{} restart leader{}", cli(&locked), fresh);
        return Ok(
            json!({"name": "leader", "why": why, "action": "by hand", "hold": hold,
                         "command": command}),
        );
    }
    let argv = restart_member(rex, &mut locked, world, &leader, bulk.fresh)?;
    locked.save_state()?;
    let typed = argv.map_or_else(|| "(shell)".to_string(), |argv| shell_join(&argv));
    Ok(json!({"name": "leader", "why": why, "action": "restarted", "command": typed}))
}

/// Every crew on this machine with an open tab.
fn local_projects(world: &World) -> Result<Vec<Project>> {
    let mut names: Vec<String> = load_registry()?.keys().cloned().collect();
    names.extend(home_crews().into_keys());
    names.sort();
    names.dedup();
    Ok(names
        .iter()
        .filter_map(|n| load_project_by_name(n).ok())
        .filter(|p| project_window(p, world).is_some())
        .collect())
}

/// --stale/--all on another host, through its `crew_restart` action.
fn bulk_on_host(rex_bin: &str, host: &str, args: &Args) -> Value {
    let there = server_host_id(rex_bin, Some(host), HOST_TIMEOUT);
    if there.is_some() && there == server_host_id(rex_bin, None, HOST_TIMEOUT) {
        return json!({"host": host, "error": "it answered as this machine's own Rex server (its \
                                               address may not answer); this machine's crews \
                                               are above"});
    }
    let ask = json!({
        "all": args.flag("all"),
        "leaders": args.flag("leaders"),
        "fresh": args.flag("fresh"),
        "dry_run": args.flag("dry_run"),
    });
    let raw = match host_action(
        rex_bin,
        host,
        "crew_restart",
        Some(&ask),
        HOST_RESTART_TIMEOUT,
    ) {
        Ok(raw) => raw,
        Err(e) => {
            let why = e.to_string();
            let prefix = format!("{}: ", host);
            let why = why.strip_prefix(&prefix).unwrap_or(&why).to_string();
            return json!({"host": host, "error": why});
        }
    };
    let result = match raw.as_ref().and_then(|r| r.get("result")) {
        Some(Value::String(text)) => jsonfmt::loads(text).ok(),
        _ => None,
    };
    match result {
        Some(Value::Object(mut res)) => {
            res.insert("host".into(), json!(host));
            Value::Object(res)
        }
        _ => json!({"host": host, "error": "crew_restart's answer isn't JSON (an older rex-crew \
                                              there?)"}),
    }
}

fn project_lines(p: &Value, prefix: &str) -> Vec<String> {
    let name = p.get("name").and_then(Value::as_str).unwrap_or("");
    let members: Vec<&Value> = match p.get("members") {
        Some(Value::Array(m)) => m.iter().collect(),
        _ => Vec::new(),
    };
    let mut lines = vec![format!("{}project {}:", prefix, name)];
    if members.is_empty() {
        lines.push("  nothing to restart".to_string());
    }
    for m in members {
        let field = |k: &str| m.get(k).and_then(Value::as_str).unwrap_or("");
        let why: Vec<String> = match m.get("why") {
            Some(Value::Array(w)) => w.iter().map(|x| py_str(Some(x))).collect(),
            _ => Vec::new(),
        };
        let what = match field("action") {
            "pending" => format!("restarts once idle (now {})", field("state")),
            "restarted" => format!("restarted: {}", field("command")),
            "by hand" => format!(
                "restart it by hand ({}): `{}`",
                field("hold"),
                field("command")
            ),
            other => other.to_string(),
        };
        let why = if why.is_empty() {
            String::new()
        } else {
            format!(" ({})", why.join("; "))
        };
        lines.push(format!("  {}: {}{}", field("name"), what, why));
    }
    lines
}

/// `restart --stale` / `--all`.
fn bulk(inv: &Invocation, args: &Args) -> Result<()> {
    if args.text("name").is_some() {
        return Err(crew_err!("give a name, or --stale or --all, not both"));
    }
    if args.flag("force") {
        return Err(crew_err!(
            "--force goes with a name: --stale and --all restart each member once it is idle"
        ));
    }
    let bulk = Bulk {
        all: args.flag("all"),
        leaders: args.flag("leaders"),
        fresh: args.flag("fresh"),
        dry_run: args.flag("dry_run"),
    };
    let rex = Rex::new()?;
    let world = World::new(&rex)?;
    let every = args.flag("all_projects") || args.flag("all_hosts");
    let mut projects = if every {
        local_projects(&world)?
    } else {
        vec![super::resolve(inv)?]
    };
    let mut results = Vec::new();
    for project in projects.iter_mut() {
        match bulk_project(&rex, project, &world, &bulk) {
            Ok(r) => results.push(r),
            Err(e) => results.push(json!({"name": project.name, "error": e.to_string()})),
        }
    }
    let mut hosts = Vec::new();
    if args.flag("all_hosts") {
        for h in rex_hosts(&rex.bin, HOST_TIMEOUT) {
            if !is_local_host(Some(&h)) {
                hosts.push(bulk_on_host(&rex.bin, &h, args));
            }
        }
    }
    if args.flag("json") {
        let mut doc = Map::new();
        doc.insert("dry_run".into(), json!(bulk.dry_run));
        doc.insert("projects".into(), Value::Array(results));
        if args.flag("all_hosts") {
            doc.insert("hosts".into(), Value::Array(hosts));
        }
        out::print(&format!(
            "{}\n",
            dumps(&Value::Object(doc), Shape::Pretty, false)
        ));
        return Ok(());
    }
    let mut lines = Vec::new();
    for r in &results {
        if let Some(err) = r.get("error") {
            lines.push(format!(
                "project {}: {}",
                py_str(r.get("name")),
                py_str(Some(err))
            ));
            continue;
        }
        lines.extend(project_lines(r, ""));
    }
    if every && results.is_empty() {
        lines.push("no open crew tabs here".to_string());
    }
    for h in &hosts {
        let host = py_str(h.get("host"));
        if let Some(err) = h.get("error") {
            lines.push(format!("skipped host {}: {}", host, py_str(Some(err))));
            continue;
        }
        match h.get("projects") {
            Some(Value::Array(ps)) if !ps.is_empty() => {
                for p in ps {
                    lines.extend(project_lines(p, &format!("{}: ", host_short(&host))));
                }
            }
            _ => lines.push(format!("no open crew tabs on {}", host_short(&host))),
        }
    }
    if bulk.dry_run {
        lines.push("(dry run: nothing was restarted)".to_string());
    }
    out::print(&format!("{}\n", lines.join("\n")));
    Ok(())
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP)
        .arg(Arg::pos("name").maybe())
        .arg(Arg::flag(&["--fresh"]))
        .arg(Arg::flag(&["--force"]))
        .arg(Arg::flag(&["--stale"]))
        .arg(Arg::flag(&["--all"]))
        .arg(Arg::flag(&["--leaders"]))
        .arg(Arg::flag(&["--all-projects"]))
        .arg(Arg::flag(&["--all-hosts"]))
        .arg(Arg::flag(&["--dry-run"]))
        .arg(Arg::flag(&["--json"]))
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    if args.flag("stale") || args.flag("all") {
        return super::ended(bulk(inv, &args));
    }
    let only_bulk = ["leaders", "all_projects", "all_hosts", "dry_run", "json"];
    if let Some(flag) = only_bulk.iter().find(|f| args.flag(f)) {
        let flag = format!("--{}", flag.replace('_', "-"));
        super::ended(Err(crew_err!("{} goes with --stale or --all", flag)));
        return;
    }
    let Some(name) = args.text("name") else {
        super::ended(Err(crew_err!(
            "name a member (or `leader`), or pass --stale or --all"
        )));
        return;
    };
    let name = name.to_os_string();
    super::ended(restart(inv, &name, args.flag("fresh"), args.flag("force")));
}
