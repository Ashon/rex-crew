//! `rex-crew whoami`: which project and member this pane is.

use std::os::unix::ffi::OsStrExt;

use crate::args::{self, Arg, Spec};
use crate::cli::Invocation;
use crate::error::Result;
use crate::identity::{env_identity, identify_block, identity_state_readable};
use crate::jsonfmt;
use crate::out;
use crate::project::{no_such_project, project_known};

const USAGE: &str = "usage: rex-crew whoami [-h] [--json]";
const HELP: &str = "show which project and member this pane is

options:
  -h, --help  show this help message and exit
  --json
";

/// A JSON string for an environment value: its text, with bytes that aren't
/// UTF-8 as the escapes json.dumps writes for the surrogates Python holds
/// them as.
fn json_env(value: &std::ffi::OsStr) -> String {
    let mut out = String::from("\"");
    for chunk in value.as_bytes().utf8_chunks() {
        let mut part = String::new();
        jsonfmt::write_str(&mut part, chunk.valid(), true);
        out.push_str(&part[1..part.len() - 1]);
        for b in chunk.invalid() {
            out.push_str(&format!("\\udc{:02x}", b));
        }
    }
    out.push('"');
    out
}

fn json_text(value: Option<&str>) -> String {
    match value {
        None => "null".to_string(),
        Some(text) => {
            let mut out = String::new();
            jsonfmt::write_str(&mut out, text, true);
            out
        }
    }
}

fn whoami(json: bool) -> Result<()> {
    let block = std::env::var_os("REX_BLOCK");
    // A block id that isn't UTF-8 is no pane rex-crew knows.
    let block_text = block.as_ref().and_then(|b| b.to_str());
    // (project, name): the name is None only from the environment.
    let mut who: Option<(String, Option<String>)> = None;
    if let Some((project, name)) = identify_block(block_text)? {
        who = Some((project, Some(name)));
    } else if let Some((project, name)) = env_identity()? {
        // Trusted only for a project that exists; when rex-crew's state
        // can't be read here (a sandbox), there is no telling, so it is.
        if identity_state_readable() && !project_known(&project)? {
            return Err(no_such_project(&project));
        }
        who = Some((project, name));
    }
    let (project, name) = match &who {
        Some((p, n)) => (Some(p.as_str()), n.as_deref()),
        None => (None, None),
    };
    if json {
        out::print(&format!(
            "{{\"block_id\": {}, \"project\": {}, \"name\": {}}}\n",
            block.as_deref().map_or("null".to_string(), json_env),
            json_text(project),
            json_text(name)
        ));
    } else if let Some(project) = project.filter(|p| !p.is_empty()) {
        out::print(&format!(
            "{} in project {}\n",
            name.unwrap_or("None"),
            project
        ));
    } else {
        out::print("not a rex-crew pane\n");
    }
    Ok(())
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP).arg(Arg::flag(&["--json"]))
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    super::ended(whoami(args.flag("json")));
}
