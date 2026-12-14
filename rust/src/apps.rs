//! This machine's Rex app, switched to a tab here or on another host (open
//! --host, and the cycle keys), and the hosts that lately didn't answer, as
//! bin/rex-crew has them.

use serde_json::{json, Map, Value};

use crate::fsx::{makedirs_named, read_json, write_json};
use crate::hosts::{host_short, without_error_prefix};
use crate::jsonfmt::{self, Shape};
use crate::paths::{join, state_home, var_set};
use crate::pyrepr::{py_eq, str_repr};
use crate::rex::{first_line, run_rex};
use crate::timefmt::mono;

/// app_clients(clients): the Rex apps (not CLIs) in a `rex client ls
/// --json` answer that are connected.
fn app_clients(clients: &Value) -> Vec<Map<String, Value>> {
    let list = match clients.get("clients") {
        Some(Value::Array(list)) => list.as_slice(),
        _ => &[],
    };
    list.iter()
        .filter_map(Value::as_object)
        .filter(|c| {
            let kind = c.get("info").and_then(|i| i.get("kind"));
            let state = c
                .get("connection_state")
                .cloned()
                .unwrap_or(json!("connected"));
            kind == Some(&json!("app")) && state == json!("connected")
        })
        .cloned()
        .collect()
}

fn label_of(app: &Map<String, Value>) -> Option<&Value> {
    app.get("info").and_then(|i| i.get("label"))
}

fn client_id(app: &Map<String, Value>) -> &str {
    app.get("client_id")
        .and_then(Value::as_str)
        .unwrap_or_default()
}

/// pick_local_app(apps, session_id, wanted): the app to switch: the one
/// named, else the one showing this pane's session, else the only app.
/// None when it can't tell.
fn pick_local_app(
    apps: &[Map<String, Value>],
    session_id: Option<&Value>,
    wanted: Option<&str>,
) -> Option<Map<String, Value>> {
    let one = |found: Vec<&Map<String, Value>>| match found.as_slice() {
        [only] => Some((*only).clone()),
        _ => None,
    };
    if let Some(wanted) = wanted.filter(|w| !w.is_empty()) {
        let w = json!(wanted);
        let exact: Vec<_> = apps
            .iter()
            .filter(|c| c.get("client_id") == Some(&w) || label_of(c) == Some(&w))
            .collect();
        if !exact.is_empty() {
            return one(exact);
        }
        // An ID suffix, as `rex client ls` shows it, and only when exactly
        // one app has it: an ambiguous one picks nothing rather than the
        // wrong app.
        let ends: Vec<_> = apps
            .iter()
            .filter(|c| wanted.chars().count() >= 4 && client_id(c).ends_with(wanted))
            .collect();
        return one(ends);
    }
    if let Some(session_id) = session_id.filter(|s| crate::pyrepr::truthy(s)) {
        let mine: Vec<_> = apps
            .iter()
            .filter(|c| match c.get("session_ids") {
                Some(Value::Array(ids)) => ids.iter().any(|i| py_eq(i, session_id)),
                _ => false,
            })
            .collect();
        if mine.len() == 1 {
            return Some(mine[0].clone());
        }
    }
    one(apps.iter().collect())
}

/// same_app_on_host(apps, app): this app's own connection to another host:
/// the app with the same label.
fn same_app_on_host(
    apps: &[Map<String, Value>],
    app: &Map<String, Value>,
) -> Option<Map<String, Value>> {
    let label = label_of(app).cloned().unwrap_or(Value::Null);
    let same: Vec<_> = apps
        .iter()
        .filter(|c| label_of(c).cloned().unwrap_or(Value::Null) == label)
        .collect();
    match same.as_slice() {
        [only] => Some((*only).clone()),
        _ => None,
    }
}

