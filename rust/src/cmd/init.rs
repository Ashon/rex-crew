//! `rex-crew init`: create a crew for a directory, a home crew or a repo
//! crew.

use std::ffi::OsStr;
use std::os::unix::ffi::OsStrExt;
use std::path::Path;

use serde_json::{json, Map, Value};

use crate::agents::{apply_default, builtin_preset, check_model, default_reach};
use crate::args::{self, Arg, Args, Spec, Val};
use crate::cli::Invocation;
use crate::crew_err;
use crate::error::{CrewError, Result};
use crate::fsx::{strerror, write_json, FsError};
use crate::out;
use crate::paths::{basename, dirname, is_dir, is_file, join_all, realpath};
use crate::project::{
    home_config_path, home_crews_on, name_ok, name_taken, register, repo_config_path, slugify,
    validate_config, Kind, Project, CONFIG_DIR, RESERVED_NAMES, SETTINGS,
};
use crate::pyrepr::{os_repr, str_repr};

const DEFAULT_LEADER_RATIO: f64 = 0.5;
/// A repo crew's .rex-crew/.gitignore.
const REPO_CREW_IGNORE: &str = "# Messages waiting for the rex-crew relay\noutbox/\n";

const USAGE: &str = "usage: rex-crew init [-h] [--in-repo] [--name NAME] [--leader LEADER]
                     [--crew [NAME:AGENT ...]] [--root ROOT] [--force]
                     [--effort EFFORT] [--model MODEL]";
const HELP: &str = "create a crew for this directory: a home crew in ~/.config/rex-crew/crews/NAME
(default), or .rex-crew/crew.json with --in-repo

options:
  -h, --help            show this help message and exit
  --in-repo             keep the crew in the project's .rex-crew/crew.json (a
                        repo crew)
  --name NAME           project name (default: directory name)
  --leader LEADER       leader agent (default: claude)
  --crew [NAME:AGENT ...]
                        crew members to add
  --root ROOT           the directory the crew works in (default: current
                        directory)
  --force               overwrite an existing config; and take a --model Claude
                        Code or Codex doesn't seem to know, as it is
  --effort EFFORT       the crew's default reasoning effort, such as medium
  --model MODEL         the crew's default model, for members on the leader's
                        agent (other agents: `rex-crew set model NAME --agent
                        AGENT`)
";

/// An option's value as text; refused, by the name the Python gives it,
/// when it isn't valid UTF-8 (a JSON file can't hold it).
fn utf8<'a>(label: &str, value: Option<&'a OsStr>) -> Result<Option<&'a str>> {
    match value.map(OsStr::to_str) {
        Some(None) => Err(crew_err!("{} isn't valid UTF-8", label)),
        Some(text) => Ok(text),
        None => Ok(None),
    }
}

/// new_crew_config(name, leader, crew_specs).
fn new_crew_config(name: &str, leader: &str, specs: &[&str]) -> Value {
    let crew: Vec<Value> = specs
        .iter()
        .map(|spec| {
            let (cname, agent) = spec.split_once(':').unwrap_or((spec, ""));
            json!({
                "name": cname,
                "agent": if agent.is_empty() { "claude" } else { agent },
                "role": "",
            })
        })
        .collect();
    json!({
        "version": 1,
        "project": name,
        "leader": {"agent": leader},
        "layout": {"leader_ratio": DEFAULT_LEADER_RATIO},
        "brief": "",
        "crew": crew,
    })
}

