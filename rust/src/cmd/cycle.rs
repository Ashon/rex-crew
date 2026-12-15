//! `rex-crew cycle next|prev`: go to the next or previous crew tab that is
//! open, here or on another host (Crew: Next/Previous Project). A keypress
//! must not wait on a slow host, so the other hosts' open tabs come from a
//! cache: used as is while fresh, used and refreshed in the background
//! (`cycle --refresh`) while merely recent. With nothing recent, the
//! keypress starts that refresh and waits for it at most CYCLE_WAIT
//! seconds, then goes on without it.

use std::fs::OpenOptions;

use serde_json::{json, Map, Value};

use crate::apps::{cycle_slow_path, local_app, mark_slow, short_switch_why, show_tab, switch_app};
use crate::args::{self, Arg, Spec};
use crate::cli::Invocation;
use crate::cmd::projects::{all_host_rows, local_project_rows, Row};
use crate::crew_err;
use crate::error::Result;
use crate::fsx::{makedirs_named, read_json, write_json};
use crate::hosts::{host_short, is_local_host, label_row, rex_hosts, HOST_TIMEOUT};
use crate::jsonfmt::{self, Shape};
use crate::layout::focus;
use crate::out;
use crate::paths::{join, state_home, var};
use crate::proc;
use crate::rex::{find_rex, Rex};
use crate::selfstart::{outliving_env, self_command};
use crate::timefmt::{mono, nap, wall};

const USAGE: &str = "usage: rex-crew cycle [-h] [--block BLOCK] [--session SESSION] [--no-hosts]
                      [--no-focus] [--client CLIENT] [--app] [--refresh]
                      [--json]
                      [{next,prev}]";
const HELP: &str = "go to the next or previous crew project tab that is open, on this machine and
other hosts (Crew: Next/Previous Project)

positional arguments:
  {next,prev}

options:
  -h, --help         show this help message and exit
  --block BLOCK      the focused pane, which names the current tab (default:
                     this pane, $REX_BLOCK)
  --session SESSION  the focused session, when no pane names the tab
  --no-hosts         only this machine's tabs
  --no-focus         only print the target; don't switch to it
  --client CLIENT    the Rex app to switch (see `rex client ls`)
  --app              for the Next/Previous keys: go only to a tab the Rex app
                     can show, switching it to another host's tab itself when
                     it allows that (Remote Control), and say which tabs it
                     skipped
  --refresh          refresh the other hosts' list of open tabs and exit
  --json
";

/// Seconds the other hosts' tab list is used as is.
const CYCLE_FRESH: f64 = 15.0;
/// Seconds it is still used while a refresh runs.
const CYCLE_KEEP: f64 = 600.0;
/// Seconds a keypress waits for a list it has to ask for.
const CYCLE_WAIT: f64 = 2.0;
/// Seconds a host that didn't answer is skipped by the keys.
const CYCLE_SLOW_KEEP: f64 = 120.0;
/// Seconds a keypress may spend asking other hosts.
const CYCLE_BUDGET: f64 = 3.0;
/// Seconds switch_app() gets by default.
const SWITCH_TIMEOUT: f64 = 10.0;

fn cycle_cache_path() -> String {
    join(&state_home(), "cycle-hosts.json")
}

/// A JSON number as Python's isinstance(x, (int, float)) takes it: a bool
/// is an int there.
fn number(value: Option<&Value>) -> Option<f64> {
    match value? {
        Value::Number(n) => n.as_f64(),
        Value::Bool(b) => Some(f64::from(u8::from(*b))),
        _ => None,
    }
}

/// refresh_cycle_cache(rex_bin): ask every host for its open tabs and save
/// the answer. Hosts that don't answer are left out, so their old tabs stop
/// counting. Nothing when another refresh is already running.
fn refresh_cycle_cache(rex_bin: &str) -> Result<()> {
    makedirs_named(&state_home())?;
    let lock_path = cycle_cache_path() + ".lock";
    let lock = OpenOptions::new()
        .append(true)
        .create(true)
        .open(&lock_path)
        .map_err(|err| crate::fsx::FsError {
            path: lock_path.clone(),
            err,
        })?;
    if lock.try_lock().is_err() {
        return Ok(());
    }
    let hosts = rex_hosts(rex_bin, HOST_TIMEOUT);
    let (rows, skipped) = all_host_rows(rex_bin, Some(hosts.clone()), HOST_TIMEOUT, false, true)?;
    let mut by_host = Map::new();
    for r in rows {
        let host = r
            .get("host")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        if let Value::Array(list) = by_host.entry(host).or_insert_with(|| json!([])) {
            list.push(Value::Object(r));
        }
    }
    let skipped: Vec<Value> = skipped
        .into_iter()
        .map(|s| json!({"host": s.host, "reason": s.reason}))
        .collect();
    let hosts: Vec<String> = hosts
        .into_iter()
        .filter(|h| !is_local_host(Some(h)))
        .collect();
    let cache = json!({"at": wall(), "hosts": hosts, "rows": by_host, "skipped": skipped});
    write_json(&cycle_cache_path(), &cache)?;
    Ok(())
}

