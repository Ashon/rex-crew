//! `rex-crew open`: open or repair a project's tab and go to it, here or
//! (--host) on another Rex host, switching this Rex app to it.

use std::ffi::OsStr;

use serde_json::{json, Map, Value};

use crate::apps::{mark_slow, short_switch_why, switch_app};
use crate::args::{self, Arg, Spec};
use crate::cli::Invocation;
use crate::crew_err;
use crate::error::Result;
use crate::hosts::{
    host_action, host_short, is_local_host, server_host_id, without_error_prefix, HOST_TIMEOUT,
};
use crate::identity::resolve_project;
use crate::layout::{ensure_up, focus, report_up, Up, UpAsk};
use crate::msglog::flush_pending;
use crate::out;
use crate::paths::var_set;
use crate::pyrepr::{percent_g, py_int, str_repr, truthy};
use crate::rex::{find_rex, first_line, run_rex, Rex, World};
use crate::timefmt::{mono, wall};

const USAGE: &str = "usage: rex-crew open [-h] [--session SESSION] [--client CLIENT] [--no-focus]
                     [--member NAME] [--fresh] [--host HOST]
                     [--timeout TIMEOUT] [--json]
                     [name]";
const HELP: &str = "open or repair a project's tab and go to it

positional arguments:
  name               project name (see `rex-crew projects`)

options:
  -h, --help         show this help message and exit
  --session SESSION  Rex session for a new tab (default: this pane's)
  --client CLIENT    Rex app to switch to the tab (needs Remote Control)
  --no-focus
  --member NAME      go to this member's pane (or `leader`) in the tab
  --fresh            start new agent sessions
  --host HOST        open it on this Rex host (see `rex hosts`) and switch
                     this Rex app to it; `local` is this machine
  --timeout TIMEOUT  seconds to wait for the host (default: 60)
  --json
";

/// Seconds for opening a project on another host.
const OPEN_TIMEOUT: f64 = 60.0;

/// Keys of `open --json` that hold lists (notes, problems and skipped come
/// from newer versions of open; listing them is harmless where they're
/// absent).
const OPEN_LIST_KEYS: [&str; 6] = ["added", "moved", "started", "notes", "problems", "skipped"];

struct Ask<'a> {
    name: Option<&'a str>,
    session: Option<&'a str>,
    client: Option<&'a str>,
    host: Option<&'a str>,
    timeout: Option<f64>,
    no_focus: bool,
    member: Option<&'a str>,
    fresh: bool,
    json: bool,
}

/// Text of an argument; one that isn't UTF-8 names nothing rex-crew could
/// have written.
fn utf8<'a>(arg: Option<&'a OsStr>, what: &str) -> Result<Option<&'a str>> {
    match arg {
        None => Ok(None),
        Some(a) => a
            .to_str()
            .map(Some)
            .ok_or_else(|| crew_err!("{} isn't valid UTF-8", what)),
    }
}

