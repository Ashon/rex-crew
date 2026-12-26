//! The agents a crew can run and what each takes: AGENT_PRESETS,
//! Project.preset(), and a member's effort and model with where each comes
//! from (member_setting(), agent_own_default(), settings_summary()), and
//! setting one (check_setting(), apply_setting(), apply_default()), as
//! bin/rex-crew has them.

use std::collections::BTreeSet;

use serde_json::{json, Map, Value};

use crate::cmd::log::py_str;
use crate::crew_err;
use crate::error::Result;
use crate::fsx::read_json;
use crate::paths::{basename, expanduser, join, join_all, normpath, var_set};
use crate::project::{get_str, Project, SETTINGS};
use crate::pyrepr::{is_space, str_repr, strip, truthy};
use crate::selfstart::{cli_name, shlex_quote};

/// The environment Codex passes on to rex-crew's MCP server: Codex starts
/// stdio servers with only a few variables of its own, and the server needs
/// the pane's identity and rex-crew's homes to find its crew and caller.
const CODEX_MCP_ENV: &str = "mcp_servers.rex-crew.env_vars=[\"REX_SERVER\",\"REX_BLOCK\",\
    \"REX_SESSION\",\"REX_BIN\",\"REX_CREW_PROJECT\",\"REX_CREW_NAME\",\"REX_CREW_HOME\",\
    \"REX_CREW_CONFIG_HOME\",\"REX_CREW_HOSTS\"]";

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
            // first among the extra arguments: --mcp-config takes every word
            // up to the next option (the prompt too, at the end)
            "mcp": ["--mcp-config", "{claude_mcp_config}"],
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
            "mcp": ["-c", "mcp_servers.rex-crew.command={mcp_command_toml}",
                    "-c", "mcp_servers.rex-crew.args=[\"mcp\"]", "-c", CODEX_MCP_ENV],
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

pub fn name_of(member: &Value) -> &str {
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
    /// This machine's default, for every crew (config.json in the config
    /// home): "defaults" for crew members, "leader" for leaders.
    Machine,
}

/// machine_setting(member, key): this machine's default effort or model for
/// a member: config.json's "defaults" for a crew member, its "leader" for
/// the leader. The effort is one value; the model is per agent, by the
/// agent's name in the crew ({"claude": "opus"}).
pub fn machine_setting(member: &Value, key: &str) -> Option<String> {
    let section = if name_of(member) == "leader" {
        "leader"
    } else {
        "defaults"
    };
    let config = crate::claudeline::read_user_config();
    let value = config.get(section)?.get(key)?;
    let value = if key == "model" {
        value.get(agent_of(member))?
    } else {
        value
    };
    value.as_str().filter(|v| !v.is_empty()).map(str::to_string)
}

