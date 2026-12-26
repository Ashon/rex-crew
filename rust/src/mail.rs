//! What the status line and overview read of the leader's mailbox and the
//! status snapshot: last_mail_seq(), mail_state(), unread_mail_count() and
//! read_snapshot(), as bin/rex-crew reads them. Filing and taking mail come
//! with phase 3 (mailbox.rs).

use crate::fsx::read_json;
use crate::project::{project_file, Project};
use crate::pyrepr::{is_space, strip, truthy};
use crate::timefmt::wall;
use serde_json::{Map, Value};
use std::io::{Read, Seek, SeekFrom};

pub const MAIL_TAIL_CHUNK: u64 = 8192;
/// Seconds a snapshot counts as current.
pub const SNAPSHOT_FRESH: f64 = 20.0;

pub fn mail_path(project: &Project) -> String {
    project_file(&project.name, ".mail.jsonl")
}

pub fn mail_state_path(project: &Project) -> String {
    project_file(&project.name, ".mail.json")
}

pub fn snapshot_path(project: &Project) -> String {
    project_file(&project.name, ".status.json")
}

/// is_whole(v): an int as JSON has it (not a bool, not a float).
pub fn is_whole(v: &Value) -> bool {
    v.as_i64().is_some() || v.as_u64().is_some()
}

/// parse_mail_line(line): the message, or None for a line that isn't a
/// JSON object with a whole-number "seq" (one cut short by a crash).
pub fn parse_mail_line(line: &[u8]) -> Option<Map<String, Value>> {
    let text = std::str::from_utf8(line).ok()?;
    match crate::jsonfmt::loads(text).ok()? {
        Value::Object(msg) if msg.get("seq").is_some_and(is_whole) => Some(msg),
        _ => None,
    }
}

/// bytes.strip() is empty: only ASCII whitespace.
fn blank(line: &[u8]) -> bool {
    line.iter()
        .all(|b| matches!(b, b' ' | b'\t' | b'\n' | b'\r' | b'\x0b' | b'\x0c'))
}

/// int(msg["seq"]): parse_mail_line() kept only whole numbers. One past
/// i64 (a mailbox changed by hand) is still the number the next message
/// counts on from, as in the Python.
fn seq(msg: &Map<String, Value>) -> i128 {
    let seq = msg.get("seq");
    seq.and_then(Value::as_i64)
        .map(i128::from)
        .or_else(|| seq.and_then(Value::as_u64).map(i128::from))
        .unwrap_or(0)
}

/// last_mail_seq(project): the newest message's number, 0 for an empty or
/// missing mailbox, read from the end of the file. Another error opening
/// or reading it (a folder, no permission) is Err, as the Python's open()
/// raises it.
pub fn last_mail_seq(project: &Project) -> std::io::Result<i128> {
    let mut f = match std::fs::File::open(mail_path(project)) {
        Ok(f) => f,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(0),
        Err(e) => return Err(e),
    };
    if f.metadata()?.is_dir() {
        return Err(std::io::Error::from_raw_os_error(libc::EISDIR));
    }
    let mut pos = f.seek(SeekFrom::End(0))?;
    let mut buf: Vec<u8> = Vec::new();
    while pos > 0 {
        let step = MAIL_TAIL_CHUNK.min(pos);
        pos -= step;
        let mut chunk = vec![0; step as usize];
        f.seek(SeekFrom::Start(pos))?;
        f.read_exact(&mut chunk)?;
        chunk.extend_from_slice(&buf);
        buf = chunk;
        let lines: Vec<&[u8]> = buf.split(|b| *b == b'\n').collect();
        let whole = if pos == 0 { &lines[..] } else { &lines[1..] };
        for line in whole.iter().rev() {
            if !blank(line) {
                if let Some(msg) = parse_mail_line(line) {
                    return Ok(seq(&msg));
                }
            }
        }
        // The complete lines were unreadable: go further back.
        buf = if pos > 0 {
            lines[0].to_vec()
        } else {
            Vec::new()
        };
    }
    Ok(0)
}

/// mail_state(project): what the leader has read. Counts of another type
/// read as none.
pub fn mail_state(project: &Project) -> Map<String, Value> {
    let mut st = match read_json(&mail_state_path(project)) {
        Ok(Some(Value::Object(m))) => m,
        _ => return Map::new(),
    };
    for key in ["upto", "reads"] {
        if st.get(key).is_some_and(|v| !is_whole(v)) {
            st.insert(key.to_string(), Value::from(0));
        }
    }
    if let Some(extra) = st.get("extra") {
        let kept: Vec<Value> = match extra {
            Value::Array(a) => a.iter().filter(|e| is_whole(e)).cloned().collect(),
            _ => Vec::new(),
        };
        st.insert("extra".to_string(), Value::Array(kept));
    }
    st
}

/// `int(st.get(key) or 0)` once mail_state() has cleaned st.
fn count(st: &Map<String, Value>, key: &str) -> i128 {
    st.get(key).and_then(Value::as_i64).map_or(0, i128::from)
}

/// unread_mail_count(project): unread messages, without reading the whole
/// mailbox.
/// Err as last_mail_seq() gives it (the status line then shows the
/// snapshot's count).
pub fn unread_mail_count(project: &Project) -> std::io::Result<i64> {
    let st = mail_state(project);
    let last = last_mail_seq(project)?;
    let upto = count(&st, "upto").min(last);
    let read_past: i128 = st.get("extra").and_then(Value::as_array).map_or(0, |a| {
        a.iter()
            .filter_map(Value::as_i64)
            .filter(|e| upto < i128::from(*e) && i128::from(*e) <= last)
            .count() as i128
    });
    Ok((last - upto - read_past).max(0) as i64)
}