/// rex_apps(rex_bin, prefix, timeout): the Rex apps a server lists, or
/// why it can't list them.
fn rex_apps(
    rex_bin: &str,
    prefix: &[&str],
    timeout: f64,
) -> std::result::Result<Vec<Map<String, Value>>, String> {
    let mut argv = prefix.to_vec();
    argv.extend(["client", "ls", "--json"]);
    let (code, out, err) = run_rex(rex_bin, &argv, timeout);
    if code != Some(0) {
        let line = first_line(&err);
        return Err(if line.is_empty() { "no answer" } else { line }.to_string());
    }
    match jsonfmt::loads(if out.is_empty() { "{}" } else { &out }) {
        Ok(Value::Object(clients)) => Ok(app_clients(&Value::Object(clients))),
        // A list or other JSON: no apps (the Python gives a traceback).
        Ok(_) => Ok(Vec::new()),
        Err(_) => Err("unreadable client list".to_string()),
    }
}

/// local_app(rex_bin, client, session, timeout): this machine's Rex app to
/// switch, or why there is none. client names it (an action passes the app
/// that ran it); else the one showing session (or this pane's), else the
/// only one.
pub fn local_app(
    rex_bin: &str,
    client: Option<&str>,
    session: Option<&Value>,
    timeout: f64,
) -> std::result::Result<Map<String, Value>, String> {
    let apps = rex_apps(rex_bin, &[], timeout)
        .map_err(|err| format!("could not list Rex apps: {}", err))?;
    let mut my_session = session.cloned();
    let no_client = client.is_none_or(str::is_empty);
    if my_session.is_none() && var_set("REX_BLOCK").is_some() && no_client {
        let (code, out, _) = run_rex(rex_bin, &["whoami", "--json"], timeout);
        if code == Some(0) {
            if let Ok(Value::Object(me)) = jsonfmt::loads(if out.is_empty() { "{}" } else { &out })
            {
                my_session = me.get("session_id").cloned();
            }
        }
    }
    if let Some(app) = pick_local_app(&apps, my_session.as_ref(), client) {
        return Ok(app);
    }
    if let Some(client) = client.filter(|c| !c.is_empty()) {
        let named = if client.starts_with("client:") {
            let tail: String = {
                let chars: Vec<char> = client.chars().collect();
                chars[chars.len().saturating_sub(6)..].iter().collect()
            };
            format!("\u{2026}{}", tail)
        } else {
            str_repr(client)
        };
        return Err(format!("no Rex app {} here", named));
    }
    Err(if apps.is_empty() {
        "no Rex app is connected".to_string()
    } else {
        format!(
            "{} Rex apps are connected; pass --client to choose one",
            apps.len()
        )
    })
}

/// Why show_tab() didn't, and whether it was slow (the host didn't answer
/// or couldn't list its apps) rather than a quick refusal.
pub struct NotShown {
    pub why: String,
    #[allow(dead_code)] // the cycle keys (chunk E) read it
    pub slow: bool,
}

/// show_tab(rex_bin, app, host, session_id, window_id, timeout): ask app
/// (this machine's Rex app) to show a tab. A tab on another host is asked
/// for only through the app's own connection to that host.
pub fn show_tab(
    rex_bin: &str,
    app: &Map<String, Value>,
    host: Option<&str>,
    session_id: &Value,
    window_id: &Value,
    timeout: f64,
) -> std::result::Result<(), NotShown> {
    let target = jsonfmt::dumps(
        &json!({"session_id": session_id, "window_id": window_id}),
        Shape::CompactAscii,
        false,
    );
    let select = ["do", "session.select", "--args", target.as_str()];
    let deadline = mono() + timeout;
    let left = || (deadline - mono()).max(0.5);
    let err1 = match host {
        None => {
            let mut argv = vec!["-C", client_id(app)];
            argv.extend(select);
            let (code, _, err) = run_rex(rex_bin, &argv, timeout);
            if code == Some(0) {
                return Ok(());
            }
            err
        }
        Some(host) => {
            let remote_apps =
                rex_apps(rex_bin, &["-S", host], timeout).map_err(|err| NotShown {
                    why: format!(
                        "could not list the Rex apps on {}: {}",
                        host_short(host),
                        err
                    ),
                    slow: true,
                })?;
            let Some(remote) = same_app_on_host(&remote_apps, app) else {
                return Err(NotShown {
                    why: format!(
                        "this Rex app isn't connected to {}; connect to it in the app",
                        host_short(host)
                    ),
                    slow: false,
                });
            };
            let mut argv = vec!["-S", host, "-C", client_id(&remote)];
            argv.extend(select);
            let (code, _, err) = run_rex(rex_bin, &argv, left());
            match code {
                Some(0) => return Ok(()),
                None => {
                    return Err(NotShown {
                        why: format!("{} didn't answer: {}", host_short(host), err),
                        slow: true,
                    })
                }
                Some(_) => err,
            }
        }
    };
    let mut why = without_error_prefix(first_line(&err1)).to_string();
    if why.is_empty() {
        why = "it refused".to_string();
    }
    if !why.to_lowercase().contains("remote control") {
        why.push_str("; switching from the CLI needs Remote Control on in the app");
    }
    Err(NotShown {
        why: format!("the Rex app didn't switch to it: {}", why),
        slow: false,
    })
}

