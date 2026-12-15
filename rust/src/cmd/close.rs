//! `rex-crew close`: park a quiet project. Its tab closes, the agents'
//! session ids stay in its state, and `rex-crew open` brings it back with
//! the sessions resumed, as after a Rex restart. With --idle, every quiet
//! project tab on this machine (and with --all-hosts, on every host, through
//! its crew_close action). The tab holding this pane closes last of all.

use serde_json::{json, Map, Value};

use crate::agents::{leader_cfg, name_of, preset};
use crate::args::{self, Arg, Spec, Val};
use crate::cli::Invocation;
use crate::cmd::log::py_str;
use crate::crew_err;
use crate::error::Result;
use crate::fsx::strerror;
use crate::hosts::{
    host_action, host_short, is_local_host, rex_hosts, server_host_id, HOST_TIMEOUT,
};
use crate::identity::{caller_identity, resolve_project};
use crate::jsonfmt::{self, dumps, Shape};
use crate::mail::unread_mail_count;
use crate::msglog::outbox_files;
use crate::out;
use crate::paths::var_set;
use crate::project::{home_crews, load_project_by_name, load_registry, Project};
use crate::pyrepr::{short, truthy};
use crate::relay::{ensure_relay_locked, request_relay_stop, RELAY_STOP_WAIT};
use crate::rex::{Rex, World};
use crate::rows::{member_rows, row_state, QUIET_STATES};
use crate::sessions::sync_sessions;
use crate::start::background_tasks;
use crate::tabs::project_window;
use crate::timefmt::{mono, now_iso};

const USAGE: &str = "usage: rex-crew close [-h] [--force] [--idle] [--all-hosts] [--dry-run]
                      [--json] [--timeout TIMEOUT]
                      [PROJECT ...]";
const HELP: &str = "close a quiet project's tab; `rex-crew open` brings it back with the agents'
sessions resumed

