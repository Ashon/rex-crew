//! `rex-crew status`: each member's pane and what its agent is doing. On the
//! way it learns the agents' sessions and launch settings, retries pending
//! messages, writes the snapshot the status line reads and starts the relay.

use std::collections::BTreeSet;

use serde_json::{json, Map, Value};

use crate::agents::{cli, padded};
use crate::args::{self, Arg, Spec};
use crate::cli::Invocation;
use crate::cmd::log::py_str;
use crate::error::Result;
use crate::fsx::FsError;
use crate::jsonfmt::{dumps, Shape};
use crate::msglog::{flush_pending, outbox_files};
use crate::out;
use crate::project::{Project, SETTINGS};
use crate::pyrepr::{short, truthy};
use crate::relay::{ensure_relay, relay_lock_path, relay_running};
use crate::rex::{Rex, World};
use crate::rexconf::{rex_config_path, rex_loader_problem};
use crate::rows::{member_rows, remember_launched, row_state, Row, QUIET_STATES};
use crate::sessions::sync_sessions;
use crate::snapshot::{unread, write_snapshot};
use crate::tabs::project_window;

const USAGE: &str = "usage: rex-crew status [-h] [--json] [--tasks]";
const HELP: &str = "show each member's pane and what its agent is doing

options:
  -h, --help  show this help message and exit
  --json
  --tasks     also a line for each background shell and subagent a Claude Code
              member runs: what it is, its title and for how long
";

/// collect_status(rex, project).
fn collect_status(rex: &Rex, project: &mut Project) -> Result<Map<String, Value>> {
    let world = World::new(rex)?;
    {
        let mut locked = project.lock()?;
        if sync_sessions(rex, &mut locked, &world)? {
            locked.save_state()?;
        }
        flush_pending(rex, &locked, &world)?;
    }
    let mut learned = Vec::new();
    let rows = member_rows(rex, project, &world, Some(&mut learned))?;
    remember_launched(project, learned)?;
    let place = project_window(project, &world);
    if let Some((_, window)) = &place {
        write_snapshot(project, &rows, window)?;
        ensure_relay(project, Some(&rex.bin), true)?;
    }
    let relay = relay_running(project).map_err(|err| FsError {
        path: relay_lock_path(project),
        err,
    })?;
    let (session, window) = place.unwrap_or((Value::Null, Value::Null));
    let mut status = Map::new();
    status.insert("project".into(), json!(project.name));
    status.insert("root".into(), json!(project.root));
    status.insert("window_id".into(), window);
    status.insert("session_id".into(), session);
    status.insert("relay".into(), json!(relay));
    status.insert("outbox".into(), json!(outbox_files(project).len()));
    status.insert("mail".into(), json!(unread(project)?));
    status.insert(
        "members".into(),
        Value::Array(rows.into_iter().map(Value::Object).collect()),
    );
    Ok(status)
}

/// "%s" % value where the Python has `value or default`.
fn text_or(value: Option<&Value>, default: &str) -> String {
    match value.filter(|v| truthy(v)) {
        Some(value) => py_str(Some(value)),
        None => default.to_string(),
    }
}

/// setting_cell(setting): an effort or model for the status table: the
/// value, and where it comes from unless the member set it itself.
fn setting_cell(setting: Option<&Value>) -> String {
    let get = |key: &str| setting.and_then(|s| s.get(key));
    if let Some(running) = get("running") {
        // Changed, not yet restarted.
        return format!(
            "{}, {} until restart",
            text_or(get("value"), "-"),
            text_or(Some(running), "default")
        );
    }
    let Some(value) = get("value").filter(|v| truthy(v)) else {
        return "-".to_string();
    };
    let tag = match get("source").and_then(Value::as_str) {
        Some("defaults") => "defaults",
        Some("machine") => "machine",
        Some("user default") => "user",
        _ => "",
    };
    let value = py_str(Some(value));
    if tag.is_empty() {
        value
    } else {
        format!("{} ({})", value, tag)
    }
}

