//! `rex-crew statusline`: the crew line for a pane, from the relay's status
//! snapshot (and starting the relay when there is none); with --claude,
//! Claude Code's status line (claudeline.rs); --set-base and --remove.

use std::ffi::OsStr;

use serde_json::{Map, Value};

use crate::args::{self, Arg, Spec};
use crate::claudeline::{
    base_mode, claude_base_lines, claude_base_refresh, claude_info, info_variants,
    user_config_path, Part, CLAUDE_STATUSLINE_MARK,
};
use crate::cli::Invocation;
use crate::error::Result;
use crate::identity::statusline_identity;
use crate::mail::{read_snapshot, unread_mail_count};
use crate::out;
use crate::paths::var;
use crate::project::Project;
use crate::pyrepr::{py_int, short, squeeze};
use crate::relay::ensure_relay;
use crate::width::{cut_to_width, text_width};

const USAGE: &str = "usage: rex-crew statusline [-h] [--claude] [--base {show,run}]
                           [--set-base {show,run,off,default}] [--machine]
                           [--width WIDTH] [--color] [--remove]
                           [name]";

const HELP: &str = "print the crew status line for this pane (used by the agents' status lines)

positional arguments:
  name                  member (default: this pane's)

options:
  -h, --help            show this help message and exit
  --claude              run as Claude Code's statusLine command: read its JSON
                        on stdin and add a line with the model, effort and
                        context used
  --base {show,run}     with --claude: run your own statusLine command too,
                        and show its output (show) or not (run); default: the
                        \"statusline\" setting
  --set-base {show,run,off,default}
                        save what --claude does with your own statusLine
                        command, for this crew (or this machine with
                        --machine); default clears it
  --machine             with --set-base: for every crew on this machine
                        (config.json)
  --width WIDTH         columns available (default: $COLUMNS)
  --color               use ANSI colors
  --remove              take the crew status line out of the project's
                        .claude/settings.local.json
";

/// statusline's parser (the hidden options are in neither the usage nor the
/// help; tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP)
        .arg(Arg::pos("name").maybe())
        .arg(Arg::flag(&["--claude"]))
        .arg(Arg::opt(&["--base"]).choices(&["show", "run"]))
        .arg(Arg::opt(&["--set-base"]).choices(&["show", "run", "off", "default"]))
        .arg(Arg::flag(&["--machine"]))
        .arg(Arg::opt(&["--width"]).int())
        .arg(Arg::flag(&["--color"]))
        .arg(Arg::flag(&["--remove"]))
        .arg(Arg::opt(&["--claude-refresh"]).hidden())
        .arg(Arg::opt(&["--key"]).hidden())
        .arg(Arg::opt(&["--base-command"]).hidden())
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    if let Some(cache) = args.text("claude_refresh") {
        let key = args.text("key").map(|k| k.to_string_lossy().into_owned());
        let command = args.text("base_command").unwrap_or_default();
        return super::ended(claude_base_refresh(cache, key.as_deref(), command));
    }
    if let Some(mode) = args.text("set_base") {
        let mode = mode.to_string_lossy();
        return super::ended(set_base_mode(inv, &mode, args.flag("machine")));
    }
    if args.flag("machine") {
        out::eprint("rex-crew: --machine goes with --set-base\n");
        out::exit(1);
    }
    if args.flag("remove") {
        return super::ended(remove(inv));
    }
    // `int(os.environ.get("COLUMNS") or 0) or None`, when --width isn't given.
    let width = args
        .int("width")
        .or_else(|| py_int(&var("COLUMNS").unwrap_or_default()).filter(|w| *w != 0));
    if args.flag("claude") {
        return claude(inv, &args, width);
    }
    match crew_statusline(inv, args.text("name"), width, args.flag("color")) {
        Ok(Some(line)) if !line.is_empty() => out::print(&format!("{}\n", line)),
        Ok(_) => {}
        Err(e) => {
            out::eprint(&format!("rex-crew: {}\n", e));
            out::exit(1);
        }
    }
}

