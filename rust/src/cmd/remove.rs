//! `rex-crew remove`: take a member out of the crew, and close its pane
//! when asked.

use std::ffi::OsStr;
use std::os::unix::ffi::OsStrExt;

use serde_json::Value;

use crate::args::{self, Arg, Spec};
use crate::cli::Invocation;
use crate::crew_err;
use crate::error::Result;
use crate::out;
use crate::project::get_str;
use crate::pyrepr::os_repr;
use crate::rex::Rex;

const USAGE: &str = "usage: rex-crew remove [-h] [--close] name";
const HELP: &str = "remove a crew member from the config

positional arguments:
  name

options:
  -h, --help  show this help message and exit
  --close     also close its pane
";

fn remove(inv: &Invocation, name: &OsStr, close: bool) -> Result<()> {
    let mut project = super::resolve(inv)?;
    // A name that isn't UTF-8 is nobody's.
    let member = name.to_str().filter(|n| project.member(n).is_some());
    let Some(name) = member else {
        return Err(crew_err!(
            "no crew member named {}",
            os_repr(name.as_bytes())
        ));
    };
    if let Some(crew) = project.config.get_mut("crew").and_then(Value::as_array_mut) {
        crew.retain(|m| get_str(m, "name") != Some(name));
    }
    // The crew.json first, and without the lock, as the Python writes it.
    project.save_config()?;
    let (block, err) = {
        let mut project = project.lock()?;
        let crew = project.state.get_mut("crew").and_then(Value::as_object_mut);
        let rec = crew.and_then(|crew| crew.shift_remove(name));
        // A pane id that isn't text names no pane.
        let block = rec
            .as_ref()
            .and_then(|rec| get_str(rec, "block_id"))
            .filter(|block| !block.is_empty())
            .map(str::to_string);
        let err = match &block {
            Some(block) if close => Rex::new()?.close_block(block)?,
            _ => None,
        };
        project.save_state()?;
        (block, err)
    };
    out::print(&format!("removed {}\n", name));
    match (block, err) {
        (Some(block), Some(err)) => Err(crew_err!("but its pane {} is still open: {}", block, err)),
        _ => Ok(()),
    }
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP)
        .arg(Arg::pos("name"))
        .arg(Arg::flag(&["--close"]))
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    let name = args.text("name").unwrap_or_default().to_os_string();
    super::ended(remove(inv, &name, args.flag("close")));
}