/// float(s) for a str, as far as rex-crew's files could hold one: surrounding
/// whitespace, a sign, digits with single underscores between them, a
/// point, an exponent, inf/infinity/nan. (Python also takes non-ASCII
/// digits; that is a known difference.)
pub fn py_float_str(s: &str) -> Option<f64> {
    let s = strip(s);
    let b = s.as_bytes();
    for (i, c) in b.iter().enumerate() {
        if *c == b'_'
            && !(i > 0 && b[i - 1].is_ascii_digit() && b.get(i + 1).is_some_and(u8::is_ascii_digit))
        {
            return None;
        }
    }
    let plain: String = s.chars().filter(|c| *c != '_').collect();
    if plain.is_empty() || plain.chars().any(is_space) {
        return None;
    }
    plain.parse::<f64>().ok()
}

/// float(v or 0) for what json.loads gives; None where Python raises.
pub fn py_float(v: &Value) -> Option<f64> {
    if !truthy(v) {
        return Some(0.0);
    }
    match v {
        Value::Bool(b) => Some(f64::from(u8::from(*b))),
        Value::Number(n) => n.as_f64(),
        Value::String(s) => py_float_str(s),
        _ => None,
    }
}

/// read_snapshot(project): the latest status snapshot, or None when it is
/// missing, unreadable or out of date.
pub fn read_snapshot(project: &Project) -> Option<Map<String, Value>> {
    let Ok(Some(Value::Object(snap))) = read_json(&snapshot_path(project)) else {
        return None;
    };
    let time = py_float(snap.get("time").unwrap_or(&Value::Null))?;
    let age = wall() - time;
    (0.0..=SNAPSHOT_FRESH)
        .contains(&age)
        .then(|| clean_snapshot(snap))
}

/// A snapshot's parts of another shape than write_snapshot() writes read
/// as absent: "members" keeps its objects with a string "name"; a "state"
/// that isn't a string is none; "pending", "outbox" and "mail" that aren't
/// whole numbers are 0; "background" that isn't one is absent, and "tasks"
/// keeps what tasks::clean() does.
pub fn clean_snapshot(mut snap: Map<String, Value>) -> Map<String, Value> {
    let members: Vec<Value> = match snap.remove("members") {
        Some(Value::Array(a)) => a
            .into_iter()
            .filter_map(|m| match m {
                Value::Object(mut rec) if rec.get("name").is_some_and(Value::is_string) => {
                    if rec
                        .get("state")
                        .is_some_and(|s| !s.is_null() && !s.is_string())
                    {
                        rec.insert("state".into(), Value::Null);
                    }
                    if rec.get("pending").is_some_and(|p| !is_whole(p)) {
                        rec.insert("pending".into(), Value::from(0));
                    }
                    if rec.get("background").is_some_and(|b| !is_whole(b)) {
                        rec.remove("background");
                    }
                    if let Some(tasks) = rec.get("tasks") {
                        let tasks = crate::tasks::clean(Some(tasks));
                        rec.insert("tasks".into(), Value::Array(tasks));
                    }
                    Some(Value::Object(rec))
                }
                _ => None,
            })
            .collect(),
        _ => Vec::new(),
    };
    snap.insert("members".into(), Value::Array(members));
    for key in ["outbox", "mail"] {
        if snap.get(key).is_some_and(|v| !is_whole(v)) {
            snap.insert(key.into(), Value::from(0));
        }
    }
    snap
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mail_lines() {
        for (line, want) in [
            (&b"{\"seq\": 3}"[..], Some(3)),
            (b" {\"seq\": 4, \"text\": \"x\"} ", Some(4)),
            (b"{\"seq\": \"4\"}", None),
            (b"{\"seq\": 2.5}", None),
            (b"{\"seq\": true}", None),
            (b"{\"seq\": 3", None),
            (b"[1]", None),
            (b"{\"seq\": 1, \"t\": \"\xff\"}", None),
        ] {
            assert_eq!(parse_mail_line(line).map(|m| seq(&m)), want, "{:?}", line);
        }
    }

    #[test]
    fn floats_as_python_reads_strings() {
        for (s, want) in [
            ("12", Some(12.0)),
            (" 1.5\n", Some(1.5)),
            ("1_000", Some(1000.0)),
            ("1__0", None),
            ("_1", None),
            ("1e3", Some(1000.0)),
            ("-inf", Some(f64::NEG_INFINITY)),
            ("Infinity", Some(f64::INFINITY)),
            (".5", Some(0.5)),
            ("5.", Some(5.0)),
            ("abc", None),
            ("", None),
            ("1 2", None),
        ] {
            assert_eq!(py_float_str(s), want, "{:?}", s);
        }
        assert!(py_float_str("nan").is_some_and(f64::is_nan));
        assert_eq!(py_float(&Value::Null), Some(0.0));
        assert_eq!(py_float(&Value::from("")), Some(0.0));
        assert_eq!(py_float(&Value::Bool(true)), Some(1.0));
        assert_eq!(py_float(&serde_json::json!([1])), None);
    }
}