/// One line of the table: "%-12s %-9s %-8s %-9s %-16s %-14s %s".
fn table_line(cells: [&str; 8]) -> String {
    format!(
        "{} {} {} {} {} {} {} {}",
        padded(cells[0], 12),
        padded(cells[1], 9),
        padded(cells[2], 8),
        padded(cells[3], 9),
        padded(cells[4], 16),
        padded(cells[5], 14),
        padded(cells[6], 24),
        cells[7]
    )
}

/// runs_cell(model): the model a pane actually runs (RUNS), "-" when it
/// isn't known; " *" when its setting starts a newer one now (stale), " ~"
/// when it was switched inside the session.
fn runs_cell(model: Option<&Value>) -> String {
    let Some(runs) = model.and_then(|m| m.get("runs")) else {
        return "-".to_string();
    };
    let name = crate::models::short(runs);
    if runs.get("newest").is_some() {
        format!("{} *", name)
    } else if runs.get("switched").is_some_and(truthy) {
        format!("{} ~", name)
    } else {
        name
    }
}

/// A member's DETAIL: what its agent says, else its role, with what waits
/// in front.
fn detail(r: &Row) -> String {
    let get = |key: &str| r.get(key).filter(|v| truthy(v));
    let mut detail = get("msg").or_else(|| get("role")).cloned();
    let shown = |detail: &Option<Value>| text_or(detail.as_ref(), "");
    let tasks = get("background").and_then(Value::as_u64).unwrap_or(0);
    let quiet = r
        .get("state")
        .and_then(Value::as_str)
        .is_some_and(|state| QUIET_STATES.contains(&state));
    // What the restart waits for, below, says it already.
    let waits_for_tasks = get("recrew_pending").is_some() && quiet && tasks > 0;
    if tasks > 0 && !waits_for_tasks {
        // "2 shells still running" would only say it again.
        let msg = get("msg").and_then(Value::as_str);
        if quiet && msg.is_some_and(crate::rex::tasks_left) {
            detail = get("role").cloned();
        }
        detail = Some(json!(format!(
            "[{}] {}",
            crate::tasks::counted(tasks),
            shown(&detail)
        )));
    }
    if r.get("state_reported") == Some(&Value::Bool(false)) {
        detail = Some(json!(format!(
            "[agent reports no state] {}",
            shown(&detail)
        )));
    }
    if let Some(pending) = get("pending") {
        detail = Some(json!(format!(
            "[{} pending] {}",
            py_str(Some(pending)),
            shown(&detail)
        )));
    }
    if let Some(model) = get("model_failed") {
        detail = Some(json!(format!(
            "[model failed: {}] {}",
            py_str(Some(model)),
            shown(&detail)
        )));
    }
    if let Some(wait) = get("recrew_pending") {
        let why = if !waits_for_tasks {
            "re-crew".to_string()
        } else {
            // 18: with ", +9]" it still fits in the 60 columns below.
            match crate::tasks::named(r.get("tasks"), tasks, 18) {
                Some(named) => format!("background tasks: {}", named),
                None => "background tasks".to_string(),
            }
        };
        detail = Some(json!(format!(
            "[{} pending: {}] {}",
            py_str(Some(wait)),
            why,
            shown(&detail)
        )));
    }
    // short(detail, 60): text on one line; anything else as Python shows it.
    short(&shown(&detail), 60)
}

