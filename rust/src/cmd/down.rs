//! `rex-crew down`: close crew panes. The leader's pane stays, and so does
//! everything else the state knows about a member: `open` starts it again.

use std::ffi::OsString;

use serde_json::Value;

use crate::agents::name_of;
use crate::args::{self, Arg, Spec};
use crate::cli::Invocation;
use crate::crew_err;
use crate::error::Result;
use crate::out;
use crate::rex::{Rex, World};
use crate::sessions::sync_sessions;

const USAGE: &str = "usage: rex-crew down [-h] [names ...]";
const HELP: &str = "close crew panes (the leader pane stays)

positional arguments:
  names       crew names (default: all)

options:
  -h, --help  show this help message and exit
";

/// cmd_down(args). A name the state has no pane for (the leader, a
/// stranger, one whose pane is gone) is passed over, as in the Python.
fn down(inv: &Invocation, names: &[OsString]) -> Result<()> {
    let rex = Rex::new()?;
    let mut project = super::resolve(inv)?;
    let names: Vec<String> = if names.is_empty() {
        let members = project.members().iter();
        members.map(|m| name_of(m).to_string()).collect()
    } else {
        // A name that isn't UTF-8 is nobody's: the state's names are text.
        let given = names.iter().filter_map(|n| n.to_str());
        given.map(str::to_string).collect()
    };
    let mut failed = Vec::new();
    {
        let mut locked = project.lock()?;
        let world = World::new(&rex)?;
        sync_sessions(&rex, &mut locked, &world)?;
        for name in &names {
            let rec = locked.state.get("crew").and_then(|crew| crew.get(name));
            let block = rec
                .and_then(|rec| rec.get("block_id"))
                .and_then(Value::as_str)
                .filter(|b| world.alive(Some(b)))
                .map(str::to_string);
            if let Some(block) = block {
                if let Some(err) = rex.close_block(&block)? {
                    // The pane runs on: keep it in the slot.
                    failed.push(name.clone());
                    out::eprint(&format!(
                        "rex-crew: couldn't close {} ({}): {}\n",
                        name, block, err
                    ));
                    continue;
                }
                out::print(&format!("closed {}\n", name));
            }
            let rec = locked.state.get_mut("crew").and_then(|c| c.get_mut(name));
            if let Some(Value::Object(rec)) = rec {
                rec.shift_remove("block_id");
            }
        }
        locked.save_state()?;
    }
    if failed.is_empty() {
        Ok(())
    } else {
        Err(crew_err!("{} still open", failed.join(", ")))
    }
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP).arg(Arg::pos("names").star())
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    super::ended(down(inv, args.list("names").unwrap_or_default()));
}