/// --claude: Claude Code's statusLine command. Claude Code shows nothing
/// when this fails, so it never fails: each part that can't be made is
/// left out (the crew line, Claude's own line, the user's own lines).
fn claude(inv: &Invocation, args: &args::Args, width: Option<i64>) {
    // Claude's JSON on stdin; input that isn't UTF-8 is none.
    let mut raw = Vec::new();
    let _ = std::io::Read::read_to_end(&mut std::io::stdin(), &mut raw);
    let data = String::from_utf8(raw).unwrap_or_default();
    let info = claude_info(&data);
    let mut lines: Vec<String> = Vec::new();
    let name = args.text("name").map(|n| n.to_string_lossy().into_owned());
    let mut ident = super::project_arg(inv)
        .ok()
        .and_then(|p| statusline_identity(p, name.as_deref()).ok().flatten());
    if let Some((project, name)) = ident.as_mut() {
        // What this pane runs, for status's RUNS (written only on a change).
        let model = |key: &str| {
            info.get("model")
                .and_then(|m| m.get(key))
                .and_then(Value::as_str)
                .unwrap_or("")
        };
        let _ = crate::models::seen(project, name, model("id"), model("display_name"));
        lines.push(crew_line(project, name, width, true));
    }
    let root = ident.as_ref().map(|(p, _)| p.root.as_str());
    let variants = info_variants(&info, root);
    if !variants.is_empty() {
        lines.push(fit_parts(&variants, width, true));
    }
    let base = args.text("base").map(|b| b.to_string_lossy().into_owned());
    let mode = match base.as_deref() {
        Some(b) if !b.is_empty() => Some(b),
        _ => base_mode(ident.as_ref().map(|(p, _)| p)),
    };
    if matches!(mode, Some("show") | Some("run")) {
        if let Ok(own) = claude_base_lines(&data) {
            if mode == Some("show") {
                lines.extend(own);
            }
        }
    }
    let lines: Vec<String> = lines.into_iter().filter(|l| !l.is_empty()).collect();
    if !lines.is_empty() {
        out::print(&format!("{}\n", lines.join("\n")));
    }
}

/// set_base_mode(args): save what --claude does with the user's own
/// statusLine command, for this crew, or this machine with --machine.
fn set_base_mode(inv: &Invocation, mode: &str, machine: bool) -> Result<()> {
    let value = match mode {
        "default" => None,
        "show" | "run" => Some(Value::from(mode)),
        _ => Some(Value::Bool(false)),
    };
    let set = |cfg: &mut Map<String, Value>| {
        if !matches!(cfg.get("statusline"), Some(Value::Object(_))) {
            cfg.insert("statusline".into(), Value::Object(Map::new()));
        }
        let Some(Value::Object(line)) = cfg.get_mut("statusline") else {
            return;
        };
        match &value {
            None => {
                line.shift_remove("base");
            }
            Some(v) => {
                line.insert("base".into(), v.clone());
            }
        }
        if line.is_empty() {
            cfg.shift_remove("statusline");
        }
    };
    let place = if machine {
        let path = user_config_path();
        let cfg = match std::fs::read(&path) {
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Some(Value::Object(Map::new())),
            Err(_) => None, // unreadable: never overwritten
            Ok(bytes) => String::from_utf8(bytes)
                .ok()
                .and_then(|text| crate::jsonfmt::loads(&text).ok()),
        };
        let Some(Value::Object(mut cfg)) = cfg else {
            return Err(crate::crew_err!(
                "{} isn't a JSON object; fix or remove {}",
                path,
                path
            ));
        };
        set(&mut cfg);
        let home = crate::paths::config_home();
        crate::fsx::makedirs(std::path::Path::new(&home)).map_err(|err| crate::fsx::FsError {
            path: home.clone(),
            err,
        })?;
        crate::fsx::write_json(&user_config_path(), &Value::Object(cfg))?;
        format!("this machine ({})", user_config_path())
    } else {
        let mut project = super::resolve(inv)?;
        {
            let mut locked = project.lock()?;
            if let Value::Object(cfg) = &mut locked.config {
                set(cfg);
            }
            locked.save_config()?;
        }
        format!("crew {}", project.name)
    };
    match value {
        None => out::print(&format!(
            "{}: base status line setting cleared ({})\n",
            place,
            if machine {
                "off unless a crew sets it"
            } else {
                "falls back to this machine's"
            }
        )),
        Some(v) => out::print(&format!(
            "{}: your own Claude Code statusLine command {}\n",
            place,
            match v.as_str() {
                Some("show") => "runs and is shown under the crew line",
                Some("run") => "runs in the background; its output isn't shown",
                _ => "doesn't run",
            }
        )),
    }
    out::print("  Claude Code panes pick it up on their next status line refresh.\n");
    Ok(())
}

/// --remove: take the crew status line out of the project's
/// .claude/settings.local.json (remove_project_statusline).
fn remove(inv: &Invocation) -> Result<()> {
    let project = super::resolve(inv)?;
    let path = crate::paths::join_all(&[&project.root, ".claude", "settings.local.json"]);
    let removed = match crate::fsx::read_json(&path) {
        Ok(Some(Value::Object(mut settings))) => {
            let ours = match settings.get("statusLine") {
                Some(Value::Object(line)) => {
                    let command = line
                        .get("command")
                        .map(|c| crate::cmd::log::py_str(Some(c)));
                    command.unwrap_or_default().contains(CLAUDE_STATUSLINE_MARK)
                }
                _ => false,
            };
            if ours {
                settings.shift_remove("statusLine");
                if settings.is_empty() {
                    std::fs::remove_file(&path).map_err(|err| crate::fsx::FsError {
                        path: path.clone(),
                        err,
                    })?;
                } else {
                    crate::fsx::write_json(&path, &Value::Object(settings))?;
                }
            }
            ours
        }
        _ => false,
    };
    out::print(&if removed {
        format!("removed the crew status line from {}\n", path)
    } else {
        "no crew status line to remove\n".to_string()
    });
    Ok(())
}

