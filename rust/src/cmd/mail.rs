//! `rex-crew mail`: the leader's mailbox, the crew's reports in order.
//! Reading one marks it read, under the mailbox's own lock (M), which the
//! Python takes for the same file the same way.

use std::ffi::OsStr;
use std::fs::{File, OpenOptions};

use serde_json::{json, Map, Value};

use crate::agents::cli;
use crate::args::{self, Arg, Spec, Val};
use crate::cli::{shown, Invocation};
use crate::crew_err;
use crate::error::Result;
use crate::fsx::{makedirs_named, write_json, FsError};
use crate::jsonfmt::{dumps, Shape};
use crate::mail::{mail_path, mail_state, mail_state_path, parse_mail_line};
use crate::out;
use crate::paths::dirname;
use crate::project::{project_file, Project};
use crate::pyrepr::truthy;

use super::log::{last, py_str, short};

const USAGE: &str = "usage: rex-crew mail [-h] [-n LINES] [--json] [{list,next,read,all}] [id]";
const HELP: &str = "read the leader's mailbox: the crew's reports, in order

positional arguments:
  {list,next,read,all}  list (default): unread messages; next: print the
                        oldest unread one and mark it read; read ID: one
                        message by number; all: the history
  id                    the message number for `read`

options:
  -h, --help            show this help message and exit
  -n LINES, --lines LINES
                        messages `all` shows (0: all)
  --json
";

pub type Message = Map<String, Value>;

/// mail_lock(project): the mailbox's own lock, held until the File goes.
/// Taken alone or inside the project's lock, never the other way around.
pub fn mail_lock(project: &Project) -> std::result::Result<File, FsError> {
    let path = project_file(&project.name, ".mail.lock");
    let failed = |err| FsError {
        path: path.clone(),
        err,
    };
    makedirs_named(&dirname(&path))?;
    // open(path, "a"), as the Python opens it.
    let file = OpenOptions::new()
        .append(true)
        .create(true)
        .open(&path)
        .map_err(failed)?;
    file.lock().map_err(failed)?;
    Ok(file)
}

/// A message's number. parse_mail_line() kept only whole ones.
pub fn seq(msg: &Message) -> i128 {
    whole(&msg["seq"]).unwrap_or(0)
}

pub fn whole(v: &Value) -> Option<i128> {
    v.as_i64()
        .map(i128::from)
        .or_else(|| v.as_u64().map(i128::from))
}

/// read_mail(project): every message in the mailbox, oldest first.
pub fn read_mail(project: &Project) -> std::result::Result<Vec<Message>, FsError> {
    let path = mail_path(project);
    let bytes = match std::fs::read(&path) {
        Ok(bytes) => bytes,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(Vec::new()),
        Err(err) => return Err(FsError { path, err }),
    };
    let mut found: Vec<Message> = bytes
        .split(|b| *b == b'\n')
        .filter_map(parse_mail_line)
        .collect();
    found.sort_by_key(seq);
    Ok(found)
}

/// `int(st.get("upto") or 0)`, once mail_state() has cleaned st.
fn upto(st: &Message) -> i128 {
    st.get("upto").and_then(whole).unwrap_or(0)
}

fn extra(st: &Message) -> Vec<i128> {
    match st.get("extra") {
        Some(Value::Array(a)) => a.iter().filter_map(whole).collect(),
        _ => Vec::new(),
    }
}

/// mail_is_read(st, seq).
pub fn is_read(st: &Message, seq: i128) -> bool {
    seq <= upto(st) || extra(st).contains(&seq)
}

/// A whole number as JSON holds it.
pub fn number(n: i128) -> Value {
    match (i64::try_from(n), u64::try_from(n)) {
        (Ok(i), _) => json!(i),
        (_, Ok(u)) => json!(u),
        _ => json!(if n < 0 { i64::MIN } else { i64::MAX }),
    }
}

