//! Other hosts: their names, `rex hosts`, and rex_crew.lua's actions run
//! there (`rex -S HOST do ACTION`). A host shows up only when its Rex loads
//! rex_crew.lua. Shared by overview and projects.

use serde_json::{json, Map, Value};

use crate::cmd::log::py_str;
use crate::crew_err;
use crate::error::Result;
use crate::jsonfmt::{self, Shape};
use crate::paths::{basename, var};
use crate::pyrepr::{is_space, percent_g, strip, truthy};
use crate::rex::{first_line, run_rex};

/// What a host answers with: its host id (when it gave one) and its rows.
pub type HostRows = (Option<Value>, Vec<Map<String, Value>>);

pub const LOCAL: &str = "local";
/// Seconds for each host when listing projects.
pub const HOST_TIMEOUT: f64 = 3.0;

/// host_short(label): a short name for a host label:
/// `ashons-mbp.tailnet.ts.net` -> `ashons-mbp`. The scheme, login and port
/// of an address are dropped; an IP address stays whole, since its first
/// part names nothing.
pub fn host_short(label: &str) -> String {
    let mut text: &str = strip(label);
    if let Some(path) = text.strip_prefix("unix:") {
        let base = basename(path.trim_end_matches('/'));
        return if base.is_empty() {
            label.to_string()
        } else {
            base
        };
    }
    if let Some((_, rest)) = text.split_once("://") {
        text = rest;
    }
    text = text.split('/').next().unwrap_or("");
    text = text.rsplit('@').next().unwrap_or("");
    if text.starts_with('[') {
        return format!("{}]", text.split(']').next().unwrap_or(""));
    }
    if text.matches(':').count() == 1 {
        text = text.split(':').next().unwrap_or("");
    }
    if digits_and_dots(text) || text.contains(':') {
        return if text.is_empty() {
            label.to_string()
        } else {
            text.to_string()
        };
    }
    let first = text.split('.').next().unwrap_or("");
    if first.is_empty() {
        label.to_string()
    } else {
        first.to_string()
    }
}

/// re.match(r"^[0-9.]+$", text): `$` also matches before a final "\n".
fn digits_and_dots(text: &str) -> bool {
    let text = text.strip_suffix('\n').unwrap_or(text);
    !text.is_empty() && text.bytes().all(|b| b.is_ascii_digit() || b == b'.')
}

/// is_local_host(host).
pub fn is_local_host(host: Option<&str>) -> bool {
    matches!(host, None | Some("") | Some(LOCAL))
}

/// label_row(row, host): the row with host fields added: host (null for
/// this machine), host_name and label ("NAME · HOST").
pub fn label_row(mut row: Map<String, Value>, host: Option<&str>) -> Map<String, Value> {
    let host = host.filter(|h| !is_local_host(Some(h)));
    let host_name = host.map_or_else(|| LOCAL.to_string(), host_short);
    let label = format!("{} \u{b7} {}", py_str(row.get("name")), host_name);
    row.insert("host".into(), host.map_or(Value::Null, Value::from));
    row.insert("host_name".into(), host_name.into());
    row.insert("label".into(), label.into());
    row
}

