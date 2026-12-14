//! Rex, the terminal rex-crew drives: finding its command line tool, and
//! class Rex's calls: run() so far; api() and block_call() come with the
//! first command that makes one. Every call is one process, and what rex
//! prints is read through proc::text (rust/README.md rule 16).

use std::process::Command;
use std::time::Duration;

use serde_json::Value;

use crate::crew_err;
use crate::error::Result;
use crate::fsx::strerror;
use crate::jsonfmt;
use crate::paths::{expanduser, is_executable, join, var_set, which};
use crate::proc::{self, RunError};
use crate::pyrepr::{self, str_repr, strip};

/// Rex.app's command line tool inside the app (not Contents/MacOS/rex: that
/// is the app itself, MacOS/Rex on a case-insensitive disk, which starts
/// the app instead of running a command).
const APP_CLI: &str = "Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex";

/// find_rex(): $REX_BIN, else `rex` on PATH, else where Rex installs it.
pub fn find_rex() -> Result<String> {
    if let Some(bin) = var_set("REX_BIN") {
        return Ok(bin);
    }
    if let Some(found) = which("rex") {
        return Ok(found);
    }
    let candidates = [
        expanduser(
            "~/Library/Application Support/com.superlogical.rex/RexServer/\
             Versions/Current/Rex Server.app/Contents/MacOS/rex",
        ),
        join("/Applications", APP_CLI),
        join(&expanduser("~/Applications"), APP_CLI),
        "/usr/local/bin/rex".to_string(),
        "/opt/homebrew/bin/rex".to_string(),
        "/usr/bin/rex".to_string(),
    ];
    candidates
        .into_iter()
        .find(|c| is_executable(c))
        .ok_or_else(|| crew_err!("the rex command was not found; install Rex or set REX_BIN"))
}

/// block_target(block): the rex arguments that name a block wherever it is.
/// -b alone looks in the caller's session; a block id given as the session
/// makes Rex use the session that holds it.
pub fn block_target(block: &str) -> [&str; 4] {
    ["-s", block, "-b", block]
}

/// first_line(text): the first line of the stripped text.
pub fn first_line(text: &str) -> &str {
    let text = strip(text);
    match text.find([
        '\n', '\r', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\u{85}', '\u{2028}', '\u{2029}',
    ]) {
        Some(end) => &text[..end],
        None => text,
    }
}

/// What one rex call came to: subprocess's returncode, and its output as
/// text.
pub struct Ran {
    pub code: i32,
    pub stdout: String,
    pub stderr: String,
}

/// run_rex(rex_bin, argv, timeout): (returncode, stdout, error text); the
/// code is None when rex gave no answer in time or couldn't be started.
/// The error text is empty for a call that worked.
pub fn run_rex(rex_bin: &str, argv: &[&str], timeout: f64) -> (Option<i32>, String, String) {
    let mut cmd = Command::new(rex_bin);
    cmd.args(argv);
    match proc::run(cmd, None, Duration::from_secs_f64(timeout)) {
        Err(RunError::Timeout) => {
            // round(): halves to the even number, as Python rounds.
            let secs = (timeout.round_ties_even() as i64).max(1);
            (None, String::new(), format!("no answer within {}s", secs))
        }
        // str(OSError): "[Errno 2] No such file or directory: 'PATH'".
        Err(RunError::Os(e)) => (
            None,
            String::new(),
            format!(
                "[Errno {}] {}: {}",
                e.raw_os_error().unwrap_or(0),
                strerror(&e),
                str_repr(rex_bin)
            ),
        ),
        Ok(out) => {
            let code = out.returncode();
            let (stdout, stderr) = (proc::text(&out.stdout), proc::text(&out.stderr));
            let err = match (strip(&stderr), strip(&stdout)) {
                _ if code == 0 => String::new(),
                ("", "") => format!("exit status {}", code),
                ("", out) => out.to_string(),
                (err, _) => err.to_string(),
            };
            (Some(code), stdout, err)
        }
    }
}