fn init(args: &Args) -> Result<()> {
    let root = utf8("--root", args.text("root"))?.filter(|r| !r.is_empty());
    let leader = utf8("--leader", args.text("leader"))?.unwrap_or("claude");
    let specs: Vec<&str> = match args.list("crew") {
        Some(list) => list
            .iter()
            .map(|s| {
                s.to_str()
                    .ok_or_else(|| crew_err!("--crew isn't valid UTF-8"))
            })
            .collect::<Result<_>>()?,
        None => Vec::new(),
    };
    let given = [
        utf8("--effort", args.text("effort"))?.filter(|v| !v.is_empty()),
        utf8("--model", args.text("model"))?.filter(|v| !v.is_empty()),
    ];
    let root = match root {
        Some(root) => realpath(root),
        // os.getcwd(): a directory that is gone is its OSError, one line.
        None => {
            let cwd = std::env::current_dir().map_err(|e| CrewError(strerror(&e)))?;
            match cwd.to_str() {
                Some(cwd) => realpath(cwd),
                None => return Err(crew_err!("this directory's path isn't valid UTF-8")),
            }
        }
    };
    let in_repo = args.flag("in_repo");
    let named = args.text("name").filter(|n| !n.is_empty());
    let name = match named {
        // A name that isn't UTF-8 is a bad one.
        Some(n) => match n.to_str() {
            Some(n) => n.to_string(),
            None => {
                return Err(crew_err!(
                    "bad project name {} (use a-z, 0-9, - and _)",
                    os_repr(n.as_bytes())
                ))
            }
        },
        None => slugify(&basename(&root)),
    };
    if !name_ok(&name) || RESERVED_NAMES.contains(&name.as_str()) {
        return Err(crew_err!(
            "bad project name {} (use a-z, 0-9, - and _)",
            str_repr(&name)
        ));
    }
    let path = if in_repo {
        repo_config_path(&root)
    } else {
        home_config_path(&name)
    };
    if Path::new(&path).exists() && !args.flag("force") {
        return Err(crew_err!(
            "{} already exists (pass --force to overwrite)",
            path
        ));
    }
    if in_repo {
        let homes = home_crews_on(&root, None);
        if let Some(first) = homes.first() {
            return Err(crew_err!(
                "the home crew {} already works in {}; a repo crew there would take over from \
                 it. Use `rex-crew -p {} move --to-repo` to move it into the repo",
                homes.join(", "),
                root,
                first
            ));
        }
    }
    if let Some(taken) = name_taken(&name, &path)? {
        return Err(crew_err!(
            "the project name {} is already used by {}; pass --name to pick another",
            str_repr(&name),
            taken
        ));
    }
    if !in_repo {
        if is_file(&repo_config_path(&root)) {
            return Err(crew_err!(
                "{} has a repo crew ({}), which wins over a home crew for the same directory; \
                 move it with `rex-crew move --to-home`, or pass --in-repo",
                root,
                repo_config_path(&root)
            ));
        }
        let others = home_crews_on(&root, Some(&name));
        if !others.is_empty() {
            return Err(crew_err!(
                "the home crew {} already works in {}; one directory takes one home crew",
                others.join(", "),
                root
            ));
        }
        if !is_dir(&root) {
            return Err(crew_err!("{} is not a directory", root));
        }
    }
    if builtin_preset(leader).is_none() {
        out::eprint(&format!(
            "note: {} is not a built-in agent; define it under \"agents\"\n",
            str_repr(leader)
        ));
    }
    if let Some(model) = given[1] {
        check_model(leader, model, args.flag("force"))?;
    }
    // The defaults are checked before anything is written, on a project that
    // is only this config.
    let mut view = Project {
        config_path: path.clone(),
        definition_dir: dirname(&path),
        kind: if in_repo { Kind::Repo } else { Kind::Home },
        config: new_crew_config(&name, leader, &specs),
        root: root.clone(),
        name: name.clone(),
        state_path: String::new(),
        state: Map::new(),
        read_as: Vec::new(),
    };
    let mut notes = Vec::new();
    for (key, value) in SETTINGS.iter().zip(given) {
        if let Some(value) = value {
            notes.extend(apply_default(&mut view, key, value, None)?);
            notes.push(format!(
                "default {} {} for {}",
                key,
                value,
                default_reach(&view, key, None)
            ));
        }
    }
    let mut cfg = view.config;
    if !in_repo {
        cfg["root"] = json!(root);
    }
    let cfg = validate_config(cfg, &path)?;
    write_json(&path, &cfg)?;
    if in_repo {
        let ignore = join_all(&[&root, CONFIG_DIR, ".gitignore"]);
        std::fs::write(&ignore, REPO_CREW_IGNORE).map_err(|err| FsError { path: ignore, err })?;
    }
    register(&name, &root, &path)?;
    let crew = cfg["crew"].as_array().map_or(0, Vec::len);
    let mut text = format!(
        "created {} ({} crew {} for {}, leader {}, {} crew)\n",
        path,
        if in_repo { "repo" } else { "home" },
        str_repr(&name),
        root,
        leader,
        crew
    );
    for note in notes {
        text.push_str(&format!("  {}\n", note));
    }
    out::print(&text);
    Ok(())
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP)
        .arg(Arg::flag(&["--in-repo"]))
        .arg(Arg::opt(&["--name"]))
        .arg(Arg::opt(&["--leader"]).default(Val::Text("claude".into())))
        .arg(Arg::opt(&["--crew"]).star().metavar("NAME:AGENT"))
        .arg(Arg::opt(&["--root"]))
        .arg(Arg::flag(&["--force"]))
        .arg(Arg::opt(&["--effort"]))
        .arg(Arg::opt(&["--model"]))
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    super::ended(init(&args));
}
