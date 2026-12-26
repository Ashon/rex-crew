//! Starting an agent in a pane: its command line by the agent's preset
//! (start or resume, the status line, effort and model, the first prompt),
//! typing it at the pane's shell, and bringing a pane back to its shell
//! first (`restart`). The Python's fill() .. launch(), stop_agent(),
//! restart_busy() and restart_member().

use serde_json::{json, Map, Value};

use crate::agents::{
    agent_of, cli, effective_setting, effort_levels, member_cwd, member_setting, name_of, preset,
    raw_setting_args, str_list, uses_placeholder, Source,
};
use crate::claudeline::CLAUDE_STATUSLINE_MARK;
use crate::cmd::log::{py_str, read_log};
use crate::crew_err;
use crate::error::Result;
use crate::ids::token;
use crate::jsonfmt::{dumps, Shape};
use crate::msglog::{rewrite_log, Entry};
use crate::paths::{dirname, is_file, join_all};
use crate::project::{warn_once, Project, SETTINGS};
use crate::pyrepr::{py_eq, repr, short, str_repr, truthy};
use crate::rex::{is_shell_process, Rex, World};
use crate::rows::background_in_footer;
use crate::selfstart::{brew_bin, cli_name, cli_path, own_stub, shlex_quote, stable_script};
use crate::sessions::learn_session;
use crate::timefmt::{nap, now_iso};

const CREW_PROMPT: &str = "You are crew member '{name}' of the rex-crew project '{project}'. \
Run `{cli} brief {name}` now and follow it. Tasks from the leader arrive later as new \
messages.";
const LEADER_PROMPT: &str = "You lead the rex-crew project '{project}'. You orchestrate: every \
piece of work goes to a crew member, and you don't do it yourself. \
Run `{cli} brief leader` now and follow it.";

/// How often Claude Code runs the status line command.
const STATUSLINE_REFRESH: u64 = 5;