/// refresh_in_background(): `rex-crew cycle --refresh`, detached, so this
/// keypress doesn't wait. One that can't start is left be.
fn refresh_in_background() {
    let Ok(devnull) = OpenOptions::new().write(true).open("/dev/null") else {
        return;
    };
    let _ = proc::detach(
        &self_command(&["cycle", "--refresh"]),
        None,
        &outliving_env(),
        &devnull,
    );
}

/// read_cycle_cache(): the cache, when it is an object with a numeric "at".
fn read_cycle_cache() -> Result<Option<(Map<String, Value>, f64)>> {
    let cache = read_json(&cycle_cache_path()).map_err(|e| crew_err!("{}", e))?;
    Ok(match cache {
        Some(Value::Object(c)) => number(c.get("at")).map(|at| (c, at)),
        _ => None,
    })
}

/// remote_tab_rows(): the other hosts' rows, labeled, in `rex hosts`
/// order, and the age of the list in seconds (None when there is none).
fn remote_tab_rows() -> Result<(Vec<Row>, Option<f64>)> {
    let now = wall();
    let mut cache = read_cycle_cache()?;
    let mut age = cache.as_ref().map(|(_, at)| now - at);
    match age {
        Some(a) if (0.0..CYCLE_KEEP).contains(&a) => {
            if a >= CYCLE_FRESH {
                refresh_in_background();
            }
        }
        _ => {
            // Nothing recent: refresh in the background and wait a little
            // for it. A host that hangs then delays only the next
            // keypress's list.
            refresh_in_background();
            let deadline = mono() + CYCLE_WAIT;
            while mono() < deadline {
                nap(0.05);
                if let Some(fresh) = read_cycle_cache()? {
                    if cache.as_ref().is_none_or(|(_, at)| fresh.1 > *at) {
                        cache = Some(fresh);
                        break;
                    }
                }
            }
            let Some((_, at)) = &cache else {
                return Ok((Vec::new(), None));
            };
            age = Some((now - at).max(0.0));
        }
    }
    let mut rows = Vec::new();
    if let Some((cache, _)) = cache {
        let by_host = cache.get("rows").and_then(Value::as_object);
        for host in cache
            .get("hosts")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
        {
            let Some(host) = host.as_str() else { continue };
            let Some(Value::Array(list)) = by_host.and_then(|b| b.get(host)) else {
                continue;
            };
            rows.extend(list.iter().filter_map(|r| r.as_object().cloned()));
        }
    }
    Ok((rows, age))
}

/// The row's open tab, when it has one (a tab of another shape, from a
/// host's other rex-crew, counts as none).
fn tab_of(row: &Row) -> Option<&Map<String, Value>> {
    row.get("tab")
        .and_then(Value::as_object)
        .filter(|t| !t.is_empty())
}

fn name_of(row: &Row) -> &str {
    row.get("name").and_then(Value::as_str).unwrap_or("")
}

/// tab_order(local, remote): the open tabs to cycle through: this
/// machine's, then each host's in `rex hosts` order (remote keeps it); by
/// project name within each.
fn tab_order(local: Vec<Row>, remote: Vec<Row>) -> Vec<Row> {
    let mut out: Vec<Row> = local.into_iter().filter(|r| tab_of(r).is_some()).collect();
    out.sort_by(|a, b| name_of(a).cmp(name_of(b)));
    let mut groups: Vec<(Value, Vec<Row>)> = Vec::new();
    for r in remote.into_iter().filter(|r| tab_of(r).is_some()) {
        let host = r.get("host").cloned().unwrap_or(Value::Null);
        match groups.iter_mut().find(|(h, _)| *h == host) {
            Some((_, group)) => group.push(r),
            None => groups.push((host, vec![r])),
        }
    }
    for (_, mut group) in groups {
        group.sort_by(|a, b| name_of(a).cmp(name_of(b)));
        out.extend(group);
    }
    out
}

