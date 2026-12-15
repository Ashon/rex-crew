//! `rex-crew projects`: this machine's crews, home and repo, newest first;
//! with --host/--all-hosts, each host's too, asked in parallel, a host that
//! is down, slow or without rex-crew skipped with its reason.

use std::sync::mpsc;
use std::time::{Duration, Instant};

use serde_json::{json, Map, Value};

use crate::agents::str_list;
use crate::args::{self, Arg, Spec, Val};
use crate::cli::Invocation;
use crate::cmd::log::py_str;
use crate::error::Result;
use crate::hosts::{
    host_projects, is_local_host, label_row, local_host_id, rex_hosts, HOST_TIMEOUT,
};
use crate::jsonfmt::{self, Shape};
use crate::out;
use crate::paths::{basename, dirname, is_file, join, state_home};
use crate::project::{
    home_crews, load_registry, read_project_state, registered_config, repo_config_path, Project,
    CONFIG_DIR,
};
use crate::pyrepr::{percent_g, py_eq, truthy};
use crate::rex::{find_rex, Rex, World};
use crate::tabs::open_tab;

const USAGE: &str = "usage: rex-crew projects [-h] [--all-hosts] [--host HOST] [--timeout TIMEOUT]
                         [--tabs] [--json]";
const HELP: &str = "list known projects

options:
  -h, --help         show this help message and exit
  --all-hosts        also list the projects of every host in `rex hosts`
  --host HOST        list this host's projects (repeatable; `local` is this
                     machine; with --all-hosts, added to the hosts in `rex
                     hosts`)
  --timeout TIMEOUT  seconds to wait for each host (default: 3)
  --tabs             add each project's open tab (\"tab\" in --json; slower)
  --json
";

const NONE_YET: &str = "no projects yet; run `rex-crew init` in a project root\n";

pub type Row = Map<String, Value>;

/// text_or(value, default): value when it is a string that says something.
fn text_or<'a>(value: Option<&'a Value>, default: &'a str) -> &'a str {
    match value {
        Some(Value::String(s)) if !s.is_empty() => s,
        _ => default,
    }
}

/// The sort key of a row: its "updated_at" when that is text (newest
/// first). Another truthy value is a hand edit the Python can't compare
/// with text; here it sorts as none.
fn updated_key(row: &Row) -> &str {
    text_or(row.get("updated_at"), "")
}

/// local_project_rows(tabs): this machine's projects, home and repo crews,
/// most recently updated first. With tabs, each row also has "tab": its
/// open tab or null.
pub fn local_project_rows(tabs: bool) -> Result<Vec<Row>> {
    let reg = load_registry()?;
    let homes = home_crews();
    // Rex out of reach: no tab is known to be open.
    let rex = if tabs { Rex::new().ok() } else { None };
    let world = rex.as_ref().and_then(|r| World::new(r).ok());
    let mut names: Vec<&String> = reg.keys().chain(homes.keys()).collect();
    names.sort();
    names.dedup();
    let mut rows = Vec::new();
    for name in names {
        let (kind, path, mut root) = match homes.get(name) {
            Some(home) => (
                "home",
                home.config_path.clone(),
                home.root.clone().unwrap_or_default(),
            ),
            None => {
                let entry = reg.get(name).cloned().unwrap_or(Value::Null);
                let text = |key| text_or(entry.get(key), "").to_string();
                let path = registered_config(&entry)
                    .or_else(|| Some(text("config")).filter(|c| !c.is_empty()))
                    .unwrap_or_else(|| repo_config_path(&text("root")));
                let kind = if basename(&dirname(&path)) == CONFIG_DIR {
                    "repo"
                } else {
                    "home"
                };
                (kind, path, text("root"))
            }
        };
        let state = read_project_state(&join(
            &join(&state_home(), "projects"),
            &(name.clone() + ".json"),
        ))?;
        let mut cfg_ok = is_file(&path);
        let mut crew = Vec::new();
        let mut tab = Value::Null;
        if cfg_ok {
            match Project::load(&path) {
                Ok(project) => {
                    crew = project
                        .members()
                        .iter()
                        .map(|m| m.get("name").cloned().unwrap_or(Value::Null))
                        .collect();
                    root = project.root.clone();
                    if let Some(world) = &world {
                        if let Some(t) = open_tab(&project, world) {
                            tab = json!({"session_id": t.session_id, "window_id": t.window_id,
                                         "blocks": t.blocks});
                        }
                    }
                }
                Err(_) => cfg_ok = false,
            }
        }
        let mut row = Row::new();
        row.insert("name".into(), json!(name));
        row.insert("root".into(), json!(root));
        row.insert("config".into(), json!(cfg_ok));
        row.insert("crew".into(), Value::Array(crew));
        row.insert("kind".into(), json!(kind));
        row.insert("config_path".into(), json!(path));
        row.insert(
            "updated_at".into(),
            state.get("updated_at").cloned().unwrap_or(Value::Null),
        );
        if tabs {
            row.insert("tab".into(), tab);
        }
        rows.push(row);
    }
    rows.sort_by(|a, b| updated_key(b).cmp(updated_key(a)));
    Ok(rows)
}

