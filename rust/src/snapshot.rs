//! The status snapshot `status` and the relay write for the status line
//! (write_snapshot()); mail.rs's read_snapshot() reads it back.

use serde_json::{json, Map, Value};

use crate::error::Result;
use crate::fsx::FsError;
use crate::mail::{mail_path, snapshot_path, unread_mail_count};
use crate::msglog::outbox_files;
use crate::project::Project;
use crate::rows::{row_state, Row};
use crate::timefmt::{now_iso, wall};

/// unread_mail_count(project), its OSError as the Python's main() shows one.
pub fn unread(project: &Project) -> Result<i64> {
    unread_mail_count(project).map_err(|err| {
        FsError {
            path: mail_path(project),
            err,
        }
        .into()
    })
}

/// What write_snapshot() writes: when, the tab, what waits, and each
/// member's name, agent, one-word state, pending count and, when it has some,
/// how many tasks it runs and their kinds. Never a task's title nor the
/// agent's message ("Running CMD..."): either can be a whole command.
fn snapshot(
    rows: &[Row],
    window_id: &Value,
    at: &str,
    time: f64,
    outbox: usize,
    mail: i64,
) -> Value {
    let members: Vec<Value> = rows
        .iter()
        .map(|r| {
            let field = |key: &str| r.get(key).cloned().unwrap_or(Value::Null);
            let mut m = Map::new();
            m.insert("name".into(), field("name"));
            m.insert("agent".into(), field("agent"));
            m.insert("state".into(), row_state(r));
            m.insert("pending".into(), field("pending"));
            if let Some(n) = r.get("background") {
                m.insert("background".into(), n.clone());
            }
            if let Some(tasks) = r.get("tasks") {
                m.insert("tasks".into(), crate::tasks::kinds(tasks));
            }
            Value::Object(m)
        })
        .collect();
    let mut snap = Map::new();
    snap.insert("at".into(), json!(at));
    snap.insert("time".into(), json!(time));
    snap.insert("window_id".into(), window_id.clone());
    snap.insert("outbox".into(), json!(outbox));
    snap.insert("mail".into(), json!(mail));
    snap.insert("members".into(), Value::Array(members));
    Value::Object(snap)
}

/// write_snapshot(project, rows, window_id).
pub fn write_snapshot(project: &Project, rows: &[Row], window_id: &Value) -> Result<()> {
    let outbox = outbox_files(project).len();
    let snap = snapshot(
        rows,
        window_id,
        &now_iso(),
        wall(),
        outbox,
        unread(project)?,
    );
    Ok(crate::fsx::write_json(&snapshot_path(project), &snap)?)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::mail::clean_snapshot;

    #[test]
    fn the_reader_keeps_all_of_it() {
        let rows: Vec<Row> = [
            json!({"name": "leader", "agent": "claude", "pane": "open", "running": true,
                   "state": "working", "msg": null, "pending": 0}),
            json!({"name": "dev", "agent": "codex", "pane": "open", "running": true,
                   "state": null, "msg": "tests", "pending": 2, "background": 1,
                   "tasks": [{"id": "x", "title": "t", "kind": "shell"}]}),
            json!({"name": "sh", "agent": "shell", "pane": "missing", "running": false,
                   "state": null, "msg": null, "pending": 0}),
        ]
        .iter()
        .filter_map(|r| r.as_object().cloned())
        .collect();
        let snap = snapshot(
            &rows,
            &json!("window:1"),
            "2026-01-02T03:04:05Z",
            1767323045.0,
            1,
            2,
        );
        assert_eq!(
            crate::jsonfmt::dumps(&snap, crate::jsonfmt::Shape::Compact, false),
            "{\"at\": \"2026-01-02T03:04:05Z\", \"time\": 1767323045.0, \"window_id\": \"window:1\", \
             \"outbox\": 1, \"mail\": 2, \"members\": [\
             {\"name\": \"leader\", \"agent\": \"claude\", \"state\": \"working\", \"pending\": 0}, \
             {\"name\": \"dev\", \"agent\": \"codex\", \"state\": \"running\", \"pending\": 2, \
             \"background\": 1, \"tasks\": [{\"kind\": \"shell\"}]}, \
             {\"name\": \"sh\", \"agent\": \"shell\", \"state\": \"-\", \"pending\": 0}]}"
        );
        // read_snapshot() changes nothing of what was written.
        let Value::Object(map) = snap.clone() else {
            return;
        };
        assert_eq!(Value::Object(clean_snapshot(map)), snap);
    }
}
