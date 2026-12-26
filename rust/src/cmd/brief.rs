//! `rex-crew brief`: the role and protocol for this pane's member.

use std::ffi::OsStr;
use std::os::unix::ffi::OsStrExt;

use serde_json::Value;

use crate::agents::{agent_of, cli, leader_cfg, member_cwd};
use crate::args::{self, Arg, Spec};
use crate::cli::Invocation;
use crate::crew_err;
use crate::error::Result;
use crate::fsx::strerror;
use crate::identity::caller_identity;
use crate::out;
use crate::paths::{is_file, join};
use crate::project::{get_str, warn_once, Project};
use crate::pyrepr::{os_repr, strip, truthy};

use super::log::py_str;

const USAGE: &str = "usage: rex-crew brief [-h] [name]";
const HELP: &str = "print the role and protocol for this pane's member

positional arguments:
  name        member name (default: this pane's)

options:
  -h, --help  show this help message and exit
";

/// `member.get("role") or default`.
fn role_or(member: &Value, default: &str) -> String {
    match member.get("role").filter(|r| truthy(r)) {
        Some(role) => py_str(Some(role)),
        None => default.to_string(),
    }
}

/// line with each {word} replaced, in one pass: a value is never read
/// again for words of its own.
fn fill(line: &str, words: &[(&str, &str)]) -> String {
    let mut out = String::with_capacity(line.len());
    let mut rest = line;
    'scan: while let Some(c) = rest.chars().next() {
        for (word, value) in words {
            if let Some(after) = rest.strip_prefix(word) {
                out.push_str(value);
                rest = after;
                continue 'scan;
            }
        }
        out.push(c);
        rest = &rest[c.len_utf8()..];
    }
    out
}

fn leader_lines(project: &Project, lines: &mut Vec<String>) {
    let members = project.members();
    lines.extend([
        format!(
            "# rex-crew brief: you are the LEADER of project '{}'",
            project.name
        ),
        String::new(),
        format!("Project root: {}", project.root),
        format!(
            "Crew definition: {} ({} crew; change it with `add`/`remove`, not by hand unless \
             asked)",
            project.config_path,
            project.kind.word()
        ),
        format!(
            "You run in the left pane of the project's Rex tab, as {}. The crew runs in the \
             panes beside you; each one is a separate agent session.",
            agent_of(&leader_cfg(project))
        ),
        String::new(),
        "## Crew".to_string(),
    ]);
    for m in members {
        lines.push(format!(
            "- {} ({}): {}",
            get_str(m, "name").unwrap_or_default(),
            agent_of(m),
            role_or(m, "no role set")
        ));
    }
    if members.is_empty() {
        lines.push(
            "- (none yet: `rex-crew add NAME --agent AGENT --role ROLE`, then `rex-crew up`)"
                .to_string(),
        );
    }
    let cli = cli(project);
    let text = [
        "",
        "## Your job: orchestrate, never do the work yourself",
        "You are the orchestrator, not a worker. Every piece of hands-on work goes to a crew \
         member: writing or editing code and docs, running builds and tests, debugging, and \
         investigating the codebase. This holds for small tasks too, even a one-line change. Do \
         not edit files yourself.",
        "",
        "What you do:",
        "- Talk with the user: understand the request, ask about anything unclear, and report \
         the outcome.",
        "- Plan: split the request into tasks, find what depends on what, and give independent \
         tasks to different members so they run in parallel.",
        "- Assign: pick the member whose role fits each task best. Write each task so it stands \
         alone, since the member hasn't seen your conversation: the goal, the files, \
         constraints, what not to touch, and how to verify the result.",
        "- Track and review: follow progress, read the reports critically, and send follow-ups \
         or fixes back to the member who did the work. Have the result checked by another member \
         (a reviewer or tester) when it matters.",
        "- Integrate: make sure the pieces fit, then tell the user what was done and by whom.",
        "",
        "Allowed for you: rex-crew commands, and quick read-only looks that help you plan or \
         judge a result (git status, git diff, reading a file to write a precise task). If you \
         notice you are about to edit a file, run the tests, or dig into a bug, stop and \
         delegate it instead.",
        "",
        "- No member fits a task? Give it to the closest one, or add a member for it (`{cli} add \
         NAME --agent AGENT --role ROLE`, then `{cli} up`) after checking with the user. Don't do \
         it yourself.",
        "- Every member is busy? Queue the task to the member who should do it, or wait. Don't \
         do it yourself.",
        "",
        "## Commands",
        "- Send a task: `{cli} send NAME \"<task>\"` (NAME may be a comma list or `all`). For a \
         long task: `{cli} send NAME < task.md`.",
        "- See who is busy: `{cli} status`. Read a pane: `{cli} peek NAME`.",
        "- Reports and messages from the crew go to your mailbox, in the order they arrive. \
         When your turn is over and mail is waiting, a line like `[mail] 2 new from dev, \
         reviewer: run `{cli} mail next`` appears in your prompt. Then run `{cli} mail next`: it \
         prints the oldest unread message, which starts with `[from NAME]` (from the crew, not \
         from the user). Handle it (review it, send follow-ups) before you run `{cli} mail next` \
         again for the next one, one message at a time, until it says there is no unread mail. \
         `{cli} mail` lists what is unread.",
        "- Read each report once, there. When you tell the user, give the decisions and \
         outcomes in a few lines; don't paste the member's report again. Members report once \
         too: the report is only in their message, and their pane shows one line.",
        "- After sending tasks, end your turn: mail is only announced when your turn is over, so \
         never sleep or poll while you wait for it.",
        "- A task that can't be delivered yet (the agent waits on a permission prompt, or isn't \
         running) is retried by the project's relay; `{cli} log --pending` lists them.",
        "- Restart a stuck member: `{cli} restart NAME` (add --fresh for a new session).",
        "- A new model is out: `{cli} status` shows each member's RUNS (`*` = stale), and \
         `{cli} restart --stale` moves them once idle; you are restarted by hand (the \
         crew-recrew skill's \"A new model is out\").",
        "- The work has shifted, or the user asks to re-crew: propose the new crew (who stays, \
         goes, joins; agent, role, effort and model each) and get the user's approval, then \
         `{cli} recrew --plan FILE --dry-run` and `{cli} recrew --plan FILE` (the crew-recrew \
         skill walks through it).",
        "- Avoid giving two members overlapping files at the same time.",
        "- If you have the rex-crew MCP tools (mcp__rex-crew__status, send, mail_next, ...), \
         you may use them instead of the commands; they do the same. Their set, recrew and \
         restart change nothing without \"confirm\": true: show the user the preview or dry \
         run (it names every crew and host it touches), and confirm only after their OK.",
    ];
    lines.extend(text.iter().map(|line| fill(line, &[("{cli}", &cli)])));
}

