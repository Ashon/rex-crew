//! `rex-crew move`: the crew's crew.json and brief.md between the repo
//! (.rex-crew/) and home (crews/NAME), under the project's lock. The new
//! copy is written and checked before the old one goes.

use std::fs;
use std::os::unix::fs::DirBuilderExt;
use std::path::Path;
use std::process::Command;
use std::time::Duration;

use serde_json::{json, Value};

use crate::args::{self, Arg, Spec};
use crate::cli::Invocation;
use crate::crew_err;
use crate::error::Result;
use crate::fsx::{makedirs_named, read_json, FsError};
use crate::jsonfmt::file_text;
use crate::out;
use crate::paths::{abspath, dirname, is_dir, is_file, join, join_all};
use crate::proc;
use crate::project::{
    crews_dir, home_crews_on, register, registry_path, repo_config_path, Kind, Locked, Project,
    CONFIG_DIR, CONFIG_FILE,
};

/// A .gitignore for a .rex-crew folder rex-crew made only for the outbox.
const OUTBOX_ONLY_IGNORE: &str = "# rex-crew's message outbox; nothing here belongs in git\n*\n";
/// A repo crew's .rex-crew/.gitignore.
const REPO_CREW_IGNORE: &str = "# Messages waiting for the rex-crew relay\noutbox/\n";

const USAGE: &str = "usage: rex-crew move [-h] (--to-home | --to-repo)";
const HELP: &str = "move the crew's crew.json and brief.md between the repo (.rex-crew/) and home
(~/.config/rex-crew/crews/NAME)

options:
  -h, --help  show this help message and exit
  --to-home   make a repo crew a home crew
  --to-repo   make a home crew a repo crew
";

type Fs<T> = std::result::Result<T, FsError>;

fn named<T>(path: &str, result: std::io::Result<T>) -> Fs<T> {
    result.map_err(|err| FsError {
        path: path.to_string(),
        err,
    })
}

fn exists(path: &str) -> bool {
    Path::new(path).exists()
}

/// os.path.relpath(path, start).
fn relpath(path: &str, start: &str) -> String {
    let (path, start) = (abspath(path), abspath(start));
    let parts = |p: &str| -> Vec<String> {
        p.split('/')
            .filter(|x| !x.is_empty())
            .map(str::to_string)
            .collect()
    };
    let (path, start) = (parts(&path), parts(&start));
    let common = path.iter().zip(&start).take_while(|(a, b)| a == b).count();
    let mut out: Vec<&str> = vec![".."; start.len() - common];
    out.extend(path[common..].iter().map(String::as_str));
    if out.is_empty() {
        ".".to_string()
    } else {
        out.join("/")
    }
}

/// git_says(root, args): run git in root; its exit status, or None when git
/// or a repo is missing. Only the status is read: what it prints (a path,
/// which may hold any bytes) is never decoded.
fn git_says(root: &str, args: &[&str]) -> Option<i32> {
    let mut cmd = Command::new("git");
    cmd.arg("-C").arg(root).args(args);
    proc::run(cmd, None, Duration::from_secs(10))
        .ok()
        .map(|out| out.returncode())
}

fn git_tracks(root: &str, path: &str) -> bool {
    git_says(
        root,
        &["ls-files", "--error-unmatch", "--", &relpath(path, root)],
    ) == Some(0)
}

/// A .gitignore as the Python reads it to compare with its own two: None
/// when it can't be read; text that isn't UTF-8 is nobody's own ("" here),
/// and line ends are read as "\n".
fn read_ignore(path: &str) -> Option<String> {
    let data = fs::read(path).ok()?;
    Some(match String::from_utf8(data) {
        Ok(text) => text.replace("\r\n", "\n").replace('\r', "\n"),
        Err(_) => String::new(),
    })
}

/// The crew.json as it is in the file, to carry over.
fn file_config(project: &Project) -> Result<serde_json::Map<String, Value>> {
    match read_json(&project.config_path)? {
        Some(Value::Object(cfg)) => Ok(cfg),
        _ => Err(crew_err!("{} is missing", project.config_path)),
    }
}

fn brief_path(project: &Project) -> String {
    join(&project.definition_dir, "brief.md")
}

fn read_brief(project: &Project) -> Result<Option<Vec<u8>>> {
    let path = brief_path(project);
    if !is_file(&path) {
        return Ok(None);
    }
    Ok(Some(named(&path, fs::read(&path))?))
}

