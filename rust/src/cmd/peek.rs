//! `rex-crew peek`: the end of a member's pane.

use std::ffi::OsStr;
use std::os::unix::ffi::OsStrExt;

use serde_json::Value;

use crate::agents::splitlines;
use crate::args::{self, Arg, Spec, Val};
use crate::cli::{shown, Invocation};
use crate::crew_err;
use crate::error::Result;
use crate::out;
use crate::pyrepr::{is_space, os_repr, strip};
use crate::rex::{block_target, Rex};

use super::log::last;

const USAGE: &str = "usage: rex-crew peek [-h] [-n LINES] [--compact] name";
const HELP: &str = "print the end of a member's pane

positional arguments:
  name

options:
  -h, --help            show this help message and exit
  -n LINES, --lines LINES
  --compact             drop blank lines
";

fn peek(inv: &Invocation, name: &OsStr, lines: i64, compact: bool) -> Result<()> {
    let rex = Rex::new()?;
    let project = super::resolve(inv)?;
    // A name that isn't UTF-8 is nobody's.
    let member = name
        .to_str()
        .filter(|n| *n == "leader" || project.member(n).is_some());
    let Some(member) = member else {
        return Err(crew_err!(
            "no crew member named {}",
            os_repr(name.as_bytes())
        ));
    };
    let block = project.slot(member).and_then(|slot| slot.get("block_id"));
    let Some(block) = block.and_then(Value::as_str).filter(|b| !b.is_empty()) else {
        return Err(crew_err!("{} has no pane yet", shown(name)));
    };
    let mut args = vec!["capture"];
    args.extend(block_target(block));
    args.extend(["--trim", "--unwrap"]);
    let ran = rex.run(&args, None, true)?;
    let mut text: Vec<&str> = splitlines(&ran.stdout)
        .into_iter()
        .map(|line| line.trim_end_matches(is_space))
        .collect();
    while text.last().is_some_and(|line| strip(line).is_empty()) {
        text.pop();
    }
    if compact {
        text.retain(|line| !strip(line).is_empty());
    }
    out::print(&format!("{}\n", last(&text, lines).join("\n")));
    Ok(())
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP)
        .arg(Arg::pos("name"))
        .arg(Arg::opt(&["-n", "--lines"]).int().default(Val::Int(40)))
        .arg(Arg::flag(&["--compact"]))
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    let name = args.text("name").unwrap_or_default().to_os_string();
    super::ended(peek(
        inv,
        &name,
        args.int("lines").unwrap_or(40),
        args.flag("compact"),
    ));
}