fn member_lines(project: &Project, name: &str, member: &Value, lines: &mut Vec<String>) {
    lines.extend([
        format!(
            "# rex-crew brief: you are crew member '{}' of project '{}'",
            name, project.name
        ),
        String::new(),
        format!("Project root: {}", project.root),
        format!("Working directory: {}", member_cwd(project, member)),
        format!(
            "Your role: {}",
            role_or(member, "general engineer; the leader will say what to do")
        ),
        format!(
            "Leader: {}, in the left pane of this Rex tab.",
            agent_of(&leader_cfg(project))
        ),
    ]);
    let others: Vec<&Value> = project
        .members()
        .iter()
        .filter(|m| get_str(m, "name") != Some(name))
        .collect();
    if !others.is_empty() {
        lines.push("Other crew members:".to_string());
        for m in others {
            lines.push(format!(
                "- {} ({}): {}",
                get_str(m, "name").unwrap_or_default(),
                agent_of(m),
                role_or(m, "-")
            ));
        }
    }
    let cli = cli(project);
    let text = [
        "",
        "## How the crew works",
        "The leader orchestrates and does no hands-on work: it plans, assigns tasks, reviews, \
         and talks with the user. You are the one who does the work. Take each task all the way: \
         make the change, run the checks, verify the result. Don't hand back half-done work, and \
         don't expect the leader to finish it.",
        "- Stay within your role. If a task needs another role, say so in your report so the \
         leader can assign it, or ask that member directly.",
        "- If a task is unclear or too big, report that with a concrete question or a proposed \
         split instead of guessing.",
        "",
        "## Protocol",
        "- Tasks arrive as messages starting with `[from leader]` (or `[from NAME]` from another \
         member). Work only on what you are asked.",
        "- When you finish, get blocked, or need a decision, report to the leader with this \
         exact command (run it with your shell tool):",
        "    {cli} report --from {name} \"<what you did, files changed, how you verified it, \
         open questions>\"",
        "  Always report when a task is done or blocked: the leader waits for it and can't see \
         your work otherwise. Keep it short and concrete, one report per task.",
        "- Report once. The report goes only in the message you send, not in your pane as \
         well; for a long one, write it to a file and send that: `{cli} report --from {name} < \
         FILE`. In your pane, reply with one line, such as \"Reported to the leader.\", and \
         keep progress notes short. The same goes for messages to other members.",
        "- To ask another member directly:",
        "    {cli} send --from {name} NAME \"<message>\"",
        "- If the command says the message was queued in the outbox, that is fine: the relay \
         delivers it. Don't retry it.",
        "- Between tasks, end your turn and stay idle. Each task arrives as a new message, and \
         one only gets through when your turn is over: never wait, sleep, or poll for the next \
         task.",
        "- Never type into other panes yourself; always go through rex-crew.",
        "- If you have the rex-crew MCP tools (mcp__rex-crew__report, send, status, brief), you \
         may use them instead of the commands; they do the same, as you.",
        "- Do not commit, push, or delete files outside your task unless the task says so.",
        "- Subagents (if your agent has them) are fine for bounded, independent side work: \
         surveying files, research, a second review angle. Never for files you are editing, \
         never to run tests; keep their conclusions, not their output.",
        "",
        "Reply to this brief with one short line confirming your role, then end your turn.",
    ];
    lines.extend(
        text.iter()
            .map(|line| fill(line, &[("{cli}", &cli), ("{name}", name)])),
    );
}