/// The names a preset's arguments can hold in braces, and what goes there.
type Values = Vec<(&'static str, String)>;

/// One argument with its "{name}" placeholders filled in ("{{" and "}}" are
/// braces). An argument that holds anything else in braces (a name that
/// isn't one of values, a conversion, a format spec, a lone brace) is left
/// as it was written.
fn fill_one(arg: &str, values: &[(&str, String)]) -> String {
    let mut out = String::with_capacity(arg.len());
    let mut rest = arg;
    while let Some(at) = rest.find(['{', '}']) {
        out.push_str(&rest[..at]);
        let tail = &rest[at..];
        if tail.starts_with("{{") || tail.starts_with("}}") {
            out.push_str(&tail[..1]);
            rest = &tail[2..];
            continue;
        }
        let Some(end) = tail.find('}').filter(|_| tail.starts_with('{')) else {
            return arg.to_string(); // a lone brace
        };
        let name = &tail[1..end];
        let Some((_, value)) = values.iter().find(|(known, _)| *known == name) else {
            return arg.to_string();
        };
        out.push_str(value);
        rest = &tail[end + 1..];
    }
    out.push_str(rest);
    out
}

/// fill(argv, values).
pub fn fill(argv: &[&str], values: &[(&str, String)]) -> Vec<String> {
    argv.iter().map(|arg| fill_one(arg, values)).collect()
}

/// shell_join(argv).
pub fn shell_join(argv: &[String]) -> String {
    let quoted: Vec<String> = argv.iter().map(|a| shlex_quote(a)).collect();
    quoted.join(" ")
}

/// setting_args(project, member, preset): the argv for a member's effort and
/// model, by the agent's preset. A problem is warned about once and the
/// setting left out, so the agent still starts: an unknown level, a raw arg
/// that sets it too (that one wins), or an agent without the option (warned
/// only when the member sets it itself).
/// failed_model(project, name): the model a member's agent couldn't start
/// with, which its starts leave out until its model setting changes (the
/// relay marks it: modelfail::check_failed_models()).
pub fn failed_model(project: &Project, name: &str) -> Option<String> {
    project
        .slot(name)
        .and_then(|s| s.get("model_failed"))
        .and_then(|f| f.get("model"))
        .and_then(Value::as_str)
        .map(str::to_string)
}

/// clear_failed(project, model): forget that `model` failed, for every
/// member marked with it (`set model` with it again: try it once more).
/// Whether any mark went.
pub fn clear_failed(project: &mut Project, model: &str) -> bool {
    let mut cleared = false;
    let mut clear = |slot: &mut Value| {
        let marked = slot
            .get("model_failed")
            .and_then(|f| f.get("model"))
            .and_then(Value::as_str)
            == Some(model);
        if let (true, Value::Object(slot)) = (marked, slot) {
            slot.shift_remove("model_failed");
            cleared = true;
        }
    };
    if let Some(leader) = project.state.get_mut("leader") {
        clear(leader);
    }
    if let Some(Value::Object(crew)) = project.state.get_mut("crew") {
        crew.values_mut().for_each(&mut clear);
    }
    cleared
}

fn setting_args(project: &Project, member: &Value, preset: &Map<String, Value>) -> Vec<String> {
    let mut out = Vec::new();
    let failed = failed_model(project, name_of(member));
    for key in SETTINGS {
        let Some((value, source)) = member_setting(project, member, key) else {
            continue;
        };
        if key == "model" && failed.as_deref() == Some(value.as_str()) {
            continue; // it failed to start with it: the agent's own default
        }
        let who = format!("{}/{}", project.name, name_of(member));
        let agent = agent_of(member);
        let template = preset
            .get(&format!("{}_args", key))
            .filter(|v| !v.is_null());
        let Some(template) = template else {
            if !uses_placeholder(preset, key) && source == Source::Own {
                warn_once(&format!(
                    "{}: {} has no {} option; {} is ignored",
                    who,
                    agent,
                    key,
                    str_repr(&value)
                ));
            }
            continue;
        };
        let levels = if key == "effort" {
            effort_levels(preset)
        } else {
            Vec::new()
        };
        if !levels.is_empty() && !levels.contains(&value.as_str()) {
            warn_once(&format!(
                "{}: {} takes effort {}, not {}; started without it",
                who,
                agent,
                levels.join(", "),
                str_repr(&value)
            ));
            continue;
        }
        let raw = raw_setting_args(preset, member, key);
        if !raw.is_empty() {
            warn_once(&format!(
                "{}: \"args\" sets the {} too ({}); using that and not {} {}. \
                 Remove it from args to use the setting",
                who,
                key,
                raw.join(" "),
                key,
                str_repr(&value)
            ));
            continue;
        }
        out.extend(fill(&str_list(Some(template)), &[(key, value)]));
    }
    out
}

/// claude_settings(member): the --settings JSON for a Claude Code pane. Crew
/// members start without prompt suggestions, which cost tokens nobody
/// reads; the leader keeps them.
fn claude_settings(member: &Value) -> String {
    let mut settings = Map::new();
    settings.insert("statusLine".to_string(), claude_statusline_setting());
    if name_of(member) != "leader" {
        settings.insert("promptSuggestionEnabled".to_string(), json!(false));
    }
    dumps(&Value::Object(settings), Shape::TightAscii, false)
}

/// claude_mcp_config(): the --mcp-config JSON that gives a Claude Code pane
/// rex-crew's MCP server (`rex-crew mcp`), beside the user's own servers.
fn claude_mcp_config() -> String {
    claude_mcp_config_for(&cli_path())
}

/// claude_mcp_config() for the program cli.
fn claude_mcp_config_for(cli: &str) -> String {
    let server = json!({"command": cli, "args": ["mcp"]});
    dumps(
        &json!({"mcpServers": {"rex-crew": server}}),
        Shape::TightAscii,
        false,
    )
}

/// toml_string(text): text as a TOML basic string (a JSON string is one).
fn toml_string(text: &str) -> String {
    dumps(&json!(text), Shape::TightAscii, false)
}

/// mcp_enabled(project): agents start with rex-crew's MCP server unless
/// crew.json says "mcp": false.
pub fn mcp_enabled(project: &Project) -> bool {
    project.config.get("mcp") != Some(&json!(false))
}

/// package_root(): where rex-crew's other files are (rex/, skills/): the
/// checkout, or under Homebrew the stable share/rex-crew.
fn package_root() -> String {
    let me = own_stub();
    match brew_bin(&me) {
        // brew_keg()'s "share" beside its "bin": BASE/share/rex-crew.
        Some(bin) => join_all(&[&dirname(&dirname(&bin)), "share", "rex-crew"]),
        None => dirname(&dirname(&me)),
    }
}

/// opencode_cli_config(): OpenCode TUI config that loads rex-crew's status
/// line plugin, or "" without it.
fn opencode_cli_config() -> String {
    let plugin = join_all(&[&package_root(), "rex", "opencode"]);
    if !is_file(&join_all(&[&plugin, "tui.tsx"])) {
        return String::new();
    }
    dumps(
        &json!({"plugins": [{"package": plugin, "options": {"cli": stable_script()}}]}),
        Shape::TightAscii,
        false,
    )
}

/// project.preset(member["agent"]): an "agent" that isn't text is an agent
/// nobody defined, named as crew.json has it (not as "").
pub fn member_preset(project: &Project, member: &Value) -> Result<Map<String, Value>> {
    match member.get("agent") {
        Some(Value::String(agent)) => preset(project, agent),
        other => Err(crew_err!(
            "unknown agent {}; define it under \"agents\" in {}",
            repr(other.unwrap_or(&Value::Null)),
            project.config_path
        )),
    }
}

/// claude_statusline_setting(): the "statusLine" setting that runs the
/// crew status line.
pub fn claude_statusline_setting() -> Value {
    json!({
        "type": "command",
        "command": format!("{} {}", cli_name(), CLAUDE_STATUSLINE_MARK),
        "padding": 0,
        "refreshInterval": STATUSLINE_REFRESH,
    })
}

/// session_values(project, member, session).
pub fn session_values(project: &Project, member: &Value, session: Option<&str>) -> Values {
    let setting = |key| member_setting(project, member, key).map(|(value, _)| value);
    vec![
        ("project", project.name.clone()),
        ("name", name_of(member).to_string()),
        ("session", session.unwrap_or_default().to_string()),
        ("root", project.root.clone()),
        ("cwd", member_cwd(project, member)),
        ("claude_settings", claude_settings(member)),
        ("claude_mcp_config", claude_mcp_config()),
        ("mcp_command_toml", toml_string(&cli_path())),
        ("opencode_cli_config", opencode_cli_config()),
        ("effort", setting("effort").unwrap_or_default()),
        ("model", setting("model").unwrap_or_default()),
    ]
}

/// initial_prompt(project, member).
fn initial_prompt(project: &Project, member: &Value) -> String {
    let name = name_of(member);
    let template = if name == "leader" {
        LEADER_PROMPT
    } else {
        CREW_PROMPT
    };
    let values = [
        ("project", project.name.clone()),
        ("name", name.to_string()),
        ("cli", cli(project)),
    ];
    fill_one(template, &values)
}

/// The arguments every start and resume ends with: rex-crew's MCP server,
/// the status line, effort and model, and the member's own "args".
fn extra_args(
    project: &Project,
    member: &Value,
    preset: &Map<String, Value>,
    values: &[(&str, String)],
) -> Vec<String> {
    let mut argv = Vec::new();
    if mcp_enabled(project) {
        argv.extend(fill(&str_list(preset.get("mcp")), values));
    }
    argv.extend(fill(&str_list(preset.get("statusline")), values));
    argv.extend(setting_args(project, member, preset));
    argv.extend(str_list(member.get("args")).iter().map(|a| a.to_string()));
    argv
}

/// start_argv(project, member, session): None for an agent without a
/// "start" (a plain shell pane).
fn start_argv(
    project: &Project,
    member: &Value,
    session: Option<&str>,
) -> Result<Option<Vec<String>>> {
    let preset = member_preset(project, member)?;
    let base = str_list(preset.get("start"));
    if base.is_empty() {
        return Ok(None);
    }
    let values = session_values(project, member, session);
    let mut argv = fill(&base, &values);
    argv.extend(extra_args(project, member, &preset, &values));
    // How the first prompt is passed: "positional", a flag, or "none".
    let style = match preset.get("prompt") {
        Some(Value::String(style)) => style.as_str(),
        _ => "positional",
    };
    if style != "none" {
        if style != "positional" {
            argv.push(style.to_string());
        }
        argv.push(initial_prompt(project, member));
    }
    Ok(Some(argv))
}

/// resume_argv(project, member, session): by "resume" when the session is
/// known, else by "resume_last"; None when the preset has neither.
fn resume_argv(
    project: &Project,
    member: &Value,
    session: Option<&str>,
) -> Result<Option<Vec<String>>> {
    let preset = member_preset(project, member)?;
    let values = session_values(project, member, session);
    let extra = extra_args(project, member, &preset, &values);
    let resume = str_list(preset.get("resume"));
    let base = if session.is_some_and(|s| !s.is_empty()) && !resume.is_empty() {
        resume
    } else {
        str_list(preset.get("resume_last"))
    };
    if base.is_empty() {
        return Ok(None);
    }
    let mut argv = fill(&base, &values);
    argv.extend(extra);
    Ok(Some(argv))
}

/// new_assigned_session(preset).
fn new_assigned_session(preset: &Map<String, Value>) -> String {
    let prefix = preset.get("session_prefix").and_then(Value::as_str);
    prefix.filter(|p| !p.is_empty()).unwrap_or("rc").to_string() + &token(12)
}

/// queue_control(project, target, text): queue a command for an agent's own
/// prompt, typed in once the agent is idle. One that still waits for the
/// same agent is replaced.
fn queue_control(project: &Project, target: &str, text: &str) -> Result<()> {
    let mut entries: Vec<Entry> = read_log(project)?
        .into_iter()
        .filter(|e| {
            !(e.get("control").is_some_and(truthy)
                && e.get("to").and_then(Value::as_str) == Some(target)
                && e.get("status").and_then(Value::as_str) == Some("pending"))
        })
        .collect();
    let mut entry = Entry::new();
    entry.insert("id".to_string(), json!(token(4)));
    entry.insert("at".to_string(), json!(now_iso()));
    entry.insert("from".to_string(), json!("rex-crew"));
    entry.insert("to".to_string(), json!(target));
    entry.insert("text".to_string(), json!(text));
    entry.insert("status".to_string(), json!("pending"));
    entry.insert("control".to_string(), json!(true));
    entries.push(entry);
    Ok(rewrite_log(project, &entries)?)
}

/// A field of the member's slot, as the state has it.
fn slot_field(project: &Project, name: &str, key: &str) -> Value {
    let slot = project.slot(name);
    slot.and_then(|slot| slot.get(key))
        .cloned()
        .unwrap_or(Value::Null)
}

/// agent_argv(project, member, slot, fresh): the start or resume command
/// for a member; records what it chose in the member's slot. None for a
/// plain shell pane.
pub fn agent_argv(
    project: &mut Project,
    member: &Value,
    mut fresh: bool,
) -> Result<Option<Vec<String>>> {
    let name = name_of(member).to_string();
    let agent = agent_of(member).to_string();
    let preset = member_preset(project, member)?;
    if str_list(preset.get("start")).is_empty() {
        return Ok(None);
    }
    project.ensure_slot(&name);
    // A model that failed stays left out until the setting changes.
    let model_now = member_setting(project, member, "model").map(|(v, _)| v);
    let failed = failed_model(project, &name);
    if failed.is_some() && failed != model_now {
        if let Some(Value::Object(slot)) = slot_mut(project, &name) {
            slot.shift_remove("model_failed");
        }
    }
    let skipped = failed.is_some() && failed == model_now;
    // "Resume the latest session" is only for a member that ran before and
    // whose session ID wasn't learned; a new member starts a new session.
    let was = slot_field(project, &name, "agent");
    if truthy(&was) && !py_eq(&was, &json!(agent)) {
        fresh = true; // the session there is another agent's (a re-crew changed it)
    }
    // A session that isn't text (the state file was changed by hand) is none.
    let session = slot_field(project, &name, "session");
    let session = session.as_str().filter(|s| !s.is_empty());
    let ran_before = preset.get("resume_last").is_some_and(truthy)
        && truthy(&slot_field(project, &name, "started_at"));
    let mut argv = None;
    if !fresh && (session.is_some() || ran_before) {
        argv = resume_argv(project, member, session)?;
    }
    let new_session = argv.is_none();
    if argv.is_none() {
        let mut session = None;
        if preset.get("session").and_then(Value::as_str) == Some("assigned") {
            let assigned = new_assigned_session(&preset);
            project.set_slot(&name, "session", json!(assigned));
            session = Some(assigned);
        } else if let Some(Value::Object(slot)) = slot_mut(project, &name) {
            slot.shift_remove("session");
        }
        argv = start_argv(project, member, session.as_deref())?;
        if let Some(rename) = preset.get("rename").and_then(Value::as_str) {
            if !rename.is_empty() {
                let text = fill_one(rename, &session_values(project, member, None));
                queue_control(project, &name, &text)?;
            }
        }
    }
    project.set_slot(&name, "agent", json!(agent));
    project.set_slot(&name, "started_at", json!(now_iso()));
    // What it runs with, so `status` can tell a changed setting that waits
    // for a restart (a leader's effort after a re-crew, say).
    let mut launched = Map::new();
    for key in SETTINGS {
        let value = if key == "model" && skipped {
            Value::Null
        } else {
            json!(effective_setting(project, member, key).0)
        };
        launched.insert(key.to_string(), value);
    }
    project.set_slot(&name, "launched", Value::Object(launched));
    // Whether this start is a new session: a failed model is retried the
    // same way (modelfail::check_failed_models()).
    project.set_slot(&name, "started_fresh", json!(new_session));
    Ok(argv)
}

/// The member's slot itself, to take a field out of it.
fn slot_mut<'a>(project: &'a mut Project, name: &str) -> Option<&'a mut Value> {
    if name == "leader" {
        project.state.get_mut("leader")
    } else {
        project.state.get_mut("crew").and_then(|c| c.get_mut(name))
    }
}