/// A host that was left out, and why ({"host", "reason"} in the cycle
/// keys' cache).
pub struct Skipped {
    pub host: String,
    pub reason: String,
}

/// What a host answered: its host id and rows, or why it was skipped.
type HostAnswer = std::result::Result<(Option<Value>, Vec<Row>), String>;

/// all_host_rows(rex_bin, hosts, timeout, include_local, tabs): projects of
/// this machine, then of each host that answers, every row labeled by
/// label_row(). Each host is asked in parallel; one that is down, slow
/// (past timeout) or without rex-crew is skipped, and so is one that turns
/// out to be this machine.
pub fn all_host_rows(
    rex_bin: &str,
    hosts: Option<Vec<String>>,
    timeout: f64,
    include_local: bool,
    tabs: bool,
) -> Result<(Vec<Row>, Vec<Skipped>)> {
    let mut rows: Vec<Row> = if include_local {
        local_project_rows(tabs)?
            .into_iter()
            .map(|r| label_row(r, None))
            .collect()
    } else {
        Vec::new()
    };
    let hosts: Vec<String> = hosts
        .unwrap_or_else(|| rex_hosts(rex_bin, timeout))
        .into_iter()
        .filter(|h| !is_local_host(Some(h)))
        .collect();
    if hosts.is_empty() {
        return Ok((rows, Vec::new()));
    }
    enum Answer {
        Host(usize, HostAnswer),
        Me(Option<Value>),
    }
    let (tx, rx) = mpsc::channel();
    for (i, h) in hosts.iter().enumerate() {
        let (tx, h, bin) = (tx.clone(), h.clone(), rex_bin.to_string());
        std::thread::spawn(move || {
            let answer = host_projects(&bin, &h, timeout, tabs).map_err(|e| e.to_string());
            let _ = tx.send(Answer::Host(i, answer));
        });
    }
    {
        let (tx, bin) = (tx.clone(), rex_bin.to_string());
        std::thread::spawn(move || {
            let _ = tx.send(Answer::Me(local_host_id(&bin, timeout)));
        });
    }
    drop(tx);
    // Real time: under the test clock, mono() stands still.
    // Any --timeout: timefmt::duration() takes NaN, negatives and 1e20 (no
    // panic), and a deadline past what Instant holds is a day away.
    let now = Instant::now();
    let deadline = now
        .checked_add(crate::timefmt::duration(timeout + 3.0))
        .unwrap_or(now + Duration::from_secs(86_400));
    let mut answers: Vec<Option<HostAnswer>> = vec![None; hosts.len()];
    let mut me = None;
    let mut waiting = hosts.len() + 1;
    while waiting > 0 {
        let left = deadline.saturating_duration_since(Instant::now());
        match rx.recv_timeout(left) {
            Ok(Answer::Host(i, answer)) => answers[i] = Some(answer),
            Ok(Answer::Me(id)) => me = id,
            Err(_) => break,
        }
        waiting -= 1;
    }
    let mut skipped = Vec::new();
    for (h, answer) in hosts.iter().zip(answers) {
        let answer = answer
            .unwrap_or_else(|| Err(format!("{}: no answer within {}s", h, percent_g(timeout))));
        let (host_id, mut remote) = match answer {
            Ok(found) => found,
            Err(reason) => {
                skipped.push(Skipped {
                    host: h.clone(),
                    reason,
                });
                continue;
            }
        };
        if let (Some(id), Some(me)) = (&host_id, &me) {
            if truthy(id) && truthy(me) && py_eq(id, me) {
                // This machine, under another name or because Rex fell back
                // to the local server when the host's address didn't answer.
                skipped.push(Skipped {
                    host: h.clone(),
                    reason: format!("{}: answered as this machine", h),
                });
                continue;
            }
        }
        remote.sort_by(|a, b| updated_key(b).cmp(updated_key(a)));
        rows.extend(remote.into_iter().map(|r| label_row(r, Some(h))));
    }
    Ok((rows, skipped))
}