/// tempfile.mkdtemp(prefix, dir): a new folder only this user can enter.
fn mkdtemp(dir: &str, prefix: &str) -> Fs<String> {
    const LETTERS: &[u8] = b"abcdefghijklmnopqrstuvwxyz0123456789_";
    let mut seed = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |d| d.as_nanos() as u64)
        ^ (u64::from(std::process::id()) << 32);
    let mut path = String::new();
    for _ in 0..10000 {
        let mut name = String::from(prefix);
        for _ in 0..8 {
            seed = seed
                .wrapping_mul(6364136223846793005)
                .wrapping_add(1442695040888963407);
            name.push(LETTERS[(seed >> 33) as usize % LETTERS.len()] as char);
        }
        path = join(dir, &name);
        match fs::DirBuilder::new().mode(0o700).create(&path) {
            Ok(()) => return Ok(path),
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
            Err(err) => return Err(FsError { path, err }),
        }
    }
    Err(FsError {
        path,
        err: std::io::Error::from_raw_os_error(libc::EEXIST),
    })
}

/// write_new(path, data): write bytes to path through a temp file; refuse
/// if path exists.
fn write_new(path: &str, data: &[u8]) -> Result<()> {
    let tmp = format!("{}.tmp.{}", path, std::process::id());
    named(&tmp, fs::write(&tmp, data))?;
    if exists(path) {
        named(&tmp, fs::remove_file(&tmp))?;
        return Err(crew_err!(
            "{} appeared while moving; nothing was changed",
            path
        ));
    }
    Ok(named(&tmp, fs::rename(&tmp, path))?)
}

/// One thing to take back, for all_or_nothing()'s undo list.
type Step = Box<dyn FnOnce() -> Fs<()>>;

/// keep_file(path): how to put a file back as it is now (gone, if it isn't
/// there).
fn keep_file(path: &str) -> Step {
    let data = fs::read(path).ok();
    let path = path.to_string();
    Box::new(move || match data {
        None if is_file(&path) => named(&path, fs::remove_file(&path)),
        None => Ok(()),
        // Untouched (the step that would have changed it is the one that
        // failed): nothing to write.
        Some(data) if is_file(&path) && named(&path, fs::read(&path))? == data => Ok(()),
        Some(data) => named(&path, fs::write(&path, data)),
    })
}

/// all_or_nothing(undo): the steps of a move that come after its copy was
/// checked. When one fails, what was done is taken back (the last step
/// first), and the move is refused in one line: nothing was moved. Without
/// this the crew was left in both places, and the repo's copy is the one
/// that wins.
fn all_or_nothing<T>(
    mut undo: Vec<Step>,
    steps: impl FnOnce(&mut Vec<Step>) -> Result<T>,
) -> Result<T> {
    let why = match steps(&mut undo) {
        Ok(done) => return Ok(done),
        Err(why) => why,
    };
    let failed: Vec<String> = undo
        .into_iter()
        .rev()
        .filter_map(|step| step().err())
        .map(|e| e.to_string())
        .collect();
    if failed.is_empty() {
        Err(crew_err!("{}; nothing was moved", why))
    } else {
        Err(crew_err!(
            "{}; undoing the move failed too ({})",
            why,
            failed.join("; ")
        ))
    }
}

/// What a move did: the crew where it is now, the files removed, notes.
struct Moved {
    project: Project,
    removed: Vec<String>,
    notes: Vec<String>,
}

fn same_json(path: &str, cfg: &Value) -> Result<bool> {
    Ok(read_json(path)?.as_ref() == Some(cfg))
}