/// rex_hosts(rex_bin, timeout): the labels in `rex hosts`, in its order;
/// none when it fails. $REX_CREW_HOSTS (labels or addresses, split by
/// commas or whitespace) replaces the list.
pub fn rex_hosts(rex_bin: &str, timeout: f64) -> Vec<String> {
    if let Some(over) = var("REX_CREW_HOSTS") {
        return over
            .split(|c: char| c == ',' || is_space(c))
            .filter(|h| !h.is_empty())
            .map(str::to_string)
            .collect();
    }
    let (code, out, _) = run_rex(rex_bin, &["hosts", "--json"], timeout);
    if code != Some(0) {
        return Vec::new();
    }
    let Ok(data) = jsonfmt::loads(if out.is_empty() { "{}" } else { &out }) else {
        return Vec::new();
    };
    let hosts = match &data {
        Value::Object(d) => d.get("hosts").cloned().unwrap_or(Value::Null),
        other => other.clone(),
    };
    let mut labels: Vec<String> = Vec::new();
    // A list of objects (anything else rex never gives: none).
    for h in hosts.as_array().into_iter().flatten() {
        let Some(h) = h.as_object() else { continue };
        // Rex 1.0 nests each host: {"host": {"label": ...}, "from": "home"}.
        let inner = match h.get("host") {
            Some(Value::Object(inner)) => inner,
            _ => h,
        };
        if let Some(Value::String(label)) = inner.get("label") {
            if !label.is_empty() && !labels.contains(label) {
                labels.push(label.clone());
            }
        }
    }
    labels
}

/// server_host_id(rex_bin, host, timeout): the host_id of the server that
/// answers for host (this machine's when None). When a host's address
/// doesn't answer, Rex may fall back to this machine's server, so comparing
/// host_ids tells the two apart.
pub fn server_host_id(rex_bin: &str, host: Option<&str>, timeout: f64) -> Option<Value> {
    let t = format!("{}s", percent_g(timeout));
    let mut argv: Vec<&str> = Vec::new();
    if let Some(h) = host.filter(|h| !h.is_empty()) {
        argv.extend(["-S", h]);
    }
    argv.extend(["--timeout", &t, "whoami", "--json"]);
    let (code, out, _) = run_rex(rex_bin, &argv, timeout + 2.0);
    if code != Some(0) {
        return None;
    }
    match jsonfmt::loads(if out.is_empty() { "{}" } else { &out }) {
        Ok(Value::Object(mut d)) => d.remove("host_id").filter(|v| !v.is_null()),
        _ => None,
    }
}

/// local_host_id(rex_bin, timeout).
pub fn local_host_id(rex_bin: &str, timeout: f64) -> Option<Value> {
    server_host_id(rex_bin, None, timeout)
}

/// re.sub(r"^error:\s*", "", line, flags=re.I).
pub fn without_error_prefix(line: &str) -> &str {
    match line.get(..6) {
        Some(head) if head.eq_ignore_ascii_case("error:") => line[6..].trim_start_matches(is_space),
        _ => line,
    }
}

/// re.search(r"no action named|unknown action|action .*not (found|defined)",
/// line, re.I).
fn says_no_action(line: &str) -> bool {
    let line = line.to_ascii_lowercase();
    if line.contains("no action named") || line.contains("unknown action") {
        return true;
    }
    match line.find("action ") {
        Some(at) => {
            let rest = &line[at + "action ".len()..];
            rest.contains("not found") || rest.contains("not defined")
        }
        None => false,
    }
}

/// host_action(rex_bin, host, action, args, timeout): run one of
/// rex_crew.lua's actions on another host and give back its result (None
/// for no output). Err with a short reason when the host can't be
/// reached, has no such action (no rex-crew there), or the action fails.
pub fn host_action(
    rex_bin: &str,
    host: &str,
    action: &str,
    args: Option<&Value>,
    timeout: f64,
) -> Result<Option<Value>> {
    let t = format!("{}s", percent_g(timeout));
    let mut argv = vec![
        "-S",
        host,
        "--timeout",
        &t,
        "do",
        action,
        "--origin",
        "api",
        "--json",
    ];
    let args_text = args
        .filter(|a| truthy(a))
        .map(|a| jsonfmt::dumps(a, Shape::CompactAscii, false));
    if let Some(text) = args_text.as_deref() {
        argv.extend(["--args", text]);
    }
    // A little longer than rex's own limit, so rex can say why.
    let (code, out, err) = run_rex(rex_bin, &argv, timeout + 2.0);
    if code != Some(0) {
        let line = without_error_prefix(first_line(&err));
        if says_no_action(line) {
            return Err(crew_err!(
                "{}: no {} action there (rex-crew is missing or older than this one)",
                host,
                action
            ));
        }
        return Err(crew_err!(
            "{}: {}",
            host,
            if line.is_empty() { "failed" } else { line }
        ));
    }
    if strip(&out).is_empty() {
        return Ok(None);
    }
    jsonfmt::loads(&out)
        .map(Some)
        .map_err(|_| crew_err!("{}: {} returned something that isn't JSON", host, action))
}

