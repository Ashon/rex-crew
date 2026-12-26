//! A member's side work: the background shells and subagents its Claude Code
//! runs, as Rex's program_status records tell them, and how they are shown.
//!
//! Measured on Claude Code 2.1.358 (2026-12-26): a task has a record from its
//! start (a subagent sent back to work: from then) until it ends, whatever
//! its end; "updated_at" stays that start, over turns too. Nothing in it says
//! what it is but the id Claude Code gives it: "b" and 8 characters for a
//! shell (a monitor too), "a" and 16 hex digits for a subagent. An id of any
//! other shape has no kind here: it isn't guessed.

use serde_json::{json, Map, Value};

use crate::pyrepr::{printable, short, squeeze};
use crate::timefmt::{iso, parse_iso, parse_stamp, wall};

/// Columns a title gets in a list of tasks.
const TITLE_WIDTH: i64 = 60;

/// What a task is, by its id.
fn kind(id: &str) -> Option<&'static str> {
    let hex = |c: char| matches!(c, '0'..='9' | 'a'..='f');
    let base36 = |c: char| matches!(c, '0'..='9' | 'a'..='z');
    if let Some(rest) = id.strip_prefix('b') {
        return (rest.len() == 8 && rest.chars().all(base36)).then_some("shell");
    }
    let rest = id.strip_prefix('a')?;
    (rest.len() == 16 && rest.chars().all(hex)).then_some("subagent")
}

/// An agent's text for a terminal: one line, with no control characters and
/// none that only change how the rest is shown (direction overrides).
pub fn plain(text: &str) -> String {
    let text: String = text
        .chars()
        .map(|c| if c.is_control() { ' ' } else { c })
        .filter(|c| c.is_whitespace() || printable(*c))
        .collect();
    squeeze(&text)
}

/// A program_status record as a task: {id, title, kind, since}, each only
/// when it is known.
pub fn from_record(record: &Map<String, Value>) -> Value {
    let text = |key: &str| record.get(key).and_then(Value::as_str);
    let mut task = Map::new();
    if let Some(id) = text("id") {
        task.insert("id".into(), json!(plain(id)));
    }
    if let Some(title) = text("title").map(plain).filter(|t| !t.is_empty()) {
        task.insert("title".into(), json!(title));
    }
    if let Some(kind) = text("id").and_then(kind) {
        task.insert("kind".into(), json!(kind));
    }
    if let Some(since) = text("updated_at").and_then(parse_stamp) {
        task.insert("since".into(), json!(iso(since)));
    }
    Value::Object(task)
}

/// The longest running first; those with no start time last.
pub fn sort(tasks: &mut [Value]) {
    let key = |t: &Value| {
        let since = t.get("since").and_then(Value::as_str).map(str::to_string);
        (since.is_none(), since)
    };
    tasks.sort_by_key(key);
}

/// Tasks another process wrote (a snapshot, another host's answer): objects
/// with the fields used here, each a plain string; anything else is left out.
pub fn clean(tasks: Option<&Value>) -> Vec<Value> {
    let Some(Value::Array(tasks)) = tasks else {
        return Vec::new();
    };
    tasks
        .iter()
        .filter_map(Value::as_object)
        .map(|t| {
            let mut task = Map::new();
            for key in ["id", "title", "kind", "since"] {
                let text = t.get(key).and_then(Value::as_str).map(plain);
                if let Some(text) = text.filter(|t| !t.is_empty()) {
                    task.insert(key.into(), json!(text));
                }
            }
            Value::Object(task)
        })
        .collect()
}

/// What the state folder may keep of them: their kinds. A title never goes to
/// disk: a shell started without a description has its whole command there,
/// secrets included.
pub fn kinds(tasks: &Value) -> Value {
    let one = |t: &Value| match t.get("kind") {
        Some(kind) => json!({"kind": kind}),
        None => json!({}),
    };
    tasks
        .as_array()
        .map_or(json!([]), |tasks| tasks.iter().map(one).collect())
}

/// "1 task", "2 tasks".
pub fn counted(n: u64) -> String {
    format!("{} task{}", n, if n == 1 { "" } else { "s" })
}

/// The first title, cut to width, and how many more: "Run the tests, +2".
/// None when no title is known.
pub fn named(tasks: Option<&Value>, total: u64, width: i64) -> Option<String> {
    let first = tasks?
        .as_array()?
        .iter()
        .find_map(|t| t.get("title").and_then(Value::as_str))?;
    let first = short(first, width);
    Some(match total.saturating_sub(1) {
        0 => first,
        more => format!("{}, +{}", first, more),
    })
}

/// How long ago, in its two largest units: "45s", "12m", "1h05m", "2d03h".
fn elapsed(seconds: i64) -> String {
    let s = seconds.max(0);
    match s {
        0..=59 => format!("{}s", s),
        60..=3599 => format!("{}m", s / 60),
        3600..=86399 => format!("{}h{:02}m", s / 3600, s % 3600 / 60),
        _ => format!("{}d{:02}h", s / 86400, s % 86400 / 3600),
    }
}

