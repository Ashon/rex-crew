//! `rex-crew recrew`: re-plan the crew from a plan (JSON: the crew as it
//! should be). crew.json is written, new members open as `up` opens them,
//! changed ones restart now when idle or later (the relay, or
//! `--apply-pending`), removed ones keep their pane unless --close, and a
//! new role alone is one message. The plan, the diff and the work are in
//! recrew.rs.

use std::ffi::OsStr;
use std::io::Read;

use serde_json::{json, Map, Value};

use crate::agents::cli;
use crate::args::{self, Arg, Spec};
use crate::cli::Invocation;
use crate::cmd::relay::reload_project;
use crate::cmd::send::{send_message, Status};
use crate::crew_err;
use crate::error::Result;
use crate::fsx::{strerror, FsError};
use crate::identity::{caller_identity, resolve_project};
use crate::jsonfmt::{dumps, Shape};
use crate::msglog::os_error_str;
use crate::out;
use crate::project::Project;
use crate::recrew::{
    apply_recrew, apply_recrew_pending, plan_config, recrew_diff, recrew_done_text, recrew_lines,
    recrew_pending_label, state_or_unknown, with_config, Applied,
};
use crate::relay::ensure_relay;
use crate::rex::{Rex, World};
use crate::tabs::project_window;

const USAGE: &str = "usage: rex-crew recrew [-h] [--plan FILE] [--dry-run] [--close]
                       [--apply-pending] [--json] [--force]";
const HELP: &str = "re-plan the crew from a plan: add, remove and change members; restart the
changed ones once idle