fn move_to_home(project: &Project) -> Result<Moved> {
    if project.kind == Kind::Home {
        return Err(crew_err!(
            "{} is already a home crew ({})",
            project.name,
            project.config_path
        ));
    }
    let target_dir = join(&crews_dir(), &project.name);
    if exists(&target_dir) {
        return Err(crew_err!(
            "{} already exists; nothing was moved",
            target_dir
        ));
    }
    let others = home_crews_on(&project.root, None);
    if !others.is_empty() {
        return Err(crew_err!(
            "the home crew {} already works in {}; nothing was moved",
            others.join(", "),
            project.root
        ));
    }
    let mut cfg = file_config(project)?;
    cfg.insert("project".to_string(), json!(project.name));
    cfg.insert("root".to_string(), json!(project.root));
    let cfg = Value::Object(cfg);
    let brief = read_brief(project)?;
    // Build the new folder beside its final place, check it, then rename it in.
    makedirs_named(&crews_dir())?;
    let tmp = mkdtemp(&crews_dir(), &format!(".{}.moving-", project.name))?;
    let built = (|| -> Result<()> {
        let (new_cfg, new_brief) = (join(&tmp, CONFIG_FILE), join(&tmp, "brief.md"));
        named(&new_cfg, fs::write(&new_cfg, file_text(&cfg)))?;
        if let Some(brief) = &brief {
            named(&new_brief, fs::write(&new_brief, brief))?;
        }
        let brief_kept = match &brief {
            Some(brief) => named(&new_brief, fs::read(&new_brief))? == *brief,
            None => true,
        };
        if !same_json(&new_cfg, &cfg)? || !brief_kept {
            return Err(crew_err!(
                "the copy in {} doesn't match; nothing was moved",
                tmp
            ));
        }
        if exists(&target_dir) {
            return Err(crew_err!(
                "{} appeared while moving; nothing was moved",
                target_dir
            ));
        }
        Ok(named(&tmp, fs::rename(&tmp, &target_dir))?)
    })();
    if let Err(e) = built {
        let _ = fs::remove_dir_all(&tmp);
        return Err(e);
    }
    let made = target_dir.clone();
    let undo: Vec<Step> = vec![Box::new(move || named(&made, fs::remove_dir_all(&made)))];
    all_or_nothing(undo, |undo| {
        let moved = Project::load(&join(&target_dir, CONFIG_FILE))?;
        if (&moved.name, &moved.root, moved.members())
            != (&project.name, &project.root, project.members())
        {
            return Err(crew_err!(
                "{} doesn't load as the same crew",
                moved.config_path
            ));
        }
        let mut removed = vec![project.config_path.clone()];
        undo.push(keep_file(&project.config_path));
        named(&project.config_path, fs::remove_file(&project.config_path))?;
        if brief.is_some() {
            let path = brief_path(project);
            undo.push(keep_file(&path));
            named(&path, fs::remove_file(&path))?;
            removed.push(path);
        }
        // The repo crew's .gitignore (from init or move --to-repo) would show
        // up in git as untracked now that nothing else is there; the
        // outbox-only one ignores itself. A tracked or user-edited
        // .gitignore is left alone.
        let ignore = join(&project.definition_dir, ".gitignore");
        if read_ignore(&ignore).as_deref() == Some(REPO_CREW_IGNORE)
            && !git_tracks(&project.root, &ignore)
        {
            undo.push(keep_file(&ignore));
            named(&ignore, fs::write(&ignore, OUTBOX_ONLY_IGNORE))?;
        }
        undo.push(keep_file(&registry_path()));
        register(&moved.name, &moved.root, &moved.config_path)?;
        Ok(Moved {
            project: moved,
            removed,
            notes: Vec::new(),
        })
    })
}

fn move_to_repo(project: &Project) -> Result<Moved> {
    if project.kind == Kind::Repo {
        return Err(crew_err!(
            "{} is already a repo crew ({})",
            project.name,
            project.config_path
        ));
    }
    if !is_dir(&project.root) {
        return Err(crew_err!(
            "the crew's root {} is not a directory; nothing was moved",
            project.root
        ));
    }
    let target = repo_config_path(&project.root);
    let target_brief = join_all(&[&project.root, CONFIG_DIR, "brief.md"]);
    for path in [&target, &target_brief] {
        if exists(path) {
            return Err(crew_err!("{} already exists; nothing was moved", path));
        }
    }
    let mut cfg = file_config(project)?;
    cfg.shift_remove("root");
    cfg.insert("project".to_string(), json!(project.name));
    let cfg = Value::Object(cfg);
    let brief = read_brief(project)?;
    let folder = dirname(&target);
    let made_folder = !is_dir(&folder);
    makedirs_named(&folder)?;
    let ignore = join(&folder, ".gitignore");
    let mut written: Vec<String> = Vec::new();
    let built = (|| -> Result<Project> {
        write_new(&target, file_text(&cfg).as_bytes())?;
        written.push(target.clone());
        if let Some(brief) = &brief {
            write_new(&target_brief, brief)?;
            written.push(target_brief.clone());
        }
        let moved = Project::load(&repo_config_path(&crate::paths::realpath(&project.root)))?;
        let brief_kept = match &brief {
            Some(brief) => named(&target_brief, fs::read(&target_brief))? == *brief,
            None => true,
        };
        if !same_json(&target, &cfg)?
            || !brief_kept
            || (&moved.name, moved.members()) != (&project.name, project.members())
        {
            return Err(crew_err!(
                "the copy in {} doesn't match; nothing was moved",
                folder
            ));
        }
        Ok(moved)
    })();
    // The copy, and the folder made for it unless something else is in it
    // by now.
    let made = folder.clone();
    let drop_copy = move || -> Fs<()> {
        for path in &written {
            named(path, fs::remove_file(path))?;
        }
        if made_folder {
            let _ = fs::remove_dir(&made);
        }
        Ok(())
    };
    let moved = match built {
        Ok(moved) => moved,
        Err(e) => {
            drop_copy()?;
            return Err(e);
        }
    };
    all_or_nothing(vec![Box::new(drop_copy)], |undo| {
        // A .gitignore that ignores the whole folder (made for a home crew's
        // outbox) would hide crew.json from git: swap it for the repo
        // crew's.
        let current = read_ignore(&ignore);
        if current.is_none() || current.as_deref() == Some(OUTBOX_ONLY_IGNORE) {
            undo.push(keep_file(&ignore));
            named(&ignore, fs::write(&ignore, REPO_CREW_IGNORE))?;
        }
        let mut removed = vec![project.config_path.clone()];
        undo.push(keep_file(&project.config_path));
        named(&project.config_path, fs::remove_file(&project.config_path))?;
        if brief.is_some() {
            let path = brief_path(project);
            undo.push(keep_file(&path));
            named(&path, fs::remove_file(&path))?;
            removed.push(path);
        }
        let mut notes = Vec::new();
        let dir = &project.definition_dir;
        let mut left: Vec<String> = named(dir, fs::read_dir(dir))?
            .flatten()
            .map(|e| crate::cli::shown(&e.file_name()))
            .collect();
        left.sort();
        if left.is_empty() {
            let gone = dir.clone();
            undo.push(Box::new(move || named(&gone, fs::create_dir(&gone))));
            named(dir, fs::remove_dir(dir))?;
        } else {
            notes.push(format!("kept {}: it still holds {}", dir, left.join(", ")));
        }
        let rel = relpath(&target, &project.root);
        if git_says(&project.root, &["check-ignore", "-q", "--", &rel]) == Some(0) {
            notes.push(format!(
                "warning: git ignores {}, so it won't be committed; check the repo's .gitignore \
                 files (`git check-ignore -v {}`)",
                target, rel
            ));
        }
        undo.push(keep_file(&registry_path()));
        register(&moved.name, &moved.root, &moved.config_path)?;
        Ok((removed, notes))
    })
    .map(|(removed, notes)| Moved {
        project: moved,
        removed,
        notes,
    })
}

