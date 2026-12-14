//! The agents a crew can run and what each takes: AGENT_PRESETS,
//! Project.preset(), and a member's effort and model with where each comes
//! from (member_setting(), agent_own_default(), settings_summary()), as
//! bin/rex-crew has them.

use serde_json::{json, Map, Value};

use crate::crew_err;
use crate::error::Result;
use crate::fsx::read_json;
use crate::paths::{basename, expanduser, join, join_all, normpath, var_set};
use crate::project::{get_str, Project, SETTINGS};
use crate::pyrepr::{is_space, str_repr, strip};
use crate::selfstart::{cli_name, shlex_quote};

const CODEX_STATUS_LINE: &str = "tui.status_line=[\"thread-title\",\"run-state\",\
                                 \"model-with-reasoning\",\"context-remaining\",\"git-branch\"]";

/// AGENT_PRESETS[agent], or None.
pub fn builtin_preset(agent: &str) -> Option<Value> {
    let network = "sandbox_workspace_write.network_access=true";
    Some(match agent {
        "claude" => json!({
            "start": ["claude", "--permission-mode", "auto", "-n", "{project}/{name}"],
            "resume": ["claude", "--resume", "{session}", "--permission-mode", "auto",
                       "-n", "{project}/{name}"],
            "statusline": ["--settings", "{claude_settings}"],
            "prompt": "positional",
            "session": "reported",
            "session_flag": "--resume",
            "reports_state": true,
            "input_marker": "\u{276f}",
            "submit_delay": 0.6,
            "effort_args": ["--effort", "{effort}"],
            "efforts": ["low", "medium", "high", "xhigh", "max"],
            "effort_flags": ["--effort"],
            "model_args": ["--model", "{model}"],
            "model_flags": ["--model"],
        }),
        "codex" => json!({
            "start": ["codex", "--approve-for-me", "-c", network],
            "resume": ["codex", "resume", "{session}", "--approve-for-me", "-c", network],
            "resume_last": ["codex", "resume", "--last", "--approve-for-me", "-c", network],
            "statusline": ["-c", CODEX_STATUS_LINE],
            "rename": "/rename {project}/{name}",
            "status_required": true,
            "reports_state": true,
            "prompt": "positional",
            "session": "codex",
            "submit_delay": 0.6,
            "effort_args": ["-c", "model_reasoning_effort=\"{effort}\""],
            "efforts": ["none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"],
            "effort_flags": ["model_reasoning_effort"],
            "model_args": ["-m", "{model}"],
            "model_flags": ["-m", "--model", "model"],
        }),
        "opencode" => json!({
            "start": ["opencode", "--auto", "--session", "{session}"],
            "resume": ["opencode", "--auto", "--session", "{session}"],
            "env": {"OPENCODE_CLI_CONFIG_CONTENT": "{opencode_cli_config}"},
            "prompt": "--prompt",
            "session": "assigned",
            "session_prefix": "ses_rc",
            "reports_state": true,
            "submit_delay": 0.5,
        }),
        "shell" => json!({
            "start": null,
            "prompt": "none",
            "session": "none",
            "submit_delay": 0.1,
        }),
        _ => return None,
    })
}

/// project.preset(agent): the built-in preset with the crew's own "agents"
/// entry over it. "agents" that isn't an object, or an entry of it that
/// isn't a non-empty one, defines nothing.
pub fn preset(project: &Project, agent: &str) -> Result<Map<String, Value>> {
    let mut base = match builtin_preset(agent) {
        Some(Value::Object(p)) => p,
        _ => Map::new(),
    };
    let own = project.config.get("agents").and_then(Value::as_object);
    if let Some(Value::Object(own)) = own.and_then(|agents| agents.get(agent)) {
        for (key, value) in own {
            base.insert(key.clone(), value.clone());
        }
    }
    if base.is_empty() {
        return Err(crew_err!(
            "unknown agent {}; define it under \"agents\" in {}",
            str_repr(agent),
            project.config_path
        ));
    }
    Ok(base)
}

/// known_preset(project, agent): None for an agent nobody defined.
pub fn known_preset(project: &Project, agent: &str) -> Option<Map<String, Value>> {
    preset(project, agent).ok()
}