/// cmd_open(args), on this machine.
fn open_here(inv: &Invocation, ask: &Ask) -> Result<()> {
    let rex = Rex::new()?;
    let explicit = match ask.name {
        Some(name) if !name.is_empty() => Some(name),
        _ => super::project_arg(inv)?,
    };
    let mut project = resolve_project(explicit)?;
    if let Some(name) = ask.member {
        // With --host they do: the pane is that host's, --no-focus is about
        // the app here.
        if ask.no_focus {
            return Err(crew_err!("--member and --no-focus don't work together"));
        }
        if name != "leader" && project.member(name).is_none() {
            return Err(crew_err!("no crew member named {}", str_repr(name)));
        }
    }
    let mut hint = ask.session.filter(|s| !s.is_empty()).map(str::to_string);
    if hint.is_none() {
        if let Some(block) = var_set("REX_BLOCK") {
            if let Some(placed) = rex.blocks_index()?.get(&block) {
                hint = placed.session_id.as_str().map(str::to_string);
            }
        }
    }
    let mut world = World::new(&rex)?;
    let mut up = {
        let mut locked = project.lock()?;
        let up_ask = UpAsk {
            adopt_block: None,
            force_command: "", // no pane to adopt: never named
            session_hint: hint.as_deref(),
            fresh: ask.fresh,
            focus_new: !ask.no_focus,
        };
        // Without a pane to adopt there is no second tab to refuse.
        let up = match ensure_up(&rex, &mut locked, &mut world, &up_ask)? {
            Ok(up) => up,
            Err(refused) => return Err(crew_err!("{}", refused.0)),
        };
        flush_pending(&rex, &locked, &World::new(&rex)?)?;
        up
    };
    if !ask.no_focus {
        let session = up.json.get("session_id").cloned().unwrap_or(Value::Null);
        let window = up.json.get("window_id").cloned().unwrap_or(Value::Null);
        focus(&rex, &session, &window, ask.client)?;
        // Its pane as it is now: one that was gone has just been made again.
        let slot = ask.member.and_then(|name| project.slot(name));
        if let Some(pane) = slot.and_then(|s| s.get("block_id")).filter(|b| truthy(b)) {
            let payload = json!({"block_id": pane});
            rex.api(
                "session.focus_block",
                Some(&payload),
                session.as_str(),
                false,
            )?;
            // Tells a caller on another host that it was understood here.
            up.json.insert("member".into(), json!(ask.member));
        }
    }
    report_up(&up, ask.json);
    Ok(())
}

/// check_not_this_machine(rex_bin, host, timeout): refuse a host that turns
/// out to be this machine's own server.
fn check_not_this_machine(rex_bin: &str, host: &str, timeout: f64) -> Result<()> {
    let Some(there) = server_host_id(rex_bin, Some(host), timeout) else {
        let t = format!("{}s", percent_g(timeout));
        let argv = ["-S", host, "--timeout", t.as_str(), "whoami", "--json"];
        let (_, _, err) = run_rex(rex_bin, &argv, timeout + 2.0);
        let why = without_error_prefix(first_line(&err));
        return Err(crew_err!(
            "{}: {}",
            host,
            if why.is_empty() { "no answer" } else { why }
        ));
    };
    if server_host_id(rex_bin, None, timeout)
        .is_some_and(|here| crate::pyrepr::py_eq(&here, &there))
    {
        return Err(crew_err!(
            "{} answered as this machine's own Rex server (its address may not answer, and \
             Rex fell back to this one); nothing was opened. For a project here, run \
             `rex-crew open NAME`",
            host
        ));
    }
    Ok(())
}

/// normalize_lua_lists(result): an open result that came through Lua,
/// shaped like a local `open --json`. Lua has one table type, so an empty
/// list arrives as {} and a list can arrive as {"1": .., "2": ..}.
fn normalize_lua_lists(result: &Map<String, Value>) -> Map<String, Value> {
    let mut out = result.clone();
    for (key, value) in out.iter_mut() {
        match value {
            Value::Object(o) if o.is_empty() => *value = json!([]),
            Value::Object(o) if OPEN_LIST_KEYS.contains(&key.as_str()) => {
                let numbered: Option<Vec<(i64, Value)>> = o
                    .iter()
                    .map(|(k, v)| py_int(k).map(|n| (n, v.clone())))
                    .collect();
                *value = match numbered {
                    Some(mut items) => {
                        items.sort_by_key(|(n, _)| *n);
                        Value::Array(items.into_iter().map(|(_, v)| v).collect())
                    }
                    None => Value::Array(o.values().cloned().collect()),
                };
            }
            _ => {}
        }
    }
    for key in ["added", "moved", "started"] {
        let list = match out.get(key) {
            Some(Value::Array(_)) => continue,
            Some(Value::String(s)) => s.chars().map(|c| json!(c.to_string())).collect(),
            // list(None or []) is []; another value the Python gives a
            // traceback over is none here.
            _ => Vec::new(),
        };
        out.insert(key.to_string(), Value::Array(list));
    }
    out
}