fn move_crew(inv: &Invocation, to_home: bool) -> Result<()> {
    let mut project = super::resolve(inv)?;
    let moved = {
        let locked: Locked = project.lock()?;
        if to_home {
            move_to_home(&locked)?
        } else {
            move_to_repo(&locked)?
        }
    };
    let mut text = format!(
        "moved crew {} to {}\n",
        moved.project.name,
        moved.project.where_()
    );
    for path in &moved.removed {
        text.push_str(&format!("  removed {}\n", path));
    }
    for note in &moved.notes {
        text.push_str(&format!("  {}\n", note));
    }
    if moved.project.kind == Kind::Home {
        text.push_str("  if the repo tracked those files in git, commit their removal\n");
    } else {
        text.push_str(&format!(
            "  the crew is now in the repo; commit {} if you want it shared\n",
            dirname(&moved.project.config_path)
        ));
    }
    out::print(&text);
    Ok(())
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP)
        .arg(Arg::flag(&["--to-home"]))
        .arg(Arg::flag(&["--to-repo"]))
        .exclusive(&["--to-home", "--to-repo"])
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    super::ended(move_crew(inv, args.flag("to_home")));
}

#[cfg(test)]
mod tests {
    use super::*;

    /// What os.path.relpath gives (Python 3.9).
    #[test]
    fn relpath_as_python() {
        for (path, start, want) in [
            ("/a/b/c", "/a", "b/c"),
            ("/a", "/a/b/c", "../.."),
            ("/a/b", "/a/b", "."),
            ("/a/x/y", "/a/b/c", "../../x/y"),
            ("/", "/a", ".."),
            ("/a", "/", "a"),
            ("/a/b/../c", "/a", "c"),
            ("/a//b/", "/a", "b"),
        ] {
            assert_eq!(relpath(path, start), want, "{} from {}", path, start);
        }
    }

    #[test]
    fn a_gitignore_as_text() {
        let dir = std::env::temp_dir().join(format!("rex-crew-move-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join("ignore").to_string_lossy().into_owned();
        assert_eq!(read_ignore(&path), None);
        for (bytes, want) in [
            (&b"a\r\nb\rc\n"[..], "a\nb\nc\n"),
            (&b"caf\xe9\n"[..], ""),
            (&b""[..], ""),
        ] {
            fs::write(&path, bytes).unwrap();
            assert_eq!(read_ignore(&path).as_deref(), Some(want));
        }
        assert_eq!(read_ignore(&dir.to_string_lossy()), None); // a folder
        fs::remove_dir_all(&dir).unwrap();
    }
}