/// project.cli(): how agents should call rex-crew for this project. The
/// project is named by its path, not looked up from the pane: agents may
/// run their tools outside the pane, or in a sandbox that can't read
/// rex-crew's state.
pub fn cli(project: &Project) -> String {
    format!("{} -p {}", cli_name(), shlex_quote(project.selector()))
}

/// project.leader_cfg(): the leader as a member, named "leader".
pub fn leader_cfg(project: &Project) -> Value {
    let mut leader = match project.config.get("leader") {
        Some(Value::Object(l)) => l.clone(),
        _ => Map::new(),
    };
    leader.entry("agent").or_insert(json!("claude"));
    leader.insert("name".to_string(), json!("leader"));
    Value::Object(leader)
}

fn name_of(member: &Value) -> &str {
    get_str(member, "name").unwrap_or_default()
}

pub fn agent_of(member: &Value) -> &str {
    get_str(member, "agent").unwrap_or_default()
}

/// project.member_cwd(member).
pub fn member_cwd(project: &Project, member: &Value) -> String {
    let cwd = get_str(member, "cwd")
        .filter(|c| !c.is_empty())
        .unwrap_or(".");
    normpath(&join(&project.root, &expanduser(cwd)))
}

/// default_model(project, agent): the crew's default model for an agent. A
/// plain string (from before) counts for the leader's agent only.
pub fn default_model(project: &Project, agent: &str) -> Option<String> {
    match project.config.get("defaults").and_then(|d| d.get("model")) {
        Some(Value::Object(models)) => models.get(agent).and_then(Value::as_str),
        Some(Value::String(model)) if !model.is_empty() => {
            (agent_of(&leader_cfg(project)) == agent).then_some(model.as_str())
        }
        _ => None,
    }
    .map(str::to_string)
}

/// Where member_setting() found a value.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Source {
    Own,
    CrewDefault,
}

/// member_setting(project, member, key): a member's effort or model, its own,
/// else the crew's default (which reaches crew members, not the leader).
pub fn member_setting(project: &Project, member: &Value, key: &str) -> Option<(String, Source)> {
    if let Some(own) = get_str(member, key).filter(|v| !v.is_empty()) {
        return Some((own.to_string(), Source::Own));
    }
    if name_of(member) == "leader" {
        return None;
    }
    let value = if key == "model" {
        default_model(project, agent_of(member))
    } else {
        let defaults = project.config.get("defaults");
        defaults.and_then(|d| get_str(d, key)).map(str::to_string)
    };
    value
        .filter(|v| !v.is_empty())
        .map(|v| (v, Source::CrewDefault))
}

/// str_list(value): a list's strings; nothing for what isn't a list.
pub fn str_list(value: Option<&Value>) -> Vec<&str> {
    match value {
        Some(Value::Array(items)) => items.iter().filter_map(Value::as_str).collect(),
        _ => Vec::new(),
    }
}

fn present(preset: &Map<String, Value>, key: &str) -> bool {
    preset.get(key).is_some_and(|v| !v.is_null())
}

/// uses_placeholder(preset, key): "{key}" in one of the preset's commands.
pub fn uses_placeholder(preset: &Map<String, Value>, key: &str) -> bool {
    let token = format!("{{{}}}", key);
    ["start", "resume", "resume_last"]
        .iter()
        .any(|k| str_list(preset.get(*k)).iter().any(|a| a.contains(&token)))
}

/// setting_supported(preset, key).
pub fn setting_supported(preset: &Map<String, Value>, key: &str) -> bool {
    present(preset, &format!("{}_args", key)) || uses_placeholder(preset, key)
}

/// raw_setting_args(preset, member, key): raw "args" that already set this
/// (such as --effort medium).
pub fn raw_setting_args<'a>(
    preset: &Map<String, Value>,
    member: &'a Value,
    key: &str,
) -> Vec<&'a str> {
    let flags = str_list(preset.get(&format!("{}_flags", key)));
    str_list(member.get("args"))
        .into_iter()
        .filter(|a| {
            flags
                .iter()
                .any(|f| a == f || a.strip_prefix(f).is_some_and(|rest| rest.starts_with('=')))
        })
        .collect()
}