fn print_json(rows: Vec<Row>) {
    let rows = Value::Array(rows.into_iter().map(Value::Object).collect());
    out::print(&format!(
        "{}\n",
        jsonfmt::dumps(&rows, Shape::Pretty, false)
    ));
}

fn cmd_projects(
    named: Vec<String>,
    all_hosts: bool,
    timeout: f64,
    tabs: bool,
    as_json: bool,
) -> Result<()> {
    if all_hosts || !named.is_empty() {
        let rex_bin = find_rex()?;
        let include_local = all_hosts || named.iter().any(|h| is_local_host(Some(h)));
        let mut hosts = named.clone();
        if all_hosts {
            // Every host in `rex hosts`, plus any named one it doesn't have.
            hosts = rex_hosts(&rex_bin, timeout);
            for h in named {
                if !hosts.contains(&h) {
                    hosts.push(h);
                }
            }
        }
        let (rows, skipped) = all_host_rows(&rex_bin, Some(hosts), timeout, include_local, tabs)?;
        let mut err = String::new();
        for s in &skipped {
            err += &format!("rex-crew: skipped {}\n", s.reason);
        }
        out::eprint(&err);
        if as_json {
            print_json(rows);
            return Ok(());
        }
        let mut text = String::new();
        if rows.is_empty() {
            text += NONE_YET;
        }
        for r in &rows {
            // A row from another host may lack a field or have one of
            // another type (an older or newer rex-crew there).
            let flag = if r.get("config").is_none_or(truthy) {
                ""
            } else {
                "  (config missing)"
            };
            let crew = str_list(r.get("crew")).join(", ");
            text += &format!(
                "{:<20} {:<16} {:<4} {}  crew: {}{}\n",
                py_str(r.get("name")),
                py_str(r.get("host_name")),
                text_or(r.get("kind"), "?"),
                text_or(r.get("root"), ""),
                if crew.is_empty() { "-" } else { &crew },
                flag
            );
        }
        out::print(&text);
        return Ok(());
    }
    let rows = local_project_rows(tabs)?;
    if as_json {
        print_json(rows);
        return Ok(());
    }
    let mut text = String::new();
    if rows.is_empty() {
        text += NONE_YET;
    }
    for r in &rows {
        let flag = if r.get("config").is_some_and(truthy) {
            ""
        } else {
            "  (config missing)"
        };
        let crew: Vec<String> = match r.get("crew") {
            Some(Value::Array(c)) => c.iter().map(|n| py_str(Some(n))).collect(),
            _ => Vec::new(),
        };
        let crew = crew.join(", ");
        text += &format!(
            "{:<20} {:<4} {}  crew: {}{}\n",
            py_str(r.get("name")),
            py_str(r.get("kind")),
            py_str(r.get("root")),
            if crew.is_empty() { "-" } else { &crew },
            flag
        );
        text += &format!(
            "{:<20}      defined in {}\n",
            "",
            py_str(r.get("config_path"))
        );
    }
    out::print(&text);
    Ok(())
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP)
        .arg(Arg::flag(&["--all-hosts"]))
        .arg(Arg::opt(&["--host"]).append().metavar("HOST"))
        .arg(
            Arg::opt(&["--timeout"])
                .seconds()
                .default(Val::Num(HOST_TIMEOUT)),
        )
        .arg(Arg::flag(&["--tabs"]))
        .arg(Arg::flag(&["--json"]))
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    let result = (|| {
        let mut named = Vec::new();
        for h in args.list("host").unwrap_or_default() {
            match h.to_str() {
                Some(h) => named.push(h.to_string()),
                None => return Err(crate::crew_err!("--host isn't valid UTF-8")),
            }
        }
        cmd_projects(
            named,
            args.flag("all_hosts"),
            args.num("timeout").unwrap_or(HOST_TIMEOUT),
            args.flag("tabs"),
            args.flag("json"),
        )
    })();
    super::ended(result);
}