/// launch(rex, project, member, slot, fresh): type the agent's start or
/// resume command at the pane's shell prompt. None for a plain shell pane.
pub fn launch(
    rex: &Rex,
    project: &mut Project,
    member: &Value,
    fresh: bool,
) -> Result<Option<Vec<String>>> {
    let name = name_of(member);
    project.check_startable(&[name])?;
    let Some(argv) = agent_argv(project, member, fresh)? else {
        return Ok(None);
    };
    let block = slot_field(project, name, "block_id");
    let block = block.as_str().unwrap_or_default();
    // An agent that just exited can leave stray input (such as a key release
    // report) on the shell's line: clear the line before typing.
    rex.key(block, "ctrl+e")?;
    rex.key(block, "ctrl+u")?;
    rex.type_text(block, &shell_join(&argv))?;
    rex.key(block, "enter")?;
    Ok(Some(argv))
}

/// Send a signal to the pane's foreground program. Only to a process of its
/// own: never to 0, -1 (every process) or 1.
fn signal(pid: i64, sig: libc::c_int) {
    if let Ok(pid) = libc::pid_t::try_from(pid) {
        if pid > 1 {
            // SAFETY: kill() takes two integers and touches no memory.
            unsafe { libc::kill(pid, sig) };
        }
    }
}

