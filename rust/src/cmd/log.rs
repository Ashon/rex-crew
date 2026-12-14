//! `rex-crew log`: recent crew messages.

use serde_json::{Map, Value};

use crate::args::{self, Arg, Spec, Val};
use crate::cli::Invocation;
use crate::error::Result;
use crate::fsx::FsError;
use crate::jsonfmt::{dumps, Shape};
use crate::out;
use crate::project::{project_file, Project};
use crate::pyrepr;

const USAGE: &str = "usage: rex-crew log [-h] [-n LINES] [--pending] [--json]";
const HELP: &str = "show recent crew messages

options:
  -h, --help            show this help message and exit
  -n LINES, --lines LINES
  --pending             only undelivered messages
  --json
";

/// read_log(project): the log's entries, oldest first. A line that isn't a
/// JSON object (cut short by a crash, not UTF-8) is left out.
pub fn read_log(project: &Project) -> std::result::Result<Vec<Map<String, Value>>, FsError> {
    let path = project_file(&project.name, ".log.jsonl");
    let bytes = match std::fs::read(&path) {
        Ok(bytes) => bytes,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(Vec::new()),
        Err(err) => return Err(FsError { path, err }),
    };
    Ok(bytes
        .split(|b| *b == b'\n')
        .filter_map(|line| std::str::from_utf8(line).ok())
        .filter_map(|line| match serde_json::from_str(line) {
            Ok(Value::Object(entry)) => Some(entry),
            _ => None,
        })
        .collect())
}

/// "%s" % value, for what json.loads gives: a str as it is, anything else
/// as Python shows it.
pub fn py_str(value: Option<&Value>) -> String {
    match value {
        Some(Value::String(s)) => s.clone(),
        Some(other) => pyrepr::repr(other),
        None => "None".to_string(),
    }
}

/// short(text, width): on one line, cut to width characters with "…".
pub fn short(text: Option<&Value>, width: usize) -> String {
    let text = match text {
        Some(Value::String(s)) => s.clone(),
        // From a file: shown as Python shows it.
        Some(other) if pyrepr::truthy(other) => pyrepr::repr(other),
        _ => String::new(),
    };
    let words: Vec<&str> = text
        .split(pyrepr::is_space)
        .filter(|w| !w.is_empty())
        .collect();
    let text = words.join(" ");
    if text.chars().count() <= width {
        return text;
    }
    let mut cut: String = text.chars().take(width.saturating_sub(1)).collect();
    cut.push('…');
    cut
}

/// entries[-lines:], as Python slices: the last `lines`, all of them for 0,
/// and for a negative number all but the first -lines.
pub fn last<T>(entries: &[T], lines: i64) -> &[T] {
    let len = entries.len();
    let start = if lines > 0 {
        len.saturating_sub(usize::try_from(lines).unwrap_or(usize::MAX))
    } else {
        usize::try_from(lines.unsigned_abs())
            .unwrap_or(usize::MAX)
            .min(len)
    };
    &entries[start..]
}

fn log(inv: &Invocation, lines: i64, pending: bool, json: bool) -> Result<()> {
    let project = super::resolve(inv)?;
    let mut entries = read_log(&project)?;
    let status_is =
        |e: &Map<String, Value>, word: &str| e.get("status").and_then(Value::as_str) == Some(word);
    if pending {
        entries.retain(|e| status_is(e, "pending"));
    }
    let shown = last(&entries, lines);
    if json {
        let list = Value::Array(shown.iter().cloned().map(Value::Object).collect());
        out::print(&format!("{}\n", dumps(&list, Shape::Pretty, false)));
        return Ok(());
    }
    let mut text = String::new();
    for e in shown {
        let status = if status_is(e, "delivered") {
            String::new()
        } else if status_is(e, "mailed") {
            format!("  [mail #{}]", py_str(e.get("mail")))
        } else {
            let reason = e.get("reason").map_or(String::new(), |r| py_str(Some(r)));
            format!("  [{}: {}]", py_str(e.get("status")), reason)
        };
        let at = e.get("at").map_or(String::new(), |a| py_str(Some(a)));
        text.push_str(&format!(
            "{} {} -> {}: {}{}\n",
            at,
            py_str(e.get("from")),
            py_str(e.get("to")),
            short(e.get("text"), 120),
            status
        ));
    }
    out::print(&text);
    Ok(())
}

pub fn run(inv: &Invocation) {
    let spec = Spec::new(USAGE, HELP)
        .arg(Arg::opt(&["-n", "--lines"]).int().default(Val::Int(20)))
        .arg(Arg::flag(&["--pending"]))
        .arg(Arg::flag(&["--json"]));
    let args = args::parse_or_exit(&spec, &inv.rest);
    super::ended(log(
        inv,
        args.int("lines").unwrap_or(20),
        args.flag("pending"),
        args.flag("json"),
    ));
}