/// current_tab(tabs, block, session): the index of the focused tab. The
/// focused pane decides (block ids are unique across hosts); the session
/// counts only when no pane is given, and only if it holds exactly one of
/// the tabs.
fn current_tab(tabs: &[Row], block: Option<&str>, session: Option<&str>) -> Option<usize> {
    if let Some(block) = block.filter(|b| !b.is_empty()) {
        return tabs.iter().position(|r| {
            tab_of(r)
                .and_then(|t| t.get("blocks"))
                .and_then(Value::as_array)
                .is_some_and(|blocks| blocks.iter().any(|b| b.as_str() == Some(block)))
        });
    }
    let session = session.filter(|s| !s.is_empty())?;
    let hits: Vec<usize> = (0..tabs.len())
        .filter(|&i| {
            tab_of(&tabs[i])
                .and_then(|t| t.get("session_id"))
                .and_then(Value::as_str)
                == Some(session)
        })
        .collect();
    match hits[..] {
        [one] => Some(one),
        _ => None,
    }
}

/// cycle_target(n, direction, current): the tab to go to, wrapping round;
/// from no current tab, next is the first and prev the last.
fn cycle_target(n: usize, next: bool, current: Option<usize>) -> Option<usize> {
    if n == 0 {
        return None;
    }
    Some(match current {
        None if next => 0,
        None => n - 1,
        Some(c) if next => (c + 1) % n,
        Some(c) => (c + n - 1) % n,
    })
}

/// cycle_slow(host, now): why the host was skipped lately for not
/// answering, while that is recent.
fn cycle_slow(host: &str, now: f64) -> Option<String> {
    let Ok(Some(Value::Object(data))) = read_json(&cycle_slow_path()) else {
        return None;
    };
    let entry = data.get(host)?.as_object()?;
    let at = number(entry.get("at")).unwrap_or(0.0);
    if !(0.0..CYCLE_SLOW_KEEP).contains(&(now - at)) {
        return None;
    }
    match entry.get("why")? {
        Value::Null => None,
        Value::String(why) => Some(why.clone()),
        other => Some(crate::cmd::log::py_str(Some(other))),
    }
}

fn tab_field(row: &Row, key: &str) -> Value {
    tab_of(row)
        .and_then(|t| t.get(key))
        .cloned()
        .unwrap_or(Value::Null)
}

fn host_of(row: &Row) -> Option<&str> {
    row.get("host").and_then(Value::as_str)
}

/// app_cycle(): for an action, the tab the Rex app that ran it can show,
/// going round from cur. A tab here, it shows itself; a tab on another
/// host only if the app switches to it through its own connection there
/// (Remote Control). A host that refuses is skipped for this round, one
/// that doesn't answer for a while; past the time budget, the rest are.
/// Returns (index, switched, [(host, why)] for the hosts skipped).
fn app_cycle(
    rex_bin: &str,
    tabs: &[Row],
    next: bool,
    cur: Option<usize>,
    client: Option<&str>,
    session: Option<&str>,
) -> (Option<usize>, bool, Vec<(String, String)>) {
    let n = tabs.len();
    let mut refused: Vec<(String, String)> = Vec::new();
    let Some(start) = cycle_target(n, next, cur) else {
        return (None, false, refused);
    };
    let budget = CYCLE_BUDGET;
    let deadline = mono() + budget;
    let session = session.map(|s| json!(s));
    let mut app: Option<std::result::Result<Map<String, Value>, String>> = None;
    for k in 0..n {
        let j = if next {
            (start + k) % n
        } else {
            (start + n * n - k) % n
        };
        if Some(j) == cur {
            continue;
        }
        let t = &tabs[j];
        let Some(host) = host_of(t) else {
            return (Some(j), false, refused);
        };
        if refused.iter().any(|(h, _)| h == host) {
            continue;
        }
        let mut why = cycle_slow(host, wall());
        if why.is_none() {
            let found = app.get_or_insert_with(|| {
                local_app(rex_bin, client, session.as_ref(), budget.min(2.0))
            });
            match found {
                Err(app_why) => why = Some(app_why.clone()),
                Ok(found) => {
                    let left = deadline - mono();
                    if left < 0.5 {
                        why = Some(format!(
                            "no time left to ask ({}s per key press)",
                            budget.round_ties_even()
                        ));
                    } else {
                        let session_id = tab_field(t, "session_id");
                        let window_id = tab_field(t, "window_id");
                        match show_tab(rex_bin, found, Some(host), &session_id, &window_id, left) {
                            Ok(()) => {
                                mark_slow(host, None, wall());
                                return (Some(j), true, refused);
                            }
                            Err(not) => {
                                if not.slow {
                                    mark_slow(host, Some(&not.why), wall());
                                }
                                why = Some(not.why);
                            }
                        }
                    }
                }
            }
        }
        refused.push((host.to_string(), why.unwrap_or_default()));
    }
    (None, false, refused)
}