/// stop_agent(rex, block): bring a pane back to its shell prompt: ctrl+c
/// up to three times, then SIGTERM and SIGKILL to its foreground program.
pub fn stop_agent(rex: &Rex, block: &str) -> Result<bool> {
    let mut proc = None;
    for _ in 0..3 {
        rex.key(block, "ctrl+c")?;
        nap(0.5);
        proc = rex.process(block)?;
        if is_shell_process(proc.as_ref()) {
            return Ok(true);
        }
    }
    let pid = proc
        .as_ref()
        .and_then(|proc| proc.get("foreground"))
        .and_then(|fg| fg.get("pid"))
        .and_then(Value::as_i64);
    if let Some(pid) = pid.filter(|pid| *pid != 0) {
        for sig in [libc::SIGTERM, libc::SIGKILL] {
            signal(pid, sig);
            nap(1.0);
            if is_shell_process(rex.process(block)?.as_ref()) {
                return Ok(true);
            }
        }
    }
    Ok(false)
}

/// restart_busy(rex, project, world, member): why a restart would cut a
/// member's agent off mid-work (it's working, or idle with background tasks
/// a restart kills), else None. A stopped, idle or done agent, or a plain
/// shell pane, restarts as asked.
pub fn restart_busy(
    rex: &Rex,
    project: &mut Project,
    world: &World,
    member: &Value,
) -> Result<Option<String>> {
    let name = name_of(member);
    project.ensure_slot(name);
    let block = slot_field(project, name, "block_id");
    let Some(block) = block.as_str().filter(|b| world.alive(Some(b))) else {
        return Ok(None);
    };
    let preset = member_preset(project, member)?;
    if preset.get("start").is_none_or(Value::is_null) {
        return Ok(None);
    }
    let proc = world.proc(Some(block))?;
    if is_shell_process(proc.as_ref()) {
        return Ok(None);
    }
    let session = slot_field(project, name, "session");
    let st = rex.program_state(block, session.as_str())?;
    let state = st.as_ref().and_then(|st| st.get("state"));
    match state.and_then(Value::as_str) {
        Some("working") => {
            let msg = st.as_ref().and_then(|st| st.get("msg"));
            let shown = match msg.filter(|m| truthy(m)) {
                Some(msg) => format!(" ({})", short(&py_str(Some(msg)), 60)),
                None => String::new(),
            };
            Ok(Some(format!("is working{}", shown)))
        }
        Some("idle") | Some("done") => {
            let n = background_tasks(rex, block, st.as_ref(), agent_of(member))?;
            Ok((n > 0).then(|| {
                let list = st.as_ref().and_then(|st| st.get("task_list"));
                format!(
                    "has {} background task{} running{}",
                    n,
                    if n == 1 { "" } else { "s" },
                    match crate::tasks::named(list, n, 40) {
                        Some(named) => format!(" ({})", named),
                        None => String::new(),
                    }
                )
            }))
        }
        _ => Ok(None),
    }
}