/// For how long a task has run by now; None without a start time.
pub fn ran(task: &Value) -> Option<String> {
    let since = task.get("since").and_then(Value::as_str)?;
    Some(elapsed(wall().floor() as i64 - parse_iso(since)?))
}

/// One line per task, below its member's: kind, title, elapsed.
pub fn lines(tasks: Option<&Value>, indent: &str) -> Vec<String> {
    let Some(Value::Array(tasks)) = tasks else {
        return Vec::new();
    };
    tasks
        .iter()
        .map(|t| {
            let text = |key: &str| t.get(key).and_then(Value::as_str);
            let title = short(text("title").unwrap_or("(no title)"), TITLE_WIDTH);
            let mut line = format!(
                "{}{} {}",
                indent,
                crate::agents::padded(text("kind").unwrap_or("task"), 9),
                title
            );
            if let Some(ran) = ran(t) {
                line += &format!("  {}", ran);
            }
            line
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn kinds_by_id() {
        for (id, want) in [
            ("b5deyikff", Some("shell")),
            ("a8f6dcb1eee07e677", Some("subagent")),
            ("b1", None),
            ("b5deyikffx", None),
            ("B5deyikff", None),
            ("a8f6dcb1eee07e67z", None),
            ("aname-8f6dcb1eee07e677", None),
            ("ses_1234", None),
            ("", None),
        ] {
            assert_eq!(kind(id), want, "{:?}", id);
        }
    }

    #[test]
    fn a_record_as_a_task() {
        let task = |v: Value| from_record(v.as_object().unwrap());
        assert_eq!(
            task(
                json!({"id": "b5deyikff", "state": "working", "app": "claude-code",
                        "title": " a\tb\u{1b}[31m\u{202e}c\u{85}d ",
                        "updated_at": "2026-12-26T20:39:02.566214+09:00"})
            ),
            json!({"id": "b5deyikff", "title": "a b [31mc d", "kind": "shell",
                   "since": "2026-12-26T11:39:02Z"})
        );
        assert_eq!(
            task(json!({"id": "x", "title": "\u{200b}", "updated_at": 5})),
            json!({"id": "x"})
        );
        assert_eq!(task(json!({"id": 7, "title": [1]})), json!({}));
    }

    #[test]
    fn order_and_cleaning() {
        let mut tasks = vec![
            json!({"id": "1"}),
            json!({"id": "2", "since": "2026-01-02T00:00:00Z"}),
            json!({"id": "3", "since": "2026-01-01T00:00:00Z"}),
        ];
        sort(&mut tasks);
        let ids: Vec<_> = tasks.iter().map(|t| t["id"].as_str().unwrap()).collect();
        assert_eq!(ids, ["3", "2", "1"]);
        assert_eq!(clean(None), Vec::<Value>::new());
        assert_eq!(clean(Some(&json!("x"))), Vec::<Value>::new());
        assert_eq!(
            clean(Some(
                &json!([1, {"title": "a\nb", "kind": 5, "since": "", "more": 1}])
            )),
            [json!({"title": "a b"})]
        );
    }

    #[test]
    fn what_goes_to_disk() {
        let tasks = json!([{"id": "b5deyikff", "title": "curl -H 'Token: s3cret'",
                            "kind": "shell", "since": "x"}, {"title": "t"}, 5]);
        assert_eq!(kinds(&tasks), json!([{"kind": "shell"}, {}, {}]));
        assert_eq!(kinds(&json!("x")), json!([]));
    }

    #[test]
    fn words() {
        assert_eq!(
            (counted(1), counted(2)),
            ("1 task".into(), "2 tasks".into())
        );
        let two = json!([{"id": "1"}, {"title": "Run every one of the targeted tests"}]);
        assert_eq!(
            named(Some(&two), 2, 24).as_deref(),
            Some("Run every one of the ta…, +1")
        );
        assert_eq!(
            named(Some(&json!([{"title": "x"}])), 1, 9).as_deref(),
            Some("x")
        );
        assert_eq!(named(Some(&json!([{"id": "1"}])), 1, 9), None);
        assert_eq!(named(None, 3, 9), None);
        for (s, want) in [
            (-5, "0s"),
            (59, "59s"),
            (60, "1m"),
            (3599, "59m"),
            (3900, "1h05m"),
            (86400 * 2 + 3 * 3600, "2d03h"),
        ] {
            assert_eq!(elapsed(s), want);
        }
        assert_eq!(
            lines(Some(&json!([{"title": "x"}, {"kind": "shell"}])), "  "),
            ["  task      x", "  shell     (no title)"]
        );
        assert!(lines(None, "").is_empty());
    }
}