/// tilde(path): "~/..." for a path in the home folder.
pub fn tilde(path: &str) -> String {
    let home = expanduser("~");
    match path.strip_prefix(&home) {
        Some(rest) if rest.is_empty() || rest.starts_with('/') => format!("~{}", rest),
        _ => path.to_string(),
    }
}

/// agent_family(project, member): which agent program a member runs (claude,
/// codex, opencode), for reading its own settings.
pub fn agent_family(project: &Project, member: &Value) -> Option<&'static str> {
    let preset = known_preset(project, agent_of(member)).unwrap_or_default();
    let program = match preset.get("start") {
        Some(Value::Array(start)) => start.first().and_then(Value::as_str).unwrap_or(""),
        _ => "",
    };
    for name in [agent_of(member).to_string(), basename(program)] {
        for family in ["claude", "codex", "opencode"] {
            let rest = name.strip_prefix(family);
            if rest.is_some_and(|r| r.is_empty() || r.starts_with('-')) {
                return Some(family);
            }
        }
    }
    None
}

/// read_settings_file(path): the object in a settings file; None for a file
/// that is missing, not JSON, not UTF-8 or not an object.
fn read_settings_file(path: &str) -> Option<Map<String, Value>> {
    match read_json(path) {
        Ok(Some(Value::Object(data))) => Some(data),
        _ => None,
    }
}

/// str.splitlines().
pub fn splitlines(text: &str) -> Vec<&str> {
    let mut lines = Vec::new();
    let mut start = 0;
    let mut chars = text.char_indices().peekable();
    while let Some((at, c)) = chars.next() {
        let ends = matches!(
            c,
            '\n' | '\r'
                | '\x0b'
                | '\x0c'
                | '\x1c'
                | '\x1d'
                | '\x1e'
                | '\u{85}'
                | '\u{2028}'
                | '\u{2029}'
        );
        if !ends {
            continue;
        }
        lines.push(&text[start..at]);
        start = at + c.len_utf8();
        if c == '\r' {
            if let Some((_, '\n')) = chars.peek() {
                chars.next();
                start += 1;
            }
        }
    }
    if start < text.len() {
        lines.push(&text[start..]);
    }
    lines
}

/// A line of Codex's config.toml that sets `key` to a string:
/// ^\s*KEY\s*=\s*"([^"]*)"\s*(?:#.*)?$
fn toml_string<'a>(line: &'a str, key: &str) -> Option<&'a str> {
    let rest = line.trim_start_matches(is_space).strip_prefix(key)?;
    let rest = rest.trim_start_matches(is_space).strip_prefix('=')?;
    let rest = rest.trim_start_matches(is_space).strip_prefix('"')?;
    let (value, rest) = rest.split_once('"')?;
    let rest = rest.trim_start_matches(is_space);
    // "." stops at a newline, which a line from splitlines() can't hold.
    (rest.is_empty() || rest.starts_with('#')).then_some(value)
}

/// codex_top_setting(path, key): a top-level string key of Codex's
/// config.toml (before any [table]).
fn codex_top_setting(path: &str, key: &str) -> Option<String> {
    let bytes = std::fs::read(path).ok()?;
    let text = String::from_utf8_lossy(&bytes);
    for line in splitlines(&text) {
        if strip(line).starts_with('[') {
            break;
        }
        if let Some(value) = toml_string(line, key).filter(|v| !v.is_empty()) {
            return Some(value.to_string());
        }
    }
    None
}