/// check_pinned_server(rex_bin): when an action runs rex-crew, the Lua
/// names the server that ran it (REX_CREW_SERVER_INSTANCE) and points
/// REX_SERVER at it. This makes sure the rex CLI really reaches that server
/// before anything acts on it; outside an action it does nothing.
pub fn check_pinned_server(rex_bin: &str) -> Result<()> {
    let Some(want) = var_set("REX_CREW_SERVER_INSTANCE") else {
        return Ok(());
    };
    let (code, out, err) = run_rex(rex_bin, &["whoami", "--json"], 10.0);
    let answer: Option<Value> = (code == Some(0))
        .then(|| jsonfmt::loads(&out).ok())
        .flatten();
    let have = answer
        .as_ref()
        .and_then(|a| a.as_object())
        .and_then(|a| a.get("instance_id"));
    if have.and_then(Value::as_str) == Some(want.as_str()) {
        return Ok(());
    }
    let reached = match have.filter(|h| pyrepr::truthy(h)) {
        Some(Value::String(text)) => text.clone(),
        Some(other) => pyrepr::repr(other),
        None => {
            let why = first_line(&err);
            format!("?({})", if why.is_empty() { "no answer" } else { why })
        }
    };
    Err(crew_err!(
        "the rex CLI reaches server {} (REX_SERVER={}), not the one that ran this action ({}); \
         refusing to act on it",
        reached,
        var_set("REX_SERVER").unwrap_or_else(|| "unset".to_string()),
        want
    ))
}

/// class Rex: a thin wrapper over the rex CLI.
pub struct Rex {
    pub bin: String,
}

impl Rex {
    /// Rex(): the rex to use, checked against the server an action named.
    pub fn new() -> Result<Rex> {
        let bin = find_rex()?;
        check_pinned_server(&bin)?;
        Ok(Rex { bin })
    }

    /// rex.run(args, input_text, check): one rex call, 30 seconds at most.
    /// With check, a call that fails is a CrewError with what rex said.
    pub fn run(&self, args: &[&str], input: Option<&str>, check: bool) -> Result<Ran> {
        let about = || args.iter().take(3).copied().collect::<Vec<_>>().join(" ");
        let mut cmd = Command::new(&self.bin);
        cmd.args(args);
        let out = match proc::run(cmd, input.map(str::as_bytes), Duration::from_secs(30)) {
            Ok(out) => out,
            Err(RunError::Timeout) => return Err(crew_err!("rex {} timed out", about())),
            // REX_BIN names a file that's gone, or can't run.
            Err(RunError::Os(e)) => {
                return Err(crew_err!("can't run rex at {}: {}", self.bin, strerror(&e)))
            }
        };
        let ran = Ran {
            code: out.returncode(),
            stdout: proc::text(&out.stdout),
            stderr: proc::text(&out.stderr),
        };
        if check && ran.code != 0 {
            let said = strip(if ran.stderr.is_empty() {
                &ran.stdout
            } else {
                &ran.stderr
            });
            let said = if said.is_empty() {
                format!("exit status {}", ran.code)
            } else {
                said.to_string()
            };
            return Err(crew_err!("rex {}: {}", about(), said));
        }
        Ok(ran)
    }

    /// rex.close_block(block): close a pane wherever it is. None when it
    /// closed, else why not.
    pub fn close_block(&self, block: &str) -> Result<Option<String>> {
        let ran = self.run(&["block", "close", "-s", block, block], None, false)?;
        if ran.code == 0 {
            return Ok(None);
        }
        let said = first_line(if ran.stderr.is_empty() {
            &ran.stdout
        } else {
            &ran.stderr
        });
        Ok(Some(if said.is_empty() {
            format!("exit status {}", ran.code)
        } else {
            said.to_string()
        }))
    }
}