/// switch_app(rex_bin, host, session_id, window_id, client, timeout,
/// session): ask this machine's Rex app to show a tab, here or on another
/// host. None on success, else a sentence saying why it didn't.
pub fn switch_app(
    rex_bin: &str,
    host: Option<&str>,
    session_id: &Value,
    window_id: &Value,
    client: Option<&str>,
    timeout: f64,
    session: Option<&Value>,
) -> Option<String> {
    let deadline = mono() + timeout;
    let app = match local_app(rex_bin, client, session, timeout.min(2.0)) {
        Ok(app) => app,
        Err(why) => return Some(why),
    };
    let left = (deadline - mono()).max(0.5);
    show_tab(rex_bin, &app, host, session_id, window_id, left)
        .err()
        .map(|n| n.why)
}

/// cycle_slow_path(): the hosts that lately didn't answer.
pub fn cycle_slow_path() -> String {
    join(&state_home(), "cycle-slow-hosts.json")
}

/// mark_slow(host, why, now): remember a host that didn't answer, or (why
/// None) forget it. A failure to write is left be: it is asked again next
/// time.
pub fn mark_slow(host: &str, why: Option<&str>, now: f64) {
    let mut data = match read_json(&cycle_slow_path()) {
        Ok(Some(Value::Object(data))) => data,
        _ => Map::new(),
    };
    match why {
        None => {
            if data.shift_remove(host).is_none() {
                return;
            }
        }
        Some(why) => {
            data.insert(host.to_string(), json!({"at": now, "why": why}));
        }
    }
    if makedirs_named(&state_home()).is_ok() {
        let _ = write_json(&cycle_slow_path(), &Value::Object(data));
    }
}

/// short_switch_why(why): show_tab()'s sentence without its frame.
pub fn short_switch_why(why: &str) -> String {
    let why = why
        .strip_prefix("the Rex app didn't switch to it: ")
        .unwrap_or(why);
    match why.strip_suffix("; switching from the CLI needs Remote Control on in the app") {
        Some(head) => format!("{} (needs Remote Control)", head),
        None => why.to_string(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn app(id: &str, label: &str, sessions: &[&str]) -> Map<String, Value> {
        json!({"client_id": id, "info": {"kind": "app", "label": label},
               "session_ids": sessions})
        .as_object()
        .cloned()
        .unwrap_or_default()
    }

    #[test]
    fn which_app() {
        let a = app("client:aaaa1111", "Mac A", &["s1"]);
        let b = app("client:bbbb2222", "Mac B", &["s2"]);
        let apps = vec![a.clone(), b.clone()];
        assert_eq!(pick_local_app(&apps, None, Some("Mac B")), Some(b.clone()));
        assert_eq!(pick_local_app(&apps, None, Some("2222")), Some(b.clone()));
        assert_eq!(pick_local_app(&apps, None, Some("222")), None);
        assert_eq!(
            pick_local_app(&apps, Some(&json!("s1")), None),
            Some(a.clone())
        );
        assert_eq!(pick_local_app(&apps, Some(&json!("s9")), None), None);
        assert_eq!(
            pick_local_app(std::slice::from_ref(&a), None, None),
            Some(a)
        );
    }

    #[test]
    fn short_reasons() {
        assert_eq!(
            short_switch_why(
                "the Rex app didn't switch to it: denied; switching from the CLI needs \
                 Remote Control on in the app"
            ),
            "denied (needs Remote Control)"
        );
        assert_eq!(
            short_switch_why("pro didn't answer: x"),
            "pro didn't answer: x"
        );
    }
}