/// The project's own notes: crew.json's "brief" and brief.md beside it.
/// Every pane is told to run `brief` for its role and protocol, so notes
/// that can't be used never stop it: they are left out, with a line on
/// stderr.
fn project_notes(project: &Project) -> String {
    let left_out = "; left out of the project notes";
    let mut extra = match project.config.get("brief").filter(|b| truthy(b)) {
        None => String::new(),
        Some(Value::String(text)) => text.clone(),
        // Notes written as a list of lines.
        Some(Value::Array(lines)) if lines.iter().all(Value::is_string) => lines
            .iter()
            .filter_map(Value::as_str)
            .collect::<Vec<_>>()
            .join("\n"),
        Some(_) => {
            warn_once(&format!(
                "{}: \"brief\" must be a string or a list of strings{}",
                project.config_path, left_out
            ));
            String::new()
        }
    };
    extra = strip(&extra).to_string();
    let brief_file = join(&project.definition_dir, "brief.md");
    if is_file(&brief_file) {
        match std::fs::read(&brief_file).map(String::from_utf8) {
            Ok(Ok(text)) => {
                // Text mode: \r\n and a lone \r read as \n.
                let text = text.replace("\r\n", "\n").replace('\r', "\n");
                extra = strip(&format!("{}\n\n{}", extra, strip(&text))).to_string();
            }
            Ok(Err(_)) => warn_once(&format!("{} isn't valid UTF-8{}", brief_file, left_out)),
            Err(e) => warn_once(&format!("{}: {}{}", brief_file, strerror(&e), left_out)),
        }
    }
    extra
}

fn brief(inv: &Invocation, name: Option<&OsStr>) -> Result<()> {
    let project = super::resolve(inv)?;
    let no_member = |name: &OsStr| crew_err!("no crew member named {}", os_repr(name.as_bytes()));
    let name = match name.filter(|n| !n.is_empty()) {
        // A name that isn't UTF-8 is nobody's.
        Some(given) => given.to_str().ok_or_else(|| no_member(given))?.to_string(),
        None => caller_identity(&project)?,
    };
    let mut lines = Vec::new();
    if name == "leader" || name == "user" {
        leader_lines(&project, &mut lines);
    } else {
        let member = project
            .member(&name)
            .ok_or_else(|| no_member(OsStr::new(&name)))?;
        member_lines(&project, &name, member, &mut lines);
    }
    let notes = project_notes(&project);
    if !notes.is_empty() {
        lines.extend([String::new(), "## Project notes".to_string(), notes]);
    }
    out::print(&format!("{}\n", lines.join("\n")));
    Ok(())
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP).arg(Arg::pos("name").maybe())
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    super::ended(brief(inv, args.text("name")));
}
