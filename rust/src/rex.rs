//! Rex, the terminal rex-crew drives: finding its command line tool. (The
//! calls themselves, Rex.run/api/block_call, come with the first command
//! that makes one.)

use crate::crew_err;
use crate::error::Result;
use crate::paths::{expanduser, is_executable, join, var_set, which};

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