fn status(inv: &Invocation, as_json: bool, show_tasks: bool) -> Result<()> {
    let rex = Rex::new()?;
    let mut project = super::resolve(inv)?;
    let mut status = collect_status(&rex, &mut project)?;
    let problem = rex_loader_problem(&rex_config_path());
    if as_json {
        if let Some(problem) = problem {
            status.insert("warnings".into(), json!([problem]));
        }
        out::print(&format!(
            "{}\n",
            dumps(&Value::Object(status), Shape::Pretty, false)
        ));
        return Ok(());
    }
    let tab = match status.get("window_id").filter(|w| truthy(w)) {
        Some(window) => py_str(Some(window)),
        None => format!("not open (run `rex-crew open {}`)", project.name),
    };
    let relay = status.get("relay") == Some(&Value::Bool(true));
    let outbox = status.get("outbox").and_then(Value::as_u64).unwrap_or(0);
    let mut lines = vec![
        format!("project {}  root {}", project.name, project.root),
        format!(
            "tab {}  relay {}{}",
            tab,
            if relay { "running" } else { "stopped" },
            if outbox > 0 {
                format!("  outbox {} waiting", outbox)
            } else {
                String::new()
            }
        ),
    ];
    let mail = status.get("mail").and_then(Value::as_i64).unwrap_or(0);
    if mail != 0 {
        lines.push(format!(
            "leader mail: {} unread (`{} mail next`)",
            mail,
            cli(&project)
        ));
    }
    lines.push(table_line([
        "NAME", "AGENT", "PANE", "STATE", "EFFORT", "MODEL", "RUNS", "DETAIL",
    ]));
    let rows: Vec<&Row> = match status.get("members") {
        Some(Value::Array(rows)) => rows.iter().filter_map(Value::as_object).collect(),
        _ => Vec::new(),
    };
    let mut sources = BTreeSet::new();
    let mut stale = BTreeSet::new();
    let mut switched = false;
    for r in &rows {
        let text = |key: &str| py_str(r.get(key));
        lines.push(table_line([
            &text("name"),
            &text("agent"),
            &text("pane"),
            &py_str(Some(&row_state(r))),
            &setting_cell(r.get("effort")),
            &setting_cell(r.get("model")),
            &runs_cell(r.get("model")),
            &detail(r),
        ]));
        if show_tasks {
            lines.extend(crate::tasks::lines(r.get("tasks"), "    "));
        }
        if let Some(newest) = r
            .get("model")
            .and_then(|m| m.get("runs"))
            .and_then(|runs| runs.get("newest"))
        {
            let setting = r.get("model").and_then(|m| m.get("value"));
            stale.insert((
                match setting.and_then(Value::as_str).filter(|v| !v.is_empty()) {
                    Some(value) => value.to_string(),
                    None => "the default".to_string(),
                },
                newest
                    .get("id")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string(),
            ));
        }
        if r.get("model")
            .and_then(|m| m.get("runs"))
            .and_then(|runs| runs.get("switched"))
            .is_some_and(truthy)
        {
            switched = true;
        }
        for key in SETTINGS {
            let setting = r.get(key);
            let source = setting
                .and_then(|s| s.get("source"))
                .and_then(Value::as_str);
            if source == Some("user default") {
                sources.insert(setting.and_then(|s| s.get("from")).and_then(Value::as_str));
            }
        }
    }
    if !sources.is_empty() {
        // Every user default names its file.
        let files: Vec<&str> = sources.into_iter().flatten().collect();
        lines.push(format!(
            "(user) = the agent's own default, from {}; set one with `{} set effort LEVEL \
             [--for NAME]` or `{} recrew`",
            files.join(", "),
            cli(&project),
            cli(&project)
        ));
    }
    if !stale.is_empty() {
        let now: Vec<String> = stale
            .iter()
            .map(|(setting, id)| format!("{} now starts {}", setting, id))
            .collect();
        lines.push(format!(
            "* = stale: started before its model setting moved on ({}); `{} restart --stale` \
             moves it once idle, with its session",
            now.join(", "),
            cli(&project)
        ));
    }
    if switched {
        lines.push(
            "~ = switched to another model inside the session (/model); left as it is".to_string(),
        );
    }
    if let Some(problem) = problem {
        lines.push(format!("warning: {}", problem));
    }
    out::print(&format!("{}\n", lines.join("\n")));
    Ok(())
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP)
        .arg(Arg::flag(&["--json"]))
        .arg(Arg::flag(&["--tasks"]))
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    super::ended(status(inv, args.flag("json"), args.flag("tasks")));
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cells() {
        for (setting, want) in [
            (json!({"value": null, "source": "agent default"}), "-"),
            (json!({"value": "high", "source": "member"}), "high"),
            (json!({"value": "high", "source": "leader"}), "high"),
            (
                json!({"value": "high", "source": "defaults"}),
                "high (defaults)",
            ),
            (
                json!({"value": "high", "source": "user default", "from": "~/x"}),
                "high (user)",
            ),
            (
                json!({"value": "opus", "source": "machine"}),
                "opus (machine)",
            ),
            (
                json!({"value": "low", "source": "defaults", "running": "high"}),
                "low, high until restart",
            ),
            (
                json!({"value": null, "source": "agent default", "running": "high"}),
                "-, high until restart",
            ),
            (
                json!({"value": "opus", "source": "member", "running": null}),
                "opus, default until restart",
            ),
            (
                json!({"value": "opus", "source": "member", "running": ["a", 1.0, true]}),
                "opus, ['a', 1.0, True] until restart",
            ),
        ] {
            assert_eq!(setting_cell(Some(&setting)), want);
        }
    }

    #[test]
    fn details() {
        let row = |v: Value| v.as_object().cloned().unwrap_or_default();
        assert_eq!(
            detail(&row(json!({"msg": null, "role": "", "pending": 0}))),
            ""
        );
        assert_eq!(
            detail(&row(json!({"msg": " a\n b ", "role": "r", "pending": 0}))),
            "a b"
        );
        assert_eq!(
            detail(&row(json!({"msg": null, "role": "r", "pending": 2}))),
            "[2 pending] r"
        );
        assert_eq!(
            detail(&row(json!({"msg": null, "role": "r", "pending": 0,
                               "model_failed": "opsu"}))),
            "[model failed: opsu] r"
        );
        assert_eq!(
            detail(&row(
                json!({"msg": null, "role": "", "pending": 0, "state_reported": false})
            )),
            "[agent reports no state]"
        );
        assert_eq!(
            detail(&row(
                json!({"msg": "m", "pending": 1, "state_reported": false,
                               "recrew_pending": "restart", "state": "idle", "background": 2})
            )),
            "[restart pending: background tasks] [1 pending] [agent repo…"
        );
        assert_eq!(
            detail(&row(
                json!({"msg": "m", "recrew_pending": "close", "state": "working",
                               "background": 2})
            )),
            "[close pending: re-crew] [2 tasks] m"
        );
        assert_eq!(
            detail(&row(json!({"msg": "m", "state": "idle", "background": 1}))),
            "[1 task] m"
        );
        assert_eq!(
            detail(&row(
                json!({"msg": "2 shells still running", "role": "r", "state": "idle",
                               "background": 2})
            )),
            "[2 tasks] r"
        );
        assert_eq!(
            detail(&row(
                json!({"msg": "m", "recrew_pending": "restart", "state": "idle",
                               "background": 2, "tasks": [{"title": "Run it"}, {}]})
            )),
            "[restart pending: background tasks: Run it, +1] m"
        );
        assert_eq!(
            detail(&row(
                json!({"msg": null, "role": "", "recrew_pending": "restart", "state": "idle",
                               "background": 3, "tasks": [{"title": "x".repeat(99)}]})
            )),
            format!(
                "[restart pending: background tasks: {}…, +2]",
                "x".repeat(17)
            )
        );
        assert_eq!(detail(&row(json!({"msg": 5}))), "5");
        assert_eq!(
            detail(&row(json!({"msg": "x".repeat(61)}))).chars().count(),
            60
        );
    }
}