/// crew_statusline(args, width, color): the line, or None when this pane
/// isn't in a crew.
fn crew_statusline(
    inv: &Invocation,
    name: Option<&OsStr>,
    width: Option<i64>,
    color: bool,
) -> Result<Option<String>> {
    let project = super::project_arg(inv)?;
    // A name that isn't UTF-8 is no member's: never a line.
    let name = name.map(|n| n.to_string_lossy().into_owned());
    let Some((mut project, name)) = statusline_identity(project, name.as_deref())? else {
        return Ok(None);
    };
    Ok(Some(crew_line(&mut project, &name, width, color)))
}

/// crew_statusline() for a pane whose crew and name are known: the line
/// from the snapshot, starting the relay when there is none (e.g. Rex
/// restarted and nothing started it; never waited on).
fn crew_line(project: &mut Project, name: &str, width: Option<i64>, color: bool) -> String {
    let snap = read_snapshot(project);
    if snap.is_none() {
        let _ = ensure_relay(project, None, false);
    }
    fit_parts(&variants(project, name, snap.as_ref()), width, color)
}

fn part(text: impl Into<String>, color: Option<&'static str>) -> Part {
    (text.into(), color)
}

/// STATE_MARKS.
fn state_mark(state: &str) -> &'static str {
    match state {
        "working" | "running" => "●",
        "idle" => "○",
        "done" => "✓",
        "blocked" => "!",
        "error" | "stopped" => "✗",
        "shell" => "▪",
        "-" => "·",
        _ => "?",
    }
}

/// STATE_COLORS.
fn state_color(state: &str) -> Option<&'static str> {
    Some(match state {
        "working" | "running" => "33",
        "done" => "32",
        "blocked" => "1;31",
        "error" | "stopped" => "31",
        "idle" | "shell" | "-" => "2",
        _ => return None,
    })
}

/// `int(x or 0)` for a snapshot count read_snapshot() has cleaned.
fn count(v: Option<&Value>) -> i128 {
    match v {
        Some(Value::Number(n)) => n
            .as_i64()
            .map(i128::from)
            .or_else(|| n.as_u64().map(i128::from))
            .unwrap_or(0),
        _ => 0,
    }
}