positional arguments:
  PROJECT            the project (default: this pane's); with --idle, only
                     these

options:
  -h, --help         show this help message and exit
  --force            close even if it isn't quiet
  --idle             close every quiet project tab on this machine (this
                     pane's own project only when named)
  --all-hosts        with --idle, also on every host in `rex hosts`
  --dry-run          only say what would close
  --json
  --timeout TIMEOUT  seconds to wait for each other host (default: 60)
";

/// Seconds `close --idle --all-hosts` waits for each other host.
const CLOSE_HOST_TIMEOUT: f64 = 60.0;
/// Seconds `close --idle` waits for relays in all; it runs under
/// crew_close's 50 s on other hosts.
const CLOSE_IDLE_RELAY_BUDGET: f64 = 20.0;

/// A tab: (session, window).
type Where = (Value, Value);

/// What became of one project.
struct Closing {
    name: String,
    /// closed, would close, skipped, not open or failed.
    status: &'static str,
    reasons: Vec<String>,
    /// The tab holding this pane, and this pane: closed last (finish_close).
    own: Option<(Where, String)>,
}

impl Closing {
    fn new(name: &str, status: &'static str, reasons: Vec<String>) -> Closing {
        Closing {
            name: name.to_string(),
            status,
            reasons,
            own: None,
        }
    }

    fn json(&self) -> Value {
        json!({"name": self.name, "status": self.status, "reasons": self.reasons})
    }
}

/// caller_block_in(world, where): this pane's block when it is in the tab.
fn caller_block_in(world: &World, place: &Where) -> Option<String> {
    let block = var_set("REX_BLOCK")?;
    let placed = world.blocks.get(&block)?;
    (placed.session_id == place.0 && placed.window_id == place.1).then_some(block)
}

/// quiet_reasons(rex, project, world, me): why the project isn't quiet, one
/// line each; none when it is. me, the member running this command, is
/// left out (it is busy running it).
fn quiet_reasons(
    rex: &Rex,
    project: &Project,
    world: &World,
    me: Option<&str>,
) -> Result<Vec<String>> {
    let mut reasons = Vec::new();
    for row in member_rows(rex, project, world, None)? {
        let name = py_str(row.get("name"));
        if Some(name.as_str()) == me {
            continue;
        }
        let state = py_str(Some(&row_state(&row)));
        let shell = row.get("shell").is_some_and(truthy);
        let running = row.get("running").is_some_and(truthy);
        let agent = py_str(row.get("agent"));
        let quiet = QUIET_STATES.contains(&state.as_str());
        if !(shell || quiet || ["shell", "stopped", "-"].contains(&state.as_str())) {
            let msg = match row.get("msg").filter(|m| truthy(m)) {
                Some(m) => short(&py_str(Some(m)), 60),
                None => String::new(),
            };
            let shown = if msg.is_empty() {
                String::new()
            } else {
                format!(" ({})", msg)
            };
            reasons.push(format!("{}: {}{}", name, state, shown));
        } else if running && !shell && !row.get("session").is_some_and(truthy) {
            let kind = preset(project, &agent)?.get("session").cloned();
            if kind
                .as_ref()
                .and_then(Value::as_str)
                .is_some_and(|k| ["reported", "codex", "assigned"].contains(&k))
            {
                reasons.push(format!(
                    "{}: no session id recorded yet, so it would start fresh",
                    name
                ));
            }
        }
        if quiet && !shell {
            // Idle, but closing the pane would kill its background tasks.
            let n = match row.get("background").and_then(Value::as_u64) {
                Some(n) if n > 0 => n,
                _ => {
                    let block = py_str(row.get("block_id"));
                    background_tasks(rex, &block, None, &agent)?
                }
            };
            if n > 0 {
                reasons.push(format!(
                    "{}: {} background task{} running",
                    name,
                    n,
                    if n == 1 { "" } else { "s" }
                ));
            }
        }
        let pending = row.get("pending").and_then(Value::as_i64).unwrap_or(0);
        if pending != 0 {
            reasons.push(format!(
                "{}: {} message(s) waiting for delivery",
                name, pending
            ));
        }
        if let Some(wait) = row.get("recrew_pending").filter(|w| truthy(w)) {
            reasons.push(format!(
                "{}: re-crew pending ({})",
                name,
                py_str(Some(wait))
            ));
        }
    }
    let mut known = vec![name_of(&leader_cfg(project)).to_string()];
    known.extend(project.members().iter().map(|m| name_of(m).to_string()));
    if let Some(Value::Object(pend)) = project.state.get("recrew_pending") {
        let mut left: Vec<&String> = pend.keys().filter(|n| !known.contains(n)).collect();
        left.sort();
        for name in left {
            reasons.push(format!("{}: re-crew pending", name));
        }
    }
    let unread = unread_mail_count(project).map_err(|e| crew_err!("{}", strerror(&e)))?;
    if unread != 0 {
        reasons.push(format!("leader: {} unread mail (`rex-crew mail`)", unread));
    }
    let queued = outbox_files(project).len();
    if queued > 0 {
        reasons.push(format!(
            "{} message(s) in the outbox, not yet delivered",
            queued
        ));
    }
    Ok(reasons)
}

/// close_window(rex, where, world, last): close the tab; None when it
/// closed, else why not. Without session.close_window (an older Rex), its
/// panes one by one, last (this pane) at the end.
fn close_window(rex: &Rex, place: &Where, world: &World, last: Option<&str>) -> Option<String> {
    let payload = json!({"session_id": place.0, "window_id": place.1});
    let session = place.0.as_str();
    let first_error = match rex.api("session.close_window", Some(&payload), session, true) {
        Ok(_) => return None,
        Err(e) => e.to_string(),
    };
    let mut blocks: Vec<&String> = world
        .blocks
        .iter()
        .filter(|(_, placed)| placed.session_id == place.0 && placed.window_id == place.1)
        .map(|(b, _)| b)
        .collect();
    blocks.sort();
    blocks.sort_by_key(|b| Some(b.as_str()) == last);
    // Every pane is asked, as the Python's list does; the first error tells.
    let errors: Vec<String> = blocks
        .iter()
        .filter_map(|b| match rex.close_block(b) {
            Ok(err) => err,
            Err(e) => Some(e.to_string()),
        })
        .collect();
    errors
        .first()
        .map(|err| format!("{}; {}", first_error, err))
}

/// close_project(rex, project, world, force, dry_run, explicit, relay_wait):
/// close one project's tab if it is quiet (or forced).
fn close_project(
    rex: &Rex,
    project: &mut Project,
    world: &World,
    force: bool,
    dry_run: bool,
    explicit: bool,
    relay_wait: f64,
) -> Result<Closing> {
    let mut res = Closing::new(&project.name, "", Vec::new());
    {
        let mut locked = project.lock()?;
        if sync_sessions(rex, &mut locked, world)? {
            locked.save_state()?;
        }
    }
    let Some(place) = project_window(project, world) else {
        res.status = "not open";
        if !dry_run {
            request_relay_stop(project, RELAY_STOP_WAIT)?;
        }
        return Ok(res);
    };
    let own = caller_block_in(world, &place);
    let me = match own {
        Some(_) => Some(caller_identity(project)?),
        None => None,
    };
    if own.is_some() && !explicit {
        res.status = "skipped";
        res.reasons = vec!["this pane's project (name it to close it)".to_string()];
        return Ok(res);
    }
    if !force {
        res.reasons = quiet_reasons(rex, project, world, me.as_deref())?;
        if !res.reasons.is_empty() {
            res.status = "skipped";
            return Ok(res);
        }
    }
    if dry_run {
        res.status = "would close";
        return Ok(res);
    }
    // The relay takes the project lock: wait for it outside the lock.
    if !request_relay_stop(project, relay_wait)? {
        res.reasons.push(
            "its relay didn't stop yet (one from an older rex-crew doesn't know how); it stops \
             by itself once the panes are gone"
                .to_string(),
        );
    }
    let mut locked = project.lock()?;
    let fresh;
    let world = if force {
        world
    } else {
        // The relay may have delivered something meanwhile: ask again.
        fresh = World::new(rex)?;
        let again = quiet_reasons(rex, &locked, &fresh, me.as_deref())?;
        if !again.is_empty() {
            res.status = "skipped";
            res.reasons = again;
            ensure_relay_locked(&locked, Some(&rex.bin), true)?;
            return Ok(res);
        }
        &fresh
    };
    locked
        .state
        .insert("closed_at".to_string(), json!(now_iso()));
    locked.save_state()?;
    if let Some(block) = own {
        res.status = "closed";
        res.own = Some((place, block));
        return Ok(res);
    }
    if let Some(err) = close_window(rex, &place, world, None) {
        res.status = "failed";
        res.reasons.push(err);
        return Ok(res);
    }
    res.status = "closed";
    Ok(res)
}

/// finish_close(rex, results): close the tab holding this pane, the last
/// thing this command does.
fn finish_close(rex: &Rex, results: &mut [Closing]) -> Result<()> {
    for res in results.iter_mut() {
        if let Some((place, block)) = res.own.take() {
            if let Some(err) = close_window(rex, &place, &World::new(rex)?, Some(&block)) {
                // Still here: say so.
                return Err(crew_err!("couldn't close {}'s tab: {}", res.name, err));
            }
        }
    }
    Ok(())
}

/// close_line(res, host): a result as a line.
fn close_line(name: &str, status: &str, reasons: &[String], host: Option<&str>) -> String {
    let place = host.map_or_else(String::new, |h| format!(" on {}", h));
    match status {
        "closed" | "would close" => {
            let mut line = format!("{} {}{}", status, name, place);
            if status == "closed" {
                line += &format!("; `rex-crew open {}` brings it back", name);
            }
            for note in reasons {
                line += &format!("\n  note: {}", note);
            }
            line
        }
        "not open" => format!("{}{} has no open tab", name, place),
        _ => {
            let word = if status == "failed" {
                "not closed"
            } else {
                "skipped"
            };
            format!("{} {}{}: {}", word, name, place, reasons.join("; "))
        }
    }
}

/// close_idle(rex, names, force, dry_run): close_project for each project
/// with an open tab here (or each named).
fn close_idle(rex: &Rex, names: &[String], force: bool, dry_run: bool) -> Result<Vec<Closing>> {
    let world = World::new(rex)?;
    let mut results = Vec::new();
    let budget_end = mono() + CLOSE_IDLE_RELAY_BUDGET;
    let every: Vec<String> = if names.is_empty() {
        let mut all: Vec<String> = load_registry()?.keys().cloned().collect();
        all.extend(home_crews().into_keys());
        all.sort();
        all.dedup();
        all
    } else {
        names.to_vec()
    };
    for name in &every {
        let mut project = match load_project_by_name(name) {
            Ok(p) => p,
            Err(e) => {
                if !names.is_empty() {
                    results.push(Closing::new(name, "failed", vec![e.to_string()]));
                }
                continue;
            }
        };
        if names.is_empty() && project_window(&project, &world).is_none() {
            continue;
        }
        let wait = (budget_end - mono()).clamp(0.5, RELAY_STOP_WAIT);
        let explicit = !names.is_empty();
        match close_project(rex, &mut project, &world, force, dry_run, explicit, wait) {
            Ok(res) => results.push(res),
            Err(e) => results.push(Closing::new(name, "failed", vec![e.to_string()])),
        }
    }
    // This pane's tab goes last, after the others.
    results.sort_by_key(|r| r.own.is_some());
    Ok(results)
}

/// close_on_host(rex_bin, host, dry_run, timeout): `rex-crew close --idle`
/// on another host, through its crew_close action: its answer with "host",
/// or {"host", "error"}.
fn close_on_host(rex_bin: &str, host: &str, dry_run: bool, timeout: f64) -> Value {
    let failed = |why: String| {
        let prefix = format!("{}: ", host);
        let why = why
            .strip_prefix(&prefix)
            .map_or(why.clone(), str::to_string);
        json!({"host": host, "error": why})
    };
    let quick = timeout.min(HOST_TIMEOUT);
    let there = server_host_id(rex_bin, Some(host), quick);
    if there.is_some() && there == server_host_id(rex_bin, None, quick) {
        return failed(
            "it answered as this machine's own Rex server (its address may not answer); this \
             machine's tabs are above"
                .to_string(),
        );
    }
    let args = json!({"dry_run": dry_run});
    let raw = match host_action(rex_bin, host, "crew_close", Some(&args), timeout) {
        Ok(raw) => raw,
        Err(e) => return failed(e.to_string()),
    };
    let result = match raw.as_ref().and_then(|r| r.get("result")) {
        Some(Value::String(text)) => jsonfmt::loads(text).ok(),
        _ => None,
    };
    let Some(Value::Object(mut res)) = result else {
        return json!({"host": host, "error": "crew_close's answer isn't JSON"});
    };
    res.insert("host".into(), json!(host));
    Value::Object(res)
}

/// A host's projects as close_line() takes them.
fn host_lines(host: &Map<String, Value>, label: &str) -> Vec<String> {
    let got: Vec<&Value> = match host.get("projects") {
        Some(Value::Array(rows)) => rows.iter().collect(),
        _ => Vec::new(), // an empty Lua table comes back as {}
    };
    if got.is_empty() {
        return vec![format!("no open crew tabs on {}", label)];
    }
    got.iter()
        .map(|r| {
            let field = |key: &str| py_str(r.get(key));
            let reasons: Vec<String> = match r.get("reasons") {
                Some(Value::Array(rs)) => rs.iter().map(|x| py_str(Some(x))).collect(),
                _ => Vec::new(),
            };
            close_line(&field("name"), &field("status"), &reasons, Some(label))
        })
        .collect()
}

struct Ask<'a> {
    names: Vec<String>,
    project: Option<&'a str>,
    force: bool,
    idle: bool,
    all_hosts: bool,
    dry_run: bool,
    json: bool,
    timeout: f64,
}

/// cmd_close(args).
fn cmd_close(ask: &Ask) -> Result<()> {
    if ask.all_hosts && !ask.idle {
        return Err(crew_err!("--all-hosts goes with --idle"));
    }
    let rex = Rex::new()?;
    let mut results = if ask.idle {
        close_idle(&rex, &ask.names, ask.force, ask.dry_run)?
    } else {
        if ask.names.len() > 1 {
            return Err(crew_err!(
                "name one project, or pass --idle to close several"
            ));
        }
        let mut project = resolve_project(ask.names.first().map(String::as_str).or(ask.project))?;
        let world = World::new(&rex)?;
        let res = close_project(
            &rex,
            &mut project,
            &world,
            ask.force,
            ask.dry_run,
            true,
            RELAY_STOP_WAIT,
        )?;
        vec![res]
    };
    let mut hosts = Vec::new();
    if ask.all_hosts {
        for h in rex_hosts(&rex.bin, HOST_TIMEOUT) {
            if !is_local_host(Some(&h)) {
                hosts.push(close_on_host(&rex.bin, &h, ask.dry_run, ask.timeout));
            }
        }
    }
    let refused = !ask.idle && results[0].status == "skipped";
    if refused && !ask.json {
        let r = &results[0];
        let lines: Vec<String> = r.reasons.iter().map(|why| format!("  {}", why)).collect();
        return Err(crew_err!(
            "not closing {}: it isn't quiet (`rex-crew close --force {}` closes it anyway)\n{}",
            r.name,
            r.name,
            lines.join("\n")
        ));
    }
    if ask.json {
        let mut doc = Map::new();
        doc.insert("dry_run".into(), json!(ask.dry_run));
        doc.insert(
            "projects".into(),
            Value::Array(results.iter().map(Closing::json).collect()),
        );
        if ask.all_hosts {
            doc.insert("hosts".into(), Value::Array(hosts.clone()));
        }
        out::print(&format!(
            "{}\n",
            dumps(&Value::Object(doc), Shape::Pretty, false)
        ));
    } else {
        let mut lines: Vec<String> = results
            .iter()
            .map(|r| close_line(&r.name, r.status, &r.reasons, None))
            .collect();
        if ask.idle && results.is_empty() {
            lines.push("no open crew tabs here".to_string());
        }
        for h in &hosts {
            let Value::Object(h) = h else { continue };
            let host = py_str(h.get("host"));
            if let Some(err) = h.get("error").filter(|e| truthy(e)) {
                lines.push(format!("skipped host {}: {}", host, py_str(Some(err))));
                continue;
            }
            lines.extend(host_lines(h, &host_short(&host)));
        }
        out::print(&format!("{}\n", lines.join("\n")));
    }
    let failed = results.iter().filter(|r| r.status == "failed").count();
    if refused {
        return Err(crew_err!("{} isn't quiet", results[0].name));
    }
    finish_close(&rex, &mut results)?;
    if failed > 0 {
        return Err(crew_err!("{} tab(s) not closed", failed));
    }
    Ok(())
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP)
        .arg(Arg::pos("names").star().metavar("PROJECT"))
        .arg(Arg::flag(&["--force"]))
        .arg(Arg::flag(&["--idle"]))
        .arg(Arg::flag(&["--all-hosts"]))
        .arg(Arg::flag(&["--dry-run"]))
        .arg(Arg::flag(&["--json"]))
        .arg(
            Arg::opt(&["--timeout"])
                .seconds()
                .default(Val::Num(CLOSE_HOST_TIMEOUT)),
        )
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    let result = (|| {
        let mut names = Vec::new();
        for name in args.list("names").unwrap_or(&[]) {
            match name.to_str() {
                Some(name) => names.push(name.to_string()),
                None => return Err(crew_err!("the project's name or path isn't valid UTF-8")),
            }
        }
        let ask = Ask {
            names,
            project: super::project_arg(inv)?,
            force: args.flag("force"),
            idle: args.flag("idle"),
            all_hosts: args.flag("all_hosts"),
            dry_run: args.flag("dry_run"),
            json: args.flag("json"),
            timeout: args.num("timeout").unwrap_or(CLOSE_HOST_TIMEOUT),
        };
        cmd_close(&ask)
    })();
    super::ended(result);
}