/// agent_own_default(project, member, key): (value, where) the agent itself
/// falls back to when rex-crew passes no effort or model: Claude Code's
/// settings files, Codex's config.toml, OpenCode's config.
pub fn agent_own_default(project: &Project, member: &Value, key: &str) -> Option<(String, String)> {
    let string_in = |path: &str, field: &str| match read_settings_file(path)?.get(field) {
        Some(Value::String(v)) if !v.is_empty() => Some(v.clone()),
        _ => None,
    };
    match agent_family(project, member)? {
        "claude" => {
            let field = if key == "effort" {
                "effortLevel"
            } else {
                "model"
            };
            let cwd = member_cwd(project, member);
            let user_dir = var_set("CLAUDE_CONFIG_DIR").unwrap_or_else(|| expanduser("~/.claude"));
            [
                join_all(&[&cwd, ".claude", "settings.local.json"]),
                join_all(&[&cwd, ".claude", "settings.json"]),
                join(&user_dir, "settings.json"),
            ]
            .iter()
            .find_map(|path| string_in(path, field).map(|v| (v, tilde(path))))
        }
        "codex" => {
            let field = if key == "effort" {
                "model_reasoning_effort"
            } else {
                "model"
            };
            let home = var_set("CODEX_HOME").unwrap_or_else(|| expanduser("~/.codex"));
            let path = join(&home, "config.toml");
            codex_top_setting(&path, field).map(|v| (v, tilde(&path)))
        }
        "opencode" if key == "model" => {
            let xdg = var_set("XDG_CONFIG_HOME").unwrap_or_else(|| expanduser("~/.config"));
            ["opencode.json", "config.json"]
                .iter()
                .map(|name| join_all(&[&xdg, "opencode", name]))
                .find_map(|path| string_in(&path, "model").map(|v| (v, tilde(&path))))
        }
        _ => None,
    }
}

/// "%-Ns" % text: padded on the right to N characters.
fn padded(text: &str, width: usize) -> String {
    let len = text.chars().count();
    format!("{}{}", text, " ".repeat(width.saturating_sub(len)))
}

/// settings_summary(project): a line for each pane with its effective effort
/// and model, and where each comes from, the agent's own settings included.
pub fn settings_summary(project: &Project) -> Vec<String> {
    let mut everyone = vec![leader_cfg(project)];
    everyone.extend(project.members().iter().cloned());
    let mut lines = Vec::new();
    for member in &everyone {
        let agent = agent_of(member);
        // An agent nobody defined must not stop `config` or `set` from
        // showing the rest; it can't start anyway, and `up` says so.
        let preset = known_preset(project, agent);
        let mut parts = Vec::new();
        for key in SETTINGS {
            if preset.as_ref().is_some_and(|p| !present(p, "start")) {
                parts.push(format!("{} -", key)); // a plain shell: nothing to pass it to
                continue;
            }
            let Some((value, source)) = member_setting(project, member, key) else {
                parts.push(match agent_own_default(project, member, key) {
                    Some((own, place)) => format!("{} {} (from {})", key, own, place),
                    None => format!("{} -", key),
                });
                continue;
            };
            let mut text = format!("{} {}", key, value);
            if source == Source::CrewDefault {
                text.push_str(" (crew default)");
            }
            match &preset {
                None => text.push_str(" (agent not defined)"),
                Some(p) if !setting_supported(p, key) => {
                    text.push_str(&format!(" (ignored by {})", agent));
                }
                Some(p) if !raw_setting_args(p, member, key).is_empty() => {
                    text.push_str(" (overridden by args)");
                }
                Some(_) => {}
            }
            parts.push(text);
        }
        lines.push(format!(
            "{} {} {}",
            padded(name_of(member), 12),
            padded(agent, 9),
            parts.join(", ")
        ));
    }
    lines
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lines_as_str_splitlines() {
        assert_eq!(
            splitlines("a\nb\r\nc\rd\x0ce\u{2028}f\n"),
            ["a", "b", "c", "d", "e", "f"]
        );
        assert_eq!(splitlines("\n\na"), ["", "", "a"]);
        assert!(splitlines("").is_empty());
    }

    #[test]
    fn codex_lines() {
        let got = |line| toml_string(line, "model");
        assert_eq!(got("model = \"gpt-6\""), Some("gpt-6"));
        assert_eq!(got("  model=\"gpt-6\"   # mine"), Some("gpt-6"));
        assert_eq!(got("model = \"\""), Some(""));
        assert_eq!(got("model = \"a\" b"), None);
        assert_eq!(got("model = 'a'"), None);
        assert_eq!(got("model_provider = \"x\""), None);
        assert_eq!(got("model = \"a\"\"b\""), None);
    }
}