/// member_setting(project, member, key): a member's effort or model, its own,
/// else the crew's default (which reaches crew members, not the leader),
/// else this machine's (machine_setting()).
pub fn member_setting(project: &Project, member: &Value, key: &str) -> Option<(String, Source)> {
    if let Some(own) = get_str(member, key).filter(|v| !v.is_empty()) {
        return Some((own.to_string(), Source::Own));
    }
    let machine = || machine_setting(member, key).map(|v| (v, Source::Machine));
    if name_of(member) == "leader" {
        return machine();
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
        .or_else(machine)
}

/// str_list(value): a list's strings; nothing for what isn't a list.
pub fn str_list(value: Option<&Value>) -> Vec<&str> {
    match value {
        Some(Value::Array(items)) => items.iter().filter_map(Value::as_str).collect(),
        _ => Vec::new(),
    }
}

/// preset.get(key) is not None.
pub fn present(preset: &Map<String, Value>, key: &str) -> bool {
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

/// effort_levels(preset): the effort levels an agent takes; none when it
/// takes any.
pub fn effort_levels(preset: &Map<String, Value>) -> Vec<&str> {
    str_list(preset.get("efforts"))
}

/// check_setting(project, agent, key, value): refuses an effort the agent
/// doesn't accept; a note when it ignores the setting.
pub fn check_setting(
    project: &Project,
    agent: &str,
    key: &str,
    value: &str,
) -> Result<Option<String>> {
    let preset = preset(project, agent)?;
    if !setting_supported(&preset, key) {
        return Ok(Some(format!(
            "{} has no {} option; it is ignored for this agent",
            agent, key
        )));
    }
    let levels = effort_levels(&preset);
    if key == "effort" && !levels.is_empty() && !levels.contains(&value) {
        return Err(crew_err!(
            "{} takes effort {}, not {}",
            agent,
            levels.join(", "),
            str_repr(value)
        ));
    }
    Ok(None)
}

/// Claude Code's model aliases; each may end in "[1m]".
const CLAUDE_ALIASES: [&str; 5] = ["opus", "sonnet", "haiku", "fable", "opusplan"];

/// looks_like_id(rest): a model id's tail: letters, digits and . - _ : @.
fn looks_like_id(rest: &str) -> bool {
    !rest.is_empty()
        && rest
            .chars()
            .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || ".-_:@".contains(c))
}

/// claude_knows(model): one of Claude Code's aliases, or a model id: the
/// API's (claude-...), Vertex's (claude-...@date), Bedrock's
/// ([region.]anthropic.claude-... or an ARN); each may end in "[1m]".
fn claude_knows(model: &str) -> bool {
    let model = model.strip_suffix("[1m]").unwrap_or(model);
    if CLAUDE_ALIASES.contains(&model) || model.starts_with("arn:aws:bedrock:") {
        return true;
    }
    let mut id = model;
    for region in ["us.", "eu.", "apac.", "global.", "jp.", "au."] {
        id = id.strip_prefix(region).unwrap_or(id);
    }
    id = id.strip_prefix("anthropic.").unwrap_or(id);
    id.strip_prefix("claude-").is_some_and(looks_like_id)
}

/// codex_knows(model): an OpenAI model id: gpt-..., o1..o9 (o4-mini), codex-...
fn codex_knows(model: &str) -> bool {
    let reasoning = model
        .strip_prefix('o')
        .is_some_and(|r| r.starts_with(|c: char| c.is_ascii_digit()) && looks_like_id(r));
    reasoning
        || model.strip_prefix("gpt-").is_some_and(looks_like_id)
        || model.strip_prefix("codex-").is_some_and(looks_like_id)
}

/// model_doubt(agent, model): why `model` doesn't look like a model the
/// built-in Claude Code or Codex knows; None when it does, or for any
/// other agent (rex-crew can't tell). A typo here would only show when
/// the agent starts.
pub fn model_doubt(agent: &str, model: &str) -> Option<String> {
    let knows = match agent {
        "claude" => claude_knows(model),
        "codex" => codex_knows(model),
        _ => return None,
    };
    if knows {
        return None;
    }
    let takes = if agent == "claude" {
        "an alias (opus, sonnet, haiku, fable, opusplan; each may end in [1m]) or a model id \
         such as claude-opus-5-5"
    } else {
        "an OpenAI model id such as gpt-5.5, o4-mini or codex-mini-latest"
    };
    Some(format!(
        "{} isn't a model {} knows: it takes {}",
        str_repr(model),
        agent,
        takes
    ))
}

/// check_model(agent, model, force): refuses a model the agent doesn't
/// seem to know (model_doubt()) unless `force`; nothing to check when the
/// model is cleared.
pub fn check_model(agent: &str, model: &str, force: bool) -> Result<()> {
    if force || clears(model) {
        return Ok(());
    }
    match model_doubt(agent, model) {
        Some(why) => Err(crew_err!(
            "{}; check the name, or pass --force to use it anyway (a model the agent \
             doesn't have fails when it starts)",
            why
        )),
        None => Ok(()),
    }
}

/// CLEAR_VALUES: what clears a setting.
pub fn clears(value: &str) -> bool {
    value.is_empty() || value == "default"
}

/// apply_setting(project, target, key, value): set or clear (value
/// "default") an effort or model on a member or the leader. `target` is a
/// copy of its config for the caller to put back; the notes to print. (The
/// Python's branch for a target without an "agent" is never taken: every
/// member and the leader have one once the config is read.)
pub fn apply_setting(
    project: &Project,
    target: &mut Map<String, Value>,
    key: &str,
    value: &str,
) -> Result<Vec<String>> {
    if clears(value) {
        target.shift_remove(key);
        return Ok(Vec::new());
    }
    let member = Value::Object(target.clone());
    let agent = agent_of(&member);
    let mut notes = Vec::new();
    notes.extend(check_setting(project, agent, key, value)?);
    let raw = raw_setting_args(&preset(project, agent)?, &member, key);
    if !raw.is_empty() {
        notes.push(format!(
            "\"args\" sets the {} too ({}) and wins; remove it with `rex-crew add {} --arg ...` \
             to use this setting",
            key,
            raw.join(" "),
            member
                .get("name")
                .map(|n| py_str(Some(n)))
                .unwrap_or_default()
        ));
    }
    target.insert(key.to_string(), json!(value));
    Ok(notes)
}

/// default_models(project): the crew's default model per agent. A plain
/// string (from before) counts for the leader's agent only.
pub fn default_models(project: &Project) -> Map<String, Value> {
    match project.config.get("defaults").and_then(|d| d.get("model")) {
        Some(Value::Object(models)) => models.clone(),
        Some(Value::String(model)) if !model.is_empty() => {
            let mut models = Map::new();
            models.insert(agent_of(&leader_cfg(project)).to_string(), json!(model));
            models
        }
        _ => Map::new(),
    }
}

/// apply_default(project, key, value, agent): set or clear (value "default")
/// a crew default in project.config. The effort is shared: refused when no
/// agent of the crew (the leader's included) takes it, a note for those that
/// don't. The model is per agent, the leader's agent unless given. The notes
/// to print. Nothing is changed when it refuses.
pub fn apply_default(
    project: &mut Project,
    key: &str,
    value: &str,
    agent: Option<&str>,
) -> Result<Vec<String>> {
    let mut defaults = match project.config.get("defaults") {
        Some(Value::Object(d)) => d.clone(),
        _ => Map::new(),
    };
    let leader_agent = agent_of(&leader_cfg(project)).to_string();
    let member_agents: BTreeSet<String> = project
        .members()
        .iter()
        .map(|m| agent_of(m).to_string())
        .collect();
    let agent = agent.filter(|a| !a.is_empty());
    let mut notes = Vec::new();
    if key == "effort" {
        if agent.is_some() {
            return Err(crew_err!(
                "--agent goes with model; the effort default is shared and each agent checks it \
                 against its own levels"
            ));
        }
        if clears(value) {
            defaults.shift_remove("effort");
        } else {
            let mut all = member_agents.clone();
            all.insert(leader_agent.clone());
            let (mut takers, mut levels) = (0, Vec::new());
            for a in &all {
                // Not built in or defined: passed through.
                let Some(preset) = known_preset(project, a) else {
                    takers += 1;
                    continue;
                };
                if !setting_supported(&preset, "effort") {
                    if member_agents.contains(a) {
                        notes.push(format!("{} has no effort option; its members ignore it", a));
                    }
                    continue;
                }
                let takes = effort_levels(&preset);
                if !takes.is_empty() && !takes.contains(&value) {
                    levels.push(format!("{}: {}", a, takes.join(", ")));
                    if member_agents.contains(a) {
                        notes.push(format!(
                            "{} doesn't take effort {}; its members start without it",
                            a,
                            str_repr(value)
                        ));
                    }
                } else {
                    takers += 1;
                }
            }
            if takers == 0 && !levels.is_empty() {
                return Err(crew_err!(
                    "no agent of this crew takes effort {} ({})",
                    str_repr(value),
                    levels.join("; ")
                ));
            }
            defaults.insert("effort".to_string(), json!(value));
        }
    } else {
        // A named --agent must exist (a typo would store a model nobody
        // gets); the leader's own agent passes through like it does
        // everywhere else.
        let preset = match agent {
            Some(named) => Some(preset(project, named)?),
            None => known_preset(project, &leader_agent),
        };
        let agent = agent.unwrap_or(&leader_agent);
        let mut models = default_models(project);
        if clears(value) {
            models.shift_remove(agent);
        } else {
            if preset.is_some_and(|p| !setting_supported(&p, "model")) {
                return Err(crew_err!("{} has no model option", agent));
            }
            models.insert(agent.to_string(), json!(value));
            if !member_agents.contains(agent) {
                notes.push(format!("no crew member runs {} yet", agent));
            }
        }
        if models.is_empty() {
            defaults.shift_remove("model");
        } else {
            defaults.insert("model".to_string(), Value::Object(models));
        }
    }
    if let Value::Object(config) = &mut project.config {
        if defaults.is_empty() {
            config.shift_remove("defaults");
        } else {
            config.insert("defaults".to_string(), Value::Object(defaults));
        }
    }
    Ok(notes)
}

/// default_reach(project, key, agent): which members a crew default reaches,
/// as text.
pub fn default_reach(project: &Project, key: &str, agent: Option<&str>) -> String {
    let leader = leader_cfg(project);
    let agent = agent.filter(|a| !a.is_empty()).unwrap_or(agent_of(&leader));
    let (members, what): (Vec<&Value>, String) = if key == "model" {
        (
            project
                .members()
                .iter()
                .filter(|m| agent_of(m) == agent)
                .collect(),
            format!("{} members", agent),
        )
    } else {
        (
            project.members().iter().collect(),
            "crew members".to_string(),
        )
    };
    let names = |own: bool| -> Vec<&str> {
        members
            .iter()
            .filter(|m| m.get(key).is_some_and(truthy) == own)
            .map(|m| name_of(m))
            .collect()
    };
    let (yours, own) = (names(false), names(true));
    let mut text = format!(
        "{}: {}",
        what,
        if yours.is_empty() {
            "none yet".to_string()
        } else {
            yours.join(", ")
        }
    );
    if !own.is_empty() {
        text.push_str(&format!("; {} keep their own", own.join(", ")));
    }
    text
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

/// effective_setting(project, member, key): what a member's agent runs
/// with, as (value, source, where): source is "member" (or "leader"),
/// "defaults", "machine" (this machine's config.json), "user default"
/// (where = the agent's own settings file),
/// "agent default" (no value: the agent's built-in), "plain shell" (no
/// agent runs there to take one) or "not taken" (the agent has no such
/// option, as OpenCode has no effort).
pub fn effective_setting(
    project: &Project,
    member: &Value,
    key: &str,
) -> (Option<String>, &'static str, Option<String>) {
    if let Some(preset) = known_preset(project, agent_of(member)) {
        if !present(&preset, "start") {
            return (None, "plain shell", None);
        }
        if !setting_supported(&preset, key) {
            return (None, "not taken", None); // the agent has no such option
        }
    }
    if let Some((value, source)) = member_setting(project, member, key) {
        let source = match source {
            Source::Own if name_of(member) == "leader" => "leader",
            Source::Own => "member",
            Source::CrewDefault => "defaults",
            Source::Machine => "machine",
        };
        return (Some(value), source, None);
    }
    match agent_own_default(project, member, key) {
        Some((value, place)) => (Some(value), "user default", Some(place)),
        None => (None, "agent default", None),
    }
}

/// "%-Ns" % text: padded on the right to N characters.
pub fn padded(text: &str, width: usize) -> String {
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
            match source {
                Source::CrewDefault => text.push_str(" (crew default)"),
                Source::Machine => text.push_str(" (machine default)"),
                Source::Own => {}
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
    fn models_the_agents_know() {
        for model in [
            "opus",
            "sonnet[1m]",
            "haiku",
            "fable",
            "opusplan",
            "claude-opus-5-5",
            "claude-sonnet-5-5[1m]",
            "claude-opus-4-1@20250805",
            "us.anthropic.claude-sonnet-4-5-20250929-v1:0",
            "anthropic.claude-3-5-sonnet-20240620-v1:0",
            "arn:aws:bedrock:us-east-1:123:inference-profile/x",
        ] {
            assert_eq!(model_doubt("claude", model), None, "{}", model);
        }
        for model in [
            "opsu",
            "Opus",
            "claude-",
            "gpt-5",
            "claude opus",
            "opus[2m]",
            "sonnet-5",
            "best",
        ] {
            assert!(model_doubt("claude", model).is_some(), "{}", model);
        }
        for model in [
            "gpt-5.5",
            "gpt-6",
            "gpt-5-codex",
            "o3",
            "o4-mini",
            "codex-mini-latest",
        ] {
            assert_eq!(model_doubt("codex", model), None, "{}", model);
        }
        for model in ["opus", "gpt5", "o", "ollama/llama3", "GPT-5"] {
            assert!(model_doubt("codex", model).is_some(), "{}", model);
        }
        assert_eq!(model_doubt("opencode", "anything/at-all"), None);
        assert_eq!(model_doubt("mine", "x"), None);
        assert!(check_model("claude", "opsu", true).is_ok());
        assert!(check_model("claude", "default", false).is_ok());
        let e = check_model("claude", "opsu", false)
            .unwrap_err()
            .to_string();
        assert!(
            e.starts_with("'opsu' isn't a model claude knows: it takes an alias"),
            "{}",
            e
        );
        assert!(e.contains("pass --force to use it anyway"), "{}", e);
    }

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