/// background_tasks(rex, block, st, agent): how many background tasks
/// (shells, subagents) a Claude Code member runs: its task records, else
/// its footer. A restart would kill them.
pub fn background_tasks(
    rex: &Rex,
    block: &str,
    st: Option<&Map<String, Value>>,
    agent: &str,
) -> Result<u64> {
    let tasks = st.and_then(|st| st.get("tasks")).and_then(Value::as_u64);
    match tasks.filter(|n| *n > 0) {
        Some(n) => Ok(n),
        None => background_in_footer(rex, block, st, agent),
    }
}

/// restart_member(rex, project, world, member, fresh): stop the agent in a
/// member's pane and start it again (resuming its session unless fresh).
/// The command typed. Under the project's lock.
pub fn restart_member(
    rex: &Rex,
    project: &mut Project,
    world: &World,
    member: &Value,
    fresh: bool,
) -> Result<Option<Vec<String>>> {
    let name = name_of(member);
    project.check_startable(&[name])?; // before its agent is stopped
    project.ensure_slot(name);
    let block = slot_field(project, name, "block_id");
    let Some(block) = block.as_str().filter(|b| world.alive(Some(b))) else {
        return Err(crew_err!("{} has no open pane; run `rex-crew open`", name));
    };
    let proc = world.proc(Some(block))?;
    learn_session(rex, project, member, proc.as_ref())?;
    if !is_shell_process(proc.as_ref()) && !stop_agent(rex, block)? {
        return Err(crew_err!("could not stop the agent in {}'s pane", name));
    }
    launch(rex, project, member, fresh)
}

