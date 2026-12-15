//! `rex-crew restart`: stop the agent in a member's pane and start it again,
//! resuming its session unless --fresh. A working agent, or one with
//! background tasks, is left alone unless --force.

use std::ffi::OsStr;
use std::os::unix::ffi::OsStrExt;

use crate::agents::leader_cfg;
use crate::args::{self, Arg, Spec};
use crate::cli::Invocation;
use crate::crew_err;
use crate::error::Result;
use crate::out;
use crate::pyrepr::os_repr;
use crate::relay::ensure_relay;
use crate::rex::{Rex, World};
use crate::start::{restart_busy, restart_member, shell_join};

const USAGE: &str = "usage: rex-crew restart [-h] [--fresh] [--force] name";
const HELP: &str = "restart the agent in a member's pane

positional arguments:
  name        crew name or `leader`

options:
  -h, --help  show this help message and exit
  --fresh     start a new session
  --force     restart even a working agent, or one with background tasks
";

/// cmd_restart(args).
fn restart(inv: &Invocation, name: &OsStr, fresh: bool, force: bool) -> Result<()> {
    let rex = Rex::new()?;
    let mut project = super::resolve(inv)?;
    // A name that isn't UTF-8 is nobody's.
    let member = match name.to_str() {
        Some("leader") => Some(leader_cfg(&project)),
        Some(name) => project.member(name).cloned(),
        None => None,
    };
    let (Some(member), Some(name)) = (member, name.to_str()) else {
        return Err(crew_err!(
            "no crew member named {}",
            os_repr(name.as_bytes())
        ));
    };
    let world = World::new(&rex)?;
    let argv = {
        let mut locked = project.lock()?;
        if !force {
            if let Some(why) = restart_busy(&rex, &mut locked, &world, &member)? {
                return Err(crew_err!("{} {}; use --force to restart anyway", name, why));
            }
        }
        let argv = restart_member(&rex, &mut locked, &world, &member, fresh)?;
        locked.save_state()?;
        argv
    };
    ensure_relay(&mut project, Some(&rex.bin), true)?;
    let typed = argv.map_or_else(|| "(shell)".to_string(), |argv| shell_join(&argv));
    out::print(&format!("restarted {}: {}\n", name, typed));
    Ok(())
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP)
        .arg(Arg::pos("name"))
        .arg(Arg::flag(&["--fresh"]))
        .arg(Arg::flag(&["--force"]))
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    let name = args.text("name").unwrap_or_default().to_os_string();
    super::ended(restart(inv, &name, args.flag("fresh"), args.flag("force")));
}