/// mark_mail_read(st, seq): "upto" moves over every number read in a row;
/// the ones read ahead of it wait in "extra".
fn mark_read(st: &mut Message, seq: i128) {
    let mut upto = upto(st);
    let mut ahead = extra(st);
    ahead.push(seq);
    while ahead.contains(&(upto + 1)) {
        upto += 1;
    }
    ahead.retain(|e| *e > upto);
    ahead.sort_unstable();
    ahead.dedup();
    let reads = st.get("reads").and_then(whole).unwrap_or(0) + 1;
    st.insert("upto".to_string(), number(upto));
    st.insert(
        "extra".to_string(),
        Value::Array(ahead.into_iter().map(number).collect()),
    );
    st.insert("reads".to_string(), number(reads));
}

/// take_mail(project, ident): the oldest unread message (or the one
/// numbered, or with the id, ident), marked read; and how many are unread
/// after it.
fn take_mail(project: &Project, ident: Option<&OsStr>) -> Result<(Option<Message>, usize)> {
    let _lock = mail_lock(project)?;
    let mut st = mail_state(project);
    let msgs = read_mail(project)?;
    let pick = match ident {
        None => msgs.iter().find(|m| !is_read(&st, seq(m))),
        Some(ident) => {
            // str(ident).lstrip("#"); a word that isn't UTF-8 names nothing.
            let key = ident.to_str().map(|t| t.trim_start_matches('#'));
            let found = msgs.iter().find(|m| {
                key.is_some_and(|key| {
                    seq(m).to_string() == key || m.get("id").and_then(Value::as_str) == Some(key)
                })
            });
            if found.is_none() {
                return Err(crew_err!(
                    "no message {} in the mailbox (`rex-crew mail all` lists them)",
                    shown(ident)
                ));
            }
            found
        }
    };
    if let Some(pick) = pick.filter(|m| !is_read(&st, seq(m))) {
        mark_read(&mut st, seq(pick));
        write_json(&mail_state_path(project), &Value::Object(st.clone()))?;
    }
    let left = msgs.iter().filter(|m| !is_read(&st, seq(m))).count();
    Ok((pick.cloned(), left))
}

/// "%-4s" % text.
fn padded(text: &str) -> String {
    format!(
        "{}{}",
        text,
        " ".repeat(4usize.saturating_sub(text.chars().count()))
    )
}

/// mail_header(msg).
fn header(msg: &Message) -> String {
    let sent = match msg.get("sent_at").filter(|s| truthy(s)) {
        Some(sent) => format!(" (sent {})", py_str(Some(sent))),
        None => String::new(),
    };
    format!(
        "[from {}] #{} {}{}",
        py_str(msg.get("from")),
        py_str(msg.get("seq")),
        py_str(msg.get("at")),
        sent
    )
}

/// One line of a list: "#12   2026-01-01T00:00:00Z dev: the text".
fn row(msg: &Message) -> String {
    format!(
        "#{} {} {}: {}",
        padded(&py_str(msg.get("seq"))),
        py_str(msg.get("at")),
        py_str(msg.get("from")),
        short(msg.get("text"), 100)
    )
}

fn pretty(value: &Value) -> String {
    format!("{}\n", dumps(value, Shape::Pretty, false))
}