/// parse_remote_projects(result): (host_id, rows) from what crew_projects
/// gives: its rows that are objects with a non-empty string "name".
pub fn parse_remote_projects(result: Option<&Value>) -> Result<HostRows> {
    let Some(Value::Object(result)) = result else {
        return Err(crew_err!("unexpected answer from crew_projects"));
    };
    let mut projects = result.get("projects").cloned().unwrap_or(Value::Null);
    if let Value::String(text) = &projects {
        projects = if strip(text).is_empty() {
            json!([])
        } else {
            jsonfmt::loads(text)
                .map_err(|_| crew_err!("crew_projects returned something that isn't JSON"))?
        };
    }
    if matches!(&projects, Value::Object(o) if o.is_empty()) {
        projects = json!([]); // an empty Lua table comes back as {}
    }
    let Value::Array(projects) = projects else {
        return Err(crew_err!("unexpected answer from crew_projects"));
    };
    let rows = projects
        .into_iter()
        .filter_map(|p| match p {
            Value::Object(p) if matches!(p.get("name"), Some(Value::String(n)) if !n.is_empty()) => {
                Some(p)
            }
            _ => None,
        })
        .collect();
    Ok((
        result.get("host_id").cloned().filter(|v| !v.is_null()),
        rows,
    ))
}

/// host_projects(rex_bin, host, timeout, tabs): (host_id, rows) for one
/// host. With tabs, rows carry "tab"; a host whose rex-crew is too old to
/// report tabs answers without them.
pub fn host_projects(rex_bin: &str, host: &str, timeout: f64, tabs: bool) -> Result<HostRows> {
    // An older crew_projects declares no args, so Rex lets tabs through and
    // it answers without them.
    let args = tabs.then(|| json!({"tabs": true}));
    let result = host_action(rex_bin, host, "crew_projects", args.as_ref(), timeout)?;
    let (host_id, rows) =
        parse_remote_projects(result.as_ref()).map_err(|e| crew_err!("{}: {}", host, e))?;
    let host_id = match host_id {
        Some(id) if truthy(&id) => Some(id),
        // An older rex_crew.lua there doesn't say.
        _ => server_host_id(rex_bin, Some(host), timeout),
    };
    Ok((host_id, rows))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn short_names() {
        // python3 -c 'import ...; print(host_short(x))', as HostShortTest pins.
        for (label, want) in [
            ("ashons-mbp.tailnet.ts.net", "ashons-mbp"),
            ("ssh://me@box.lan:22/x", "box"),
            ("10.0.0.5:7000", "10.0.0.5"),
            ("[::1]:7000", "[::1]"),
            ("fe80::1", "fe80::1"),
            ("unix:/tmp/rex/server.sock", "server.sock"),
            ("unix:/", "unix:/"),
            ("  plain  ", "plain"),
            ("", ""),
            (".hidden", ".hidden"),
            ("1.2\n/x", "1.2\n"),
        ] {
            assert_eq!(host_short(label), want, "{:?}", label);
        }
    }

    #[test]
    fn errors_from_rex() {
        assert_eq!(without_error_prefix("Error:  no route"), "no route");
        assert_eq!(without_error_prefix("errors: x"), "errors: x");
        assert!(says_no_action("No action named 'crew_overview'"));
        assert!(says_no_action("the action crew_x was not FOUND"));
        assert!(says_no_action("unknown action"));
        assert!(!says_no_action("not found: action"));
    }
}