/// skipped_notice(): what to tell about the other hosts' tabs the app
/// couldn't show: "can't show pro's tabs (a, b): Remote Control is off".
fn skipped_notice(tabs: &[Row], refused: &[(String, String)], found: bool) -> String {
    let parts: Vec<String> = refused
        .iter()
        .map(|(host, why)| {
            let names: Vec<&str> = tabs
                .iter()
                .filter(|t| host_of(t) == Some(host.as_str()))
                .map(name_of)
                .collect();
            format!(
                "{}'s tab{} ({}): {}",
                host_short(host),
                if names.len() == 1 { "" } else { "s" },
                names.join(", "),
                short_switch_why(why)
            )
        })
        .collect();
    format!(
        "{}{}",
        if found { "skipped " } else { "can't show " },
        parts.join("; ")
    )
}

/// round(x, 1).
fn round1(x: f64) -> f64 {
    format!("{:.1}", x).parse().unwrap_or(x)
}

struct Ask<'a> {
    next: bool,
    block: Option<&'a str>,
    session: Option<&'a str>,
    no_hosts: bool,
    no_focus: bool,
    client: Option<&'a str>,
    app: bool,
    json: bool,
}

fn cmd_cycle(rex_bin: &str, ask: &Ask) -> Result<()> {
    let local: Vec<Row> = local_project_rows(true)?
        .into_iter()
        .map(|r| label_row(r, None))
        .collect();
    let (remote, age) = if ask.no_hosts {
        (Vec::new(), None)
    } else {
        remote_tab_rows()?
    };
    let tabs = tab_order(local, remote);
    let env_block = var("REX_BLOCK");
    let block = match ask.block.filter(|b| !b.is_empty()) {
        Some(b) => Some(b),
        None if ask.session.is_some_and(|s| !s.is_empty()) => None,
        None => env_block.as_deref(),
    };
    let cur = current_tab(&tabs, block, ask.session);
    let (i, switched, refused) = if ask.app {
        app_cycle(rex_bin, &tabs, ask.next, cur, ask.client, ask.session)
    } else {
        (cycle_target(tabs.len(), ask.next, cur), false, Vec::new())
    };
    let mut result = Map::new();
    result.insert("target".into(), Value::Null);
    result.insert("from".into(), Value::Null);
    result.insert("index".into(), json!(i));
    result.insert("count".into(), json!(tabs.len()));
    result.insert("hosts_age".into(), json!(age.map(round1)));
    let mut notice = None;
    if ask.app {
        result.insert("switched".into(), json!(switched));
        if !refused.is_empty() {
            let mut skipped = Map::new();
            for (h, why) in &refused {
                skipped.insert(host_short(h), json!(why));
            }
            result.insert("skipped".into(), Value::Object(skipped));
            let text = skipped_notice(&tabs, &refused, i.is_some());
            result.insert("notice".into(), json!(text));
            notice = Some(text);
        }
    }
    if let Some(cur) = cur {
        result.insert(
            "from".into(),
            tabs[cur].get("label").cloned().unwrap_or(Value::Null),
        );
    }
    let target = i.map(|i| &tabs[i]);
    if let Some(t) = target {
        let field = |k: &str| t.get(k).cloned().unwrap_or(Value::Null);
        result.insert(
            "target".into(),
            json!({"name": field("name"), "host": field("host"), "host_name": field("host_name"),
                   "label": field("label"), "session_id": tab_field(t, "session_id"),
                   "window_id": tab_field(t, "window_id")}),
        );
    }
    let mut note = None;
    if let Some(t) = target.filter(|_| !ask.no_focus && !ask.app) {
        let (session_id, window_id) = (tab_field(t, "session_id"), tab_field(t, "window_id"));
        if host_of(t).is_none() {
            focus(&Rex::new()?, &session_id, &window_id, ask.client)?;
        }
        if ask.client.is_none() {
            note = switch_app(
                rex_bin,
                host_of(t),
                &session_id,
                &window_id,
                None,
                SWITCH_TIMEOUT,
                None,
            );
        }
        result.insert("switched".into(), json!(note.is_none()));
        if let Some(note) = &note {
            result.insert("switch_error".into(), json!(note));
        }
    }
    let stay = ask.app && i.is_none() && cur.is_some() && refused.is_empty();
    if stay {
        result.insert("stay".into(), json!(true)); // the only crew tab is this one
    }
    if ask.json {
        out::print(&format!(
            "{}\n",
            jsonfmt::dumps(&Value::Object(result), Shape::Pretty, false)
        ));
        return Ok(());
    }
    let (Some(i), Some(t)) = (i, target) else {
        out::print(&format!(
            "{}\n",
            notice.as_deref().unwrap_or(if stay {
                "this is the only crew tab"
            } else {
                "no crew project tab is open"
            })
        ));
        return Ok(());
    };
    out::print(&format!(
        "{} ({} of {})\n",
        crate::cmd::log::py_str(t.get("label")),
        i + 1,
        tabs.len()
    ));
    let mut err = String::new();
    if let Some(notice) = notice {
        err += &format!("rex-crew: {}\n", notice);
    }
    if let Some(note) = note {
        err += &format!("rex-crew: {}\n", note);
    }
    out::eprint(&err);
    Ok(())
}