fn mail(inv: &Invocation, args: &args::Args) -> Result<()> {
    let project = super::resolve(inv)?;
    let action = args
        .text("action")
        .and_then(OsStr::to_str)
        .unwrap_or("list");
    let json = args.flag("json");
    let cli = cli(&project);
    if action == "next" || action == "read" {
        let ident = args.text("id").filter(|id| !id.is_empty());
        if action == "read" && ident.is_none() {
            return Err(crew_err!(
                "which message? `{} mail read NUMBER` (`{} mail all` lists them)",
                cli,
                cli
            ));
        }
        let (msg, left) = take_mail(&project, ident.filter(|_| action == "read"))?;
        if json {
            let message = msg.map_or(Value::Null, Value::Object);
            out::print(&pretty(&json!({"message": message, "unread": left})));
            return Ok(());
        }
        let Some(msg) = msg else {
            out::print("no unread mail\n");
            return Ok(());
        };
        let text = match msg.get("text").filter(|t| truthy(t)) {
            Some(text) => py_str(Some(text)),
            None => String::new(),
        };
        let more = if left > 0 {
            format!(
                "({} more unread: handle this one, then run `{} mail next`)",
                left, cli
            )
        } else {
            "(no more unread mail)".to_string()
        };
        out::print(&format!("{}\n{}\n\n{}\n", header(&msg), text, more));
        return Ok(());
    }
    if action == "all" {
        let st = mail_state(&project);
        let msgs = read_mail(&project)?;
        let msgs = last(&msgs, args.int("lines").unwrap_or(50));
        if json {
            let list = msgs
                .iter()
                .map(|m| {
                    let mut m = m.clone();
                    m.insert("read".to_string(), json!(is_read(&st, seq(&m))));
                    Value::Object(m)
                })
                .collect();
            out::print(&pretty(&Value::Array(list)));
            return Ok(());
        }
        let mut text = String::new();
        if msgs.is_empty() {
            text.push_str("the mailbox is empty\n");
        }
        for m in msgs {
            let mark = if is_read(&st, seq(m)) { " " } else { "*" };
            text.push_str(&format!("{} {}\n", mark, row(m)));
        }
        out::print(&text);
        return Ok(());
    }
    let st = mail_state(&project);
    let unread: Vec<Message> = read_mail(&project)?
        .into_iter()
        .filter(|m| !is_read(&st, seq(m)))
        .collect();
    if json {
        let messages: Vec<Value> = unread
            .iter()
            .map(|m| {
                let field = |key: &str| m.get(key).cloned().unwrap_or(Value::Null);
                json!({
                    "seq": field("seq"),
                    "id": field("id"),
                    "at": field("at"),
                    "from": field("from"),
                    "preview": short(m.get("text"), 100),
                })
            })
            .collect();
        out::print(&pretty(
            &json!({"unread": unread.len(), "messages": messages}),
        ));
        return Ok(());
    }
    if unread.is_empty() {
        out::print(&format!(
            "no unread mail (`{} mail all` shows the history)\n",
            cli
        ));
        return Ok(());
    }
    let mut text = format!(
        "{} unread (oldest first; `{} mail next` reads one):\n",
        unread.len(),
        cli
    );
    for m in &unread {
        text.push_str(&format!("  {}\n", row(m)));
    }
    out::print(&text);
    Ok(())
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP)
        .arg(
            Arg::pos("action")
                .maybe()
                .choices(&["list", "next", "read", "all"]),
        )
        .arg(Arg::pos("id").maybe())
        .arg(Arg::opt(&["-n", "--lines"]).int().default(Val::Int(50)))
        .arg(Arg::flag(&["--json"]))
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    super::ended(mail(inv, &args));
}

#[cfg(test)]
mod tests {
    use super::*;

    fn state(text: &str) -> Message {
        serde_json::from_str(text).unwrap()
    }

    #[test]
    fn marks_as_the_python_marks() {
        let mut st = state(r#"{"notice": 3, "upto": 2, "extra": [5, 4]}"#);
        mark_read(&mut st, 7);
        assert_eq!(
            Value::Object(st.clone()),
            json!({"notice": 3, "upto": 2, "extra": [4, 5, 7], "reads": 1})
        );
        mark_read(&mut st, 3);
        assert_eq!(
            Value::Object(st.clone()),
            json!({"notice": 3, "upto": 5, "extra": [7], "reads": 2})
        );
        let mut st = Message::new();
        mark_read(&mut st, 1);
        assert_eq!(
            Value::Object(st),
            json!({"upto": 1, "extra": [], "reads": 1})
        );
    }

    #[test]
    fn read_or_not() {
        let st = state(r#"{"upto": 2, "extra": [5]}"#);
        let read: Vec<bool> = (1..=6).map(|n| is_read(&st, n)).collect();
        assert_eq!(read, [true, true, false, false, true, false]);
    }
}