#[cfg(test)]
mod tests {
    /// The MCP server's command is a program path, never shell text: a path
    /// with a space goes as it is.
    #[test]
    fn the_mcp_command_is_a_path() {
        let cli = "/Users/x/My Projects/rex-crew/bin/rex-crew";
        assert_eq!(
            super::claude_mcp_config_for(cli),
            r#"{"mcpServers":{"rex-crew":{"command":"/Users/x/My Projects/rex-crew/bin/rex-crew","args":["mcp"]}}}"#
        );
        assert_eq!(super::toml_string(cli), format!("\"{}\"", cli));
        assert_eq!(super::toml_string("a\"b\\c"), r#""a\"b\\c""#);
    }

    /// extra_args puts an agent's "mcp" words first and its "statusline"
    /// right after: what follows the MCP words must be an option, or
    /// Claude Code's --mcp-config takes it (the first prompt, at the end).
    #[test]
    fn an_option_follows_the_mcp_words() {
        for agent in ["claude", "codex", "opencode", "shell"] {
            let preset = crate::agents::builtin_preset(agent).unwrap();
            if preset.get("mcp").is_none() {
                continue;
            }
            let line = preset["statusline"].as_array().expect(agent);
            assert!(line[0].as_str().unwrap().starts_with('-'), "{}", agent);
        }
    }

    use super::*;

    /// tests/fixtures/pure/NAME.json (once checked against the Python too).
    fn pure_fixture(name: &str) -> Value {
        let path = format!(
            "{}/../tests/fixtures/pure/{}.json",
            env!("CARGO_MANIFEST_DIR"),
            name
        );
        serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
    }

    #[test]
    fn fill_fixture() {
        let fx = pure_fixture("fill");
        for case in fx["cases"].as_array().unwrap() {
            let argv: Vec<&str> = case["args"][0]
                .as_array()
                .unwrap()
                .iter()
                .map(|a| a.as_str().unwrap())
                .collect();
            let values: Vec<(&str, String)> = case["args"][1]
                .as_object()
                .unwrap()
                .iter()
                .map(|(k, v)| (k.as_str(), v.as_str().unwrap().to_string()))
                .collect();
            assert_eq!(
                json!(fill(&argv, &values)),
                case["want"],
                "{}",
                case["name"]
            );
        }
    }

    fn values() -> Values {
        vec![("name", "dev".to_string()), ("session", String::new())]
    }

    #[test]
    fn fill_names_and_braces() {
        for (arg, want) in [
            ("plain", "plain"),
            ("{name}", "dev"),
            ("a{name}b{name}", "adevbdev"),
            ("{session}", ""),
            ("{{name}}", "{name}"),
            ("{{{name}}}", "{dev}"),
            ("}}{{", "}{"),
            // Left as written: not a name of ours, or more than a name.
            ("{other}", "{other}"),
            ("{name} {other}", "{name} {other}"),
            ("{}", "{}"),
            ("{0}", "{0}"),
            ("{ name }", "{ name }"),
            ("{name!r}", "{name!r}"),
            ("{name:>8}", "{name:>8}"),
            ("{name[0]}", "{name[0]}"),
            ("{name.x}", "{name.x}"),
            ("{name", "{name"),
            ("name}", "name}"),
            ("{", "{"),
            ("{\"a\": 1}", "{\"a\": 1}"),
            ("caf\u{e9} {name}", "caf\u{e9} dev"),
        ] {
            assert_eq!(fill_one(arg, &values()), want, "{}", arg);
        }
        assert_eq!(fill(&["a", "{name}"], &values()), ["a", "dev"]);
    }

    #[test]
    fn joined_for_a_shell() {
        let argv = ["claude", "-n", "demo/dev", "it's", "", "a b"].map(String::from);
        assert_eq!(
            shell_join(&argv),
            "claude -n demo/dev 'it'\"'\"'s' '' 'a b'"
        );
    }

    #[test]
    fn a_signal_never_goes_to_every_process() {
        // Nothing to assert but that these return without signalling: 0 is
        // this process group, -1 every process, 1 init.
        for pid in [0, -1, 1, i64::MAX, i64::MIN] {
            signal(pid, 0);
        }
    }
}