fn text<'a>(arg: Option<&'a std::ffi::OsStr>, what: &str) -> Result<Option<&'a str>> {
    match arg {
        None => Ok(None),
        Some(a) => a
            .to_str()
            .map(Some)
            .ok_or_else(|| crew_err!("{} isn't valid UTF-8", what)),
    }
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP)
        .arg(Arg::pos("direction").maybe().choices(&["next", "prev"]))
        .arg(Arg::opt(&["--block"]))
        .arg(Arg::opt(&["--session"]))
        .arg(Arg::flag(&["--no-hosts"]))
        .arg(Arg::flag(&["--no-focus"]))
        .arg(Arg::opt(&["--client"]))
        .arg(Arg::flag(&["--app"]))
        .arg(Arg::flag(&["--refresh"]))
        .arg(Arg::flag(&["--json"]))
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    let result = (|| {
        let rex_bin = find_rex()?;
        if args.flag("refresh") {
            return refresh_cycle_cache(&rex_bin);
        }
        let Some(direction) = text(args.text("direction"), "the direction")? else {
            return Err(crew_err!(
                "say which way: `rex-crew cycle next` or `rex-crew cycle prev`"
            ));
        };
        let ask = Ask {
            next: direction == "next",
            block: text(args.text("block"), "--block")?,
            session: text(args.text("session"), "--session")?,
            no_hosts: args.flag("no_hosts"),
            no_focus: args.flag("no_focus"),
            client: text(args.text("client"), "--client")?,
            app: args.flag("app"),
            json: args.flag("json"),
        };
        cmd_cycle(&rex_bin, &ask)
    })();
    super::ended(result);
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture() -> Value {
        let path = format!(
            "{}/../tests/fixtures/pure/cycle.json",
            env!("CARGO_MANIFEST_DIR")
        );
        serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
    }

    /// A fixture row [name, host, session_id, blocks, open], labeled.
    fn row(r: &Value) -> Row {
        let mut row = Map::new();
        row.insert("name".into(), r[0].clone());
        let tab = if r[4].as_bool().unwrap() {
            json!({"session_id": r[2], "window_id": "w", "blocks": r[3]})
        } else {
            Value::Null
        };
        row.insert("tab".into(), tab);
        label_row(row, r[1].as_str())
    }

    fn tabs(f: &Value) -> Vec<Row> {
        let rows = |k: &str| f[k].as_array().unwrap().iter().map(row).collect();
        tab_order(rows("local"), rows("remote"))
    }

    #[test]
    fn fixture_order_and_moves() {
        let f = fixture();
        let all = tabs(&f);
        let labels: Vec<&Value> = all.iter().map(|r| &r["label"]).collect();
        let want: Vec<&Value> = f["order"].as_array().unwrap().iter().collect();
        assert_eq!(labels, want);
        for case in f["current_tab"].as_array().unwrap() {
            let a = &case["args"];
            let got = current_tab(&all, a[0].as_str(), a[1].as_str());
            assert_eq!(json!(got), case["want"], "{}", case["name"]);
        }
        for case in f["cycle_target"].as_array().unwrap() {
            let a = &case["args"];
            let n = match a[0].as_str().unwrap() {
                "all" => all.len(),
                "none" => 0,
                _ => 1,
            };
            let got = cycle_target(n, a[1] == "next", a[2].as_u64().map(|c| c as usize));
            assert_eq!(json!(got), case["want"], "{}", case["name"]);
        }
    }

    #[test]
    fn rounded_ages() {
        assert_eq!(round1(16.0), 16.0);
        assert_eq!(round1(0.25), 0.2);
        assert_eq!(round1(0.35), 0.3); // 0.35 is a little under in binary
        assert_eq!(round1(601.04999), 601.0);
    }
}