options:
  -h, --help       show this help message and exit
  --plan FILE      the crew as it should be, as JSON (- for stdin): {\"crew\":
                   [{\"name\", \"agent\", \"role\", \"effort\", \"model\", \"cwd\"}],
                   \"defaults\": {...}, \"leader\": {...}}; members it leaves out
                   are removed
  --dry-run        print what would change, and change nothing
  --close          close removed members' panes (each once it is idle)
  --apply-pending  restart (or close) the members a re-crew left busy, those
                   now idle
  --json
  --force          take a model the plan gives that Claude Code or Codex
                   doesn't seem to know, as it is
";

const NOT_A_PLAN: &str = "the plan is a JSON object with \"crew\": a list of members \
                          ({\"name\", \"agent\", \"role\", \"effort\", \"model\", \"cwd\"})";

/// Why the plan isn't JSON, in the Python's words where the golden pins
/// them (json_loads' refusals: a lone surrogate, NaN and Infinity); serde's
/// otherwise, as every native JSON error.
fn json_reason(text: &str, why: String) -> String {
    if lone_surrogate(text) {
        return "a lone surrogate".into();
    }
    // A NaN or Infinity is where serde expected a value (after a '-': an
    // invalid number); any other error that lands on one (a missing comma
    // before it) keeps serde's words.
    if !why.starts_with("expected value") && !why.starts_with("invalid number") {
        return why;
    }
    if let Err(e) = serde_json::from_str::<Value>(text) {
        let line_start: usize = text
            .split_inclusive('\n')
            .take(e.line().saturating_sub(1))
            .map(str::len)
            .sum();
        let at = line_start + e.column().saturating_sub(1);
        for start in [at.saturating_sub(1), at] {
            let rest = text.get(start..).unwrap_or("");
            for name in ["NaN", "-Infinity", "Infinity"] {
                if rest.starts_with(name) {
                    let minus = name == "Infinity" && text[..start].ends_with('-');
                    return format!(
                        "{}{} is not a number rex-crew reads",
                        if minus { "-" } else { "" },
                        name
                    );
                }
            }
        }
    }
    why
}

/// Whether a JSON string in text holds a \\u escape of a surrogate that
/// isn't half of a pair (json_text_refusal's first test).
fn lone_surrogate(text: &str) -> bool {
    let b = text.as_bytes();
    let hex = |at: usize| {
        b.get(at..at + 4)
            .and_then(|h| std::str::from_utf8(h).ok())
            .and_then(|h| u32::from_str_radix(h, 16).ok())
    };
    let (mut i, mut in_string) = (0, false);
    let mut high_end = None; // where a high surrogate's escape ended
    while i < b.len() {
        let c = b[i];
        if !in_string {
            in_string = c == b'"';
            i += 1;
            continue;
        }
        let code = if c == b'\\' && b.get(i + 1) == Some(&b'u') {
            hex(i + 2)
        } else {
            None
        };
        if let Some(end) = high_end.take() {
            let low = code.is_some_and(|c| (0xDC00..=0xDFFF).contains(&c));
            if !(low && i == end) {
                return true;
            }
            i += 6;
            continue;
        }
        match code {
            Some(code) if (0xD800..=0xDBFF).contains(&code) => {
                high_end = Some(i + 6);
                i += 6;
            }
            Some(code) if (0xDC00..=0xDFFF).contains(&code) => return true,
            Some(_) => i += 6,
            None if c == b'\\' => i += 2,
            None => {
                in_string = c != b'"';
                i += 1;
            }
        }
    }
    high_end.is_some()
}

/// read_plan(path): the plan, from a file or stdin ("-").
fn read_plan(path: &OsStr) -> Result<Map<String, Value>> {
    let shown = path.to_string_lossy();
    let mut raw = Vec::new();
    let read = if path == "-" {
        std::io::stdin()
            .read_to_end(&mut raw)
            .map(|_| ())
            .map_err(|e| format!("[Errno {}] {}", e.raw_os_error().unwrap_or(0), strerror(&e)))
    } else {
        std::fs::read(path).map(|b| raw = b).map_err(|err| {
            os_error_str(&FsError {
                path: shown.to_string(),
                err,
            })
        })
    };
    if let Err(why) = read {
        return Err(crew_err!("can't read the plan {}: {}", shown, why));
    }
    let text = String::from_utf8(raw).map_err(|_| crew_err!("the plan isn't valid UTF-8"))?;
    let plan = crate::jsonfmt::loads(&text)
        .map_err(|why| crew_err!("the plan is not valid JSON: {}", json_reason(&text, why)))?;
    match plan {
        Value::Object(plan) if plan.get("crew").is_some_and(Value::is_array) => Ok(plan),
        _ => Err(crew_err!("{}", NOT_A_PLAN)),
    }
}

fn status_word(status: &Status) -> &'static str {
    match status {
        Status::Delivered => "delivered",
        Status::Mailed(_) => "mailed",
        Status::Pending(_) => "pending",
        Status::Outbox(_) => "outbox",
    }
}

fn print_json(value: &Value) {
    out::print(&format!("{}\n", dumps(value, Shape::Pretty, false)));
}

struct Ask {
    plan: Option<std::ffi::OsString>,
    dry_run: bool,
    close: bool,
    apply_pending: bool,
    json: bool,
    force: bool,
}

/// `recrew --apply-pending`.
fn apply_pending(project: &mut Project, sender: &str, rex: &Rex, ask: &Ask) -> Result<()> {
    let (done, waiting, tell) = {
        let mut locked = project.lock()?;
        let world = World::new(rex)?;
        let applied = apply_recrew_pending(rex, &mut locked, &world)?;
        locked.save_state()?;
        applied
    };
    for (name, text) in tell {
        send_message(project, sender, &[name], &text, false)?;
    }
    ensure_relay(project, Some(&rex.bin), true)?;
    if ask.json {
        let done: Vec<Value> = done.iter().map(|d| d.json()).collect();
        print_json(&json!({"done": done, "pending": waiting}));
        return Ok(());
    }
    let mut lines = Vec::new();
    for d in &done {
        let fresh = if d.fresh() { " (new session)" } else { "" };
        lines.push(format!("{}{}", recrew_done_text(d), fresh));
    }
    for w in &waiting {
        let name = w.get("name").and_then(Value::as_str).unwrap_or("");
        let action = w.get("action").cloned().unwrap_or(Value::Null);
        let state = crate::cmd::log::py_str(w.get("state"));
        lines.push(format!(
            "still pending: {} {} (now {})",
            recrew_pending_label(project, name, &action)?,
            name,
            state
        ));
    }
    if done.is_empty() && waiting.is_empty() {
        lines.push("nothing pending".into());
    }
    out::print(&format!("{}\n", lines.join("\n")));
    Ok(())
}

/// The result as `recrew --json` prints it: apply_recrew's keys in the
/// Python's order, then told and the diff.
fn applied_json(res: &Applied, notes: &[String], told: &[Value], diff: &Value) -> Value {
    let mut out = Map::new();
    out.insert("restarted".into(), json!(res.restarted));
    out.insert("stopped".into(), json!(res.stopped));
    out.insert("exited".into(), json!(res.exited));
    out.insert("pending".into(), json!(res.pending));
    out.insert("opened".into(), json!(res.opened));
    out.insert("started".into(), json!(res.started));
    out.insert("closed".into(), json!(res.closed));
    out.insert("left_open".into(), json!(res.left_open));
    out.insert("orphaned".into(), json!(res.orphaned));
    let mut all = notes.to_vec();
    all.extend(res.notes.iter().cloned());
    out.insert("notes".into(), json!(all));
    out.insert("told".into(), json!(told));
    out.insert("diff".into(), diff.clone());
    Value::Object(out)
}

/// The result as text.
fn applied_lines(
    project: &Project,
    res: &Applied,
    notes: &[String],
    told: &[Value],
) -> Result<Vec<String>> {
    let field = |v: &Value, key: &str| crate::cmd::log::py_str(v.get(key));
    let mut lines = vec![format!("re-crew {}:", project.name)];
    for r in &res.restarted {
        let fresh = if r.get("fresh").and_then(Value::as_bool) == Some(true) {
            " (new session)"
        } else {
            ""
        };
        lines.push(format!("  restarted {}{}", field(r, "name"), fresh));
    }
    for name in &res.stopped {
        lines.push(format!(
            "  stopped {}'s agent: a plain shell pane now",
            name
        ));
    }
    for name in &res.exited {
        lines.push(format!(
            "  the old agent of {} has exited: a plain shell pane now",
            name
        ));
    }
    for name in &res.opened {
        lines.push(format!("  opened {}", name));
    }
    for t in told {
        lines.push(format!(
            "  told {} about its new role ({})",
            field(t, "name"),
            field(t, "status")
        ));
    }
    for name in &res.closed {
        lines.push(format!("  closed {}'s pane", name));
    }
    for lo in &res.left_open {
        lines.push(format!(
            "  {}'s pane {} is left open: {}",
            field(lo, "name"),
            field(lo, "block_id"),
            field(lo, "why")
        ));
    }
    for p in &res.pending {
        let name = field(p, "name");
        let action = p.get("action").cloned().unwrap_or(Value::Null);
        lines.push(format!(
            "  {} pending: {} (now {}); `{} recrew --apply-pending` or the relay does it once \
             idle",
            recrew_pending_label(project, &name, &action)?,
            name,
            field(p, "state"),
            cli(project)
        ));
    }
    for o in &res.orphaned {
        lines.push(format!(
            "  held for {} (removed), from {}: {}",
            field(o, "to"),
            field(o, "from"),
            field(o, "text")
        ));
    }
    for n in notes.iter().chain(res.notes.iter()) {
        lines.push(format!("  note: {}", n));
    }
    Ok(lines)
}

/// cmd_recrew(args).
fn cmd_recrew(inv: &Invocation, ask: &Ask) -> Result<()> {
    let mut project = resolve_project(super::project_arg(inv)?)?;
    let sender = caller_identity(&project)?;
    let rex = match Rex::new() {
        Ok(rex) => Ok(rex),
        Err(e) if ask.apply_pending => return Err(e),
        Err(e) => Err(e.to_string()),
    };
    if ask.apply_pending {
        let Ok(rex) = &rex else {
            return Ok(()); // not reached: returned above
        };
        return apply_pending(&mut project, &sender, rex, ask);
    }
    // `if not args.plan`: an empty --plan is none.
    let Some(path) = ask.plan.as_deref().filter(|p| !p.is_empty()) else {
        return Err(crew_err!(
            "give the new crew with --plan FILE (- for stdin), or --apply-pending"
        ));
    };
    let plan = read_plan(path)?;
    let (mut res, diff, notes) = {
        let mut locked = project.lock()?;
        // crew.json as it is now (another `set`, `add` or re-crew may have
        // written it since this command started): the plan goes on top.
        let fresh = reload_project(&locked)?;
        locked.config = fresh.config;
        locked.config_path = fresh.config_path;
        locked.read_as = fresh.read_as;
        let (mut cfg, notes) = plan_config(&locked, &plan, ask.dry_run, ask.force)?;
        let diff = recrew_diff(&locked, &mut cfg)?;
        let mut world = match &rex {
            Ok(rex) => Some(World::new(rex)?),
            Err(_) => None,
        };
        let mut states = Map::new();
        let mut names: Vec<String> = Vec::new();
        for v in diff
            .get("removed")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
        {
            names.push(crate::cmd::log::py_str(Some(v)));
        }
        for v in diff
            .get("changed")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
        {
            names.push(crate::cmd::log::py_str(v.get("name")));
        }
        for name in names {
            let state = state_or_unknown(rex.as_ref().ok(), world.as_ref(), &mut locked, &name)?;
            states.insert(name, Value::String(state));
        }
        if ask.dry_run {
            if ask.json {
                print_json(&json!({"diff": diff, "states": states, "notes": notes,
                                   "dry_run": true}));
            } else {
                let new = with_config(&locked, &mut cfg);
                let lines = recrew_lines(&new, &diff, &states, &notes, true)?;
                out::print(&format!("{}\n", lines.join("\n")));
            }
            return Ok(());
        }
        let res = apply_recrew(
            rex.as_ref().ok(),
            &mut locked,
            world.as_mut(),
            cfg,
            &diff,
            ask.close,
        )?;
        locked.save_state()?;
        (res, diff, notes)
    };
    let mut told = Vec::new();
    for (name, text) in std::mem::take(&mut res.tell) {
        match send_message(
            &mut project,
            &sender,
            std::slice::from_ref(&name),
            &text,
            false,
        ) {
            Ok(results) => {
                for (target, status) in results {
                    told.push(json!({"name": target, "status": status_word(&status)}));
                }
            }
            Err(e) => res
                .notes
                .push(format!("couldn't tell {} about its role: {}", name, e)),
        }
    }
    match &rex {
        Err(offline) => res.notes.push(offline.clone()),
        Ok(rex) => {
            if project_window(&project, &World::new(rex)?).is_some() {
                // No tab, no panes to deliver to: a relay would only stop again.
                ensure_relay(&mut project, Some(&rex.bin), true)?;
            }
        }
    }
    if ask.json {
        print_json(&applied_json(&res, &notes, &told, &diff));
        return Ok(());
    }
    let lines = applied_lines(&project, &res, &notes, &told)?;
    out::print(&format!("{}\n", lines.join("\n")));
    Ok(())
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP)
        .arg(Arg::opt(&["--plan"]).metavar("FILE"))
        .arg(Arg::flag(&["--dry-run"]))
        .arg(Arg::flag(&["--close"]))
        .arg(Arg::flag(&["--apply-pending"]))
        .arg(Arg::flag(&["--json"]))
        .arg(Arg::flag(&["--force"]))
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    let ask = Ask {
        plan: args.text("plan").map(OsStr::to_os_string),
        dry_run: args.flag("dry_run"),
        close: args.flag("close"),
        apply_pending: args.flag("apply_pending"),
        json: args.flag("json"),
        force: args.flag("force"),
    };
    super::ended(cmd_recrew(inv, &ask));
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lone_surrogates() {
        for (text, lone) in [
            (r#"{"a": "\ud800"}"#, true),
            (r#"{"a": "\udc00"}"#, true),
            (r#"{"a": "\ud800x"}"#, true),
            (r#"{"a": "\ud800A"}"#, true),
            (r#"{"\ud800": 1}"#, true),
            (r#"{"a": "😀"}"#, false),
            (r#"{"a": "\\ud800"}"#, false),
            (r#"{"a": "é \" \\"}"#, false),
            (r#"{"a": "ok"}"#, false),
        ] {
            assert_eq!(lone_surrogate(text), lone, "{}", text);
        }
    }

    #[test]
    fn json_reasons() {
        let reason = |text: &str| match crate::jsonfmt::loads(text) {
            Err(why) => json_reason(text, why),
            Ok(_) => "ok".into(),
        };
        assert_eq!(
            reason(r#"{"crew": [{"name": "dev", "role": "\ud800"}]}"#),
            "a lone surrogate"
        );
        assert_eq!(
            reason(r#"{"effort": NaN}"#),
            "NaN is not a number rex-crew reads"
        );
        assert_eq!(
            reason("{\"a\":\n Infinity}"),
            "Infinity is not a number rex-crew reads"
        );
        assert_eq!(
            reason(r#"{"a": -Infinity}"#),
            "-Infinity is not a number rex-crew reads"
        );
        assert_eq!(
            reason(r#"{"a": [1, NaN]}"#),
            "NaN is not a number rex-crew reads"
        );
        assert!(!reason(r#"{"crew": [}"#).contains("rex-crew reads"));
        assert!(reason(r#"{"a": "x" NaN}"#).starts_with("expected `,` or `}`"));
    }
}