/// cmd_open_remote(args): open or repair the tab on another host, then
/// show it here.
fn open_remote(inv: &Invocation, ask: &Ask, host: &str) -> Result<()> {
    let name = match ask.name.filter(|n| !n.is_empty()) {
        Some(name) => Some(name),
        None => super::project_arg(inv)?.filter(|p| !p.is_empty()),
    };
    let Some(name) = name else {
        return Err(crew_err!(
            "name the project to open on {} (see `rex-crew projects --host {}`)",
            host,
            host
        ));
    };
    if ask.fresh || ask.session.is_some() {
        return Err(crew_err!(
            "--fresh and --session don't work with --host; run `rex-crew open` on that host \
             instead"
        ));
    }
    let rex_bin = find_rex()?;
    let timeout = ask.timeout.unwrap_or(OPEN_TIMEOUT);
    let deadline = mono() + timeout; // for the host's part; the switch adds 5 s at most
    check_not_this_machine(&rex_bin, host, timeout.min(HOST_TIMEOUT * 2.0))?;
    let mut args = json!({"project": name});
    if let Some(member) = ask.member {
        args["member"] = json!(member);
    }
    let left = (deadline - mono()).max(1.0);
    let result = host_action(&rex_bin, host, "crew_open", Some(&args), left)?;
    let result = match result {
        Some(Value::Object(r)) if r.get("session_id").is_some_and(truthy) => r,
        _ => return Err(crew_err!("{}: crew_open returned no tab", host)),
    };
    let mut result = normalize_lua_lists(&result);
    result.insert("host".into(), json!(host));
    if ask.member.is_some() && !result.contains_key("member") {
        // Rex hands an action any argument: an older one just doesn't look.
        out::eprint(&format!(
            "rex-crew: opened, but not at {}'s pane: rex-crew on {} is older than this one\n",
            ask.member.unwrap_or(""),
            host_short(host)
        ));
    }
    let mut note = None;
    if !ask.no_focus {
        let session = result.get("session_id").cloned().unwrap_or(Value::Null);
        let window = result.get("window_id").cloned().unwrap_or(Value::Null);
        note = switch_app(
            &rex_bin,
            Some(host),
            &session,
            &window,
            ask.client,
            5.0,
            None,
        );
    }
    let switched = !ask.no_focus && note.is_none();
    result.insert("switched".into(), json!(switched));
    if switched {
        mark_slow(host, None, wall()); // it answers: the cycle keys may ask it again
    }
    if let Some(why) = note {
        let note = format!("opened, but {}", why);
        result.insert("switch_why".into(), json!(short_switch_why(&why)));
        result.insert("host_name".into(), json!(host_short(host)));
        result.insert("switch_error".into(), json!(note));
        out::eprint(&format!("rex-crew: {}\n", note));
    }
    report_up(&Up { json: result }, ask.json);
    Ok(())
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP)
        .arg(Arg::pos("name").maybe())
        .arg(Arg::opt(&["--session"]))
        .arg(Arg::opt(&["--client"]))
        .arg(Arg::flag(&["--no-focus"]))
        .arg(Arg::opt(&["--member"]).metavar("NAME"))
        .arg(Arg::flag(&["--fresh"]))
        .arg(Arg::opt(&["--host"]))
        .arg(Arg::opt(&["--timeout"]).seconds())
        .arg(Arg::flag(&["--json"]))
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    let result = (|| {
        let ask = Ask {
            name: utf8(args.text("name"), "the project's name")?,
            session: utf8(args.text("session"), "--session")?,
            client: utf8(args.text("client"), "--client")?,
            host: utf8(args.text("host"), "--host")?,
            timeout: args.num("timeout"),
            no_focus: args.flag("no_focus"),
            member: utf8(args.text("member"), "--member")?,
            fresh: args.flag("fresh"),
            json: args.flag("json"),
        };
        match ask.host.filter(|h| !is_local_host(Some(h))) {
            Some(host) => open_remote(inv, &ask, host),
            None => open_here(inv, &ask),
        }
    })();
    super::ended(result);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalize_lua_lists_fixture() {
        let path = format!(
            "{}/../tests/fixtures/pure/normalize_lua_lists.json",
            env!("CARGO_MANIFEST_DIR")
        );
        let fx: Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
        for case in fx["cases"].as_array().unwrap() {
            let got = normalize_lua_lists(case["args"][0].as_object().unwrap());
            assert_eq!(Value::Object(got), case["want"], "{}", case["name"]);
        }
    }
}
