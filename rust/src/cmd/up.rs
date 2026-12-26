//! `rex-crew up`: lead from this pane: open the crew's panes beside it and
//! start them; with --lead, then start the leader agent in this terminal.

use std::os::unix::process::CommandExt;

use crate::args::{self, Arg, Spec};
use crate::cli::Invocation;
use crate::crew_err;
use crate::error::Result;
use crate::fsx::{strerror, FsError};
use crate::identity::identify_block;
use crate::layout::{ensure_up, leader_argv, pane_env, report_up, UpAsk};
use crate::out;
use crate::paths::var_set;
use crate::pyrepr::str_repr;
use crate::rex::{Rex, World};
use crate::selfstart::shlex_quote;

const USAGE: &str = "usage: rex-crew up [-h] [--force] [--fresh] [--lead] [--json]";
const HELP: &str = "lead from this pane: open crew panes beside it and start them

options:
  -h, --help  show this help message and exit
  --force     lead from this pane even if another tab leads the project
  --fresh     start new agent sessions
  --lead      then start the leader agent in this terminal (from a plain
              shell)
  --json
";

/// How cmd_up() ended, when it didn't fail: done, or refused with exit 2.
enum Ended {
    Done,
    Refused(String),
}

/// cmd_up(args).
fn up(inv: &Invocation, force: bool, fresh: bool, lead: bool, as_json: bool) -> Result<Ended> {
    let rex = Rex::new()?;
    let mut project = super::resolve(inv)?;
    let Some(block) = var_set("REX_BLOCK") else {
        return Err(crew_err!(
            "`rex-crew up` (and `rex-crew` alone) must run inside a Rex pane (REX_BLOCK is not \
             set); use `rex-crew open` from elsewhere"
        ));
    };
    if let Some((crew, name)) = identify_block(Some(&block))? {
        if name != "leader" {
            return Err(crew_err!(
                "this pane is crew member {} of {}; run it from the leader pane",
                str_repr(&name),
                str_repr(&crew)
            ));
        }
    }
    let mut world = World::new(&rex)?;
    if !world.alive(Some(&block)) {
        return Err(crew_err!("this pane ({}) is not open in Rex", block));
    }
    let (result, lead_argv) = {
        let mut locked = project.lock()?;
        if force {
            locked.ensure_slot("leader");
            if let Some(serde_json::Value::Object(lead)) = locked.state.get_mut("leader") {
                if lead.get("block_id").and_then(|b| b.as_str()) != Some(block.as_str()) {
                    lead.shift_remove("block_id");
                }
            }
        }
        if lead {
            locked.check_startable(&["leader"])?; // before this tab changes
        }
        let force_command = format!(
            "rex-crew -p {} up{} --force",
            shlex_quote(&locked.name),
            if lead { " --lead" } else { "" }
        );
        let ask = UpAsk {
            adopt_block: Some(&block),
            force_command: &force_command,
            session_hint: None,
            fresh,
            focus_new: true,
        };
        let result = match ensure_up(&rex, &mut locked, &mut world, &ask)? {
            Ok(result) => result,
            Err(refused) => return Ok(Ended::Refused(refused.0)),
        };
        let mut lead_argv = None;
        if lead {
            // The leader's environment, as open's leader pane has it: who
            // it is (REX_CREW_PROJECT, REX_CREW_NAME=leader) and its
            // preset's env. Taken before leader_argv records the launch.
            let env = pane_env(&locked, "leader");
            lead_argv = leader_argv(&mut locked, fresh)?.map(|argv| (argv, env));
            locked.save_state()?;
        }
        (result, lead_argv)
    };
    report_up(&result, as_json);
    if let Some((argv, env)) = lead_argv {
        // This terminal becomes the leader.
        let _ = std::io::Write::flush(&mut std::io::stdout());
        std::env::set_current_dir(&project.root).map_err(|err| FsError {
            path: project.root.clone(),
            err,
        })?;
        let mut command = std::process::Command::new(&argv[0]);
        command.args(&argv[1..]);
        for (key, value) in &env {
            if let Some(value) = value.as_str() {
                command.env(key, value);
            }
        }
        let err = command.exec();
        return Err(crew_err!(
            "could not start the leader ({}): [Errno {}] {}",
            argv[0],
            err.raw_os_error().unwrap_or(0),
            strerror(&err)
        ));
    }
    Ok(Ended::Done)
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP)
        .arg(Arg::flag(&["--force"]))
        .arg(Arg::flag(&["--fresh"]))
        .arg(Arg::flag(&["--lead"]))
        .arg(Arg::flag(&["--json"]))
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    let ended = up(
        inv,
        args.flag("force"),
        args.flag("fresh"),
        args.flag("lead"),
        args.flag("json"),
    );
    match ended {
        Ok(Ended::Refused(why)) => {
            out::eprint(&format!("rex-crew: {}\n", why));
            out::exit(2);
        }
        Ok(Ended::Done) => {}
        Err(e) => super::ended(Err(e)),
    }
}