/// statusline_variants(project, name, snap): the line from the most
/// detailed form to the shortest, each a list of (text, color) parts.
fn variants(project: &Project, name: &str, snap: Option<&Map<String, Value>>) -> Vec<Vec<Part>> {
    // {m["name"]: m}: a later record of a name wins.
    let mut members: Vec<(&str, &Map<String, Value>)> = Vec::new();
    if let Some(Value::Array(list)) = snap.and_then(|s| s.get("members")) {
        for m in list.iter().filter_map(Value::as_object) {
            let n = m.get("name").and_then(Value::as_str).unwrap_or_default();
            members.retain(|(k, _)| *k != n);
            members.push((n, m));
        }
    }
    let record = |n: &str| members.iter().find(|(k, _)| *k == n).map(|(_, m)| *m);
    let state = |n: &str| -> Option<&str> {
        snap?;
        record(n)?.get("state")?.as_str().filter(|s| !s.is_empty())
    };
    let mark = |n: &str, words: bool| -> Vec<Part> {
        let Some(st) = state(n) else {
            return vec![part(n, None)];
        };
        let mut text = state_mark(st).to_string();
        if words && !matches!(st, "idle" | "shell" | "running") {
            text = format!("{} {}", text, st);
        }
        vec![part(format!("{} ", n), None), part(text, state_color(st))]
    };
    let sep = part(" │ ", Some("2"));
    if name == "leader" {
        let crew: Vec<&str> = project
            .members()
            .iter()
            .filter_map(|m| m["name"].as_str())
            .collect();
        let kind = part(format!(" · {} crew", project.kind.word()), Some("2"));
        let mut pending: i128 = members.iter().map(|(_, m)| count(m.get("pending"))).sum();
        pending += count(snap.and_then(|s| s.get("outbox")));
        // Read now: it changes between snapshots.
        let mail = match unread_mail_count(project) {
            Ok(n) => i128::from(n),
            Err(_) => count(snap.and_then(|s| s.get("mail"))),
        };
        let mut tail = if mail != 0 {
            vec![
                sep.clone(),
                part(format!("✉ {} unread", mail), Some("1;33")),
            ]
        } else {
            Vec::new()
        };
        if pending != 0 {
            tail.push(if tail.is_empty() {
                sep.clone()
            } else {
                part(" · ", Some("2"))
            });
            tail.push(part(format!("{} queued", pending), Some("33")));
        }
        if snap.is_none() {
            tail = vec![sep.clone(), part("crew status starting…", Some("2"))];
        }
        let title = part(format!("◆ {}", project.name), Some("1"));
        let head = vec![title.clone(), part(" · leader", None)];
        let crew_parts = |words: bool, spacer: &str| -> Vec<Part> {
            let mut parts = Vec::new();
            for (i, n) in crew.iter().enumerate() {
                if i > 0 {
                    parts.push(part(spacer, None));
                }
                parts.extend(mark(n, words));
            }
            if parts.is_empty() {
                parts.push(part("no crew yet", Some("2")));
            }
            parts
        };
        let join = |pieces: Vec<Vec<Part>>| pieces.concat();
        return vec![
            join(vec![
                head.clone(),
                vec![kind, sep.clone()],
                crew_parts(true, "  "),
                tail.clone(),
            ]),
            join(vec![
                head.clone(),
                vec![sep.clone()],
                crew_parts(true, "  "),
                tail.clone(),
            ]),
            join(vec![
                head.clone(),
                vec![sep.clone()],
                crew_parts(false, "  "),
                tail,
            ]),
            join(vec![vec![title, sep], crew_parts(false, " ")]),
            head,
        ];
    }
    let role = project
        .member(name)
        .and_then(|m| m.get("role"))
        .and_then(Value::as_str)
        .unwrap_or_default();
    let role = short(role, 40);
    let mine = count(record(name).and_then(|m| m.get("pending")));
    let head = vec![
        part(format!("◇ {}", project.name), Some("1")),
        part(format!(" · {}", name), None),
        part(" (crew)", Some("2")),
    ];
    let lead = [vec![sep.clone()], mark("leader", true)].concat();
    let tail = if mine != 0 {
        vec![sep.clone(), part(format!("✉ {} waiting", mine), Some("33"))]
    } else {
        Vec::new()
    };
    let title = part(format!("◇ {} · {}", project.name, name), Some("1"));
    let with_role = if role.is_empty() {
        Vec::new()
    } else {
        vec![part(format!(" · {}", role), Some("2"))]
    };
    vec![
        [head.clone(), with_role, lead.clone(), tail.clone()].concat(),
        [head, lead, tail].concat(),
        [vec![title.clone(), sep], mark("leader", false)].concat(),
        vec![title],
    ]
}

/// fit_parts(variants, width, color): the first form that fits in width,
/// less the 4 columns Claude Code keeps (10 at least), rendered; the
/// shortest one cut down when none does. No width (or 0): the first.
fn fit_parts(variants: &[Vec<Part>], width: Option<i64>, color: bool) -> String {
    let render = |parts: &[Part]| -> String {
        parts
            .iter()
            .map(|(t, c)| match c {
                Some(c) if color => format!("\x1b[{}m{}\x1b[0m", c, t),
                _ => t.clone(),
            })
            .collect()
    };
    let limit = width
        .filter(|w| *w != 0)
        .map(|w| w.saturating_sub(4).max(10));
    for parts in variants {
        let fits = match limit {
            None => true,
            Some(l) => {
                parts
                    .iter()
                    .map(|(t, _)| text_width(t) as i128)
                    .sum::<i128>()
                    <= i128::from(l)
            }
        };
        if fits {
            return render(parts);
        }
    }
    let last: String = variants
        .last()
        .map(|p| p.iter().map(|(t, _)| t.as_str()).collect())
        .unwrap_or_default();
    cut_to_width(&squeeze(&last), limit.unwrap_or(i64::MAX))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn parts(texts: &[&str]) -> Vec<Part> {
        texts.iter().map(|t| part(*t, Some("2"))).collect()
    }

    #[test]
    fn fitting() {
        let v = vec![
            parts(&["0123456789", "abcdef"]),
            parts(&["0123", "45678 9ab"]),
        ];
        assert_eq!(fit_parts(&v, None, false), "0123456789abcdef");
        assert_eq!(fit_parts(&v, Some(0), false), "0123456789abcdef");
        assert_eq!(fit_parts(&v, Some(20), false), "0123456789abcdef");
        assert_eq!(fit_parts(&v, Some(19), false), "012345678 9ab");
        // None fits: the shortest, squeezed and cut (10 columns at least).
        assert_eq!(fit_parts(&v, Some(-3), false), "012345678…");
        assert_eq!(
            fit_parts(&v, Some(20), true),
            "\x1b[2m0123456789\x1b[0m\x1b[2mabcdef\x1b[0m"
        );
    }
}
