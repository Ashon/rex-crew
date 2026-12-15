//! Starting rex-crew again (a relay, a background refresh): always through
//! the stub, bin/rex-crew, which runs this build (or the frozen Python under
//! REX_CREW_IMPL=python; rust/README.md rule 14, design 6.1). The Python's update_self(),
//! brew_keg(), stable_script(), self_command(), self_env(), self_python()
//! and outliving_env().

use std::collections::BTreeMap;
use std::ffi::OsString;
use std::process::{Command, Stdio};
use std::time::Duration;

use crate::paths::{
    dirname, is_dir, is_executable, is_file, join, join_all, realpath, var_set, which,
};
use crate::proc;

/// Where Homebrew lives (the Python's BREW_PREFIXES).
pub const BREW_PREFIXES: [&str; 3] = ["/opt/homebrew", "/usr/local", "/home/linuxbrew/.linuxbrew"];

/// The stub this binary belongs to: ../bin/rex-crew from libexec/, links
/// resolved (the Python's realpath(__file__)).
pub fn own_stub() -> String {
    let exe = std::env::current_exe()
        .map(|p| p.to_string_lossy().into_owned())
        .unwrap_or_default();
    realpath(&join_all(&[
        &dirname(&dirname(&realpath(&exe))),
        "bin",
        "rex-crew",
    ]))
}

/// update_self(): the installed rex-crew, $REX_CREW_TEST_SELF in tests.
pub fn update_self() -> String {
    var_set("REX_CREW_TEST_SELF").unwrap_or_else(own_stub)
}

/// brew_keg(script)'s base: the folder that holds "bin" and "share" for a
/// script in PREFIX/Cellar/rex-crew/VERSION/bin/rex-crew (opt/rex-crew when
/// opt has the formula's share folder, else the keg); None for a checkout.
fn brew_base(script: &str) -> Option<String> {
    let rest = script.strip_suffix("/bin/rex-crew")?;
    let (head, version) = rest.rsplit_once('/')?;
    let prefix = head.strip_suffix("/Cellar/rex-crew")?;
    if prefix.is_empty() || version.is_empty() {
        return None;
    }
    let keg = dirname(&dirname(script));
    let opt = join_all(&[prefix, "opt", "rex-crew"]);
    Some(if is_dir(&join_all(&[&opt, "share", "rex-crew"])) {
        opt
    } else {
        keg
    })
}

/// brew_keg(script)'s "bin": the path that outlives `brew upgrade` for a
/// script in PREFIX/Cellar/rex-crew/VERSION/bin/rex-crew (opt/rex-crew's
/// when opt has the formula's share folder, else the keg's own); None for
/// a checkout.
pub fn brew_bin(script: &str) -> Option<String> {
    brew_base(script).map(|base| join_all(&[&base, "bin", "rex-crew"]))
}

/// package_root(): where rex-crew's other files are (rex/, skills/, the
/// plugin manifests): the checkout this stub is in, or under Homebrew the
/// stable share/rex-crew.
pub fn package_root() -> String {
    package_root_of(&own_stub())
}

/// package_root(script) for a stub's resolved path.
fn package_root_of(script: &str) -> String {
    match brew_base(script) {
        Some(base) => join_all(&[&base, "share", "rex-crew"]),
        None => dirname(&dirname(script)),
    }
}

/// stable_script(): this rex-crew by a path that outlives an upgrade.
pub fn stable_script() -> String {
    brew_bin(&update_self()).unwrap_or_else(own_stub)
}

/// shlex.quote(text).
pub fn shlex_quote(text: &str) -> String {
    let plain = |c: char| c.is_ascii_alphanumeric() || "_@%+=:,./-".contains(c);
    if !text.is_empty() && text.chars().all(plain) {
        return text.to_string();
    }
    format!("'{}'", text.replace('\'', "'\"'\"'"))
}

/// cli_name(): the rex-crew command as other agents' shells can run it. The
/// bare name when the user's PATH finds this stub; a copy in a Claude Code
/// plugin's bin/ doesn't count (it is on PATH for Claude's own tools only),
/// so other agents get the full path instead.
pub fn cli_name() -> String {
    let me = own_stub();
    let path = crate::paths::var("PATH").unwrap_or_default();
    for dir in path.split(':') {
        if dir.is_empty() || format!("{}/", dir).contains("/.claude/plugins/") {
            continue;
        }
        let cand = join(dir, "rex-crew");
        if is_file(&cand) && is_executable(&cand) {
            if realpath(&cand) == me {
                return "rex-crew".to_string();
            }
            break;
        }
    }
    // stable_script(me): REX_CREW_TEST_SELF doesn't count here.
    shlex_quote(&brew_bin(&me).unwrap_or(me))
}

/// macOS's /usr/bin/python3 runs the developer tools' Python: true when
/// there is one. Without it, running /usr/bin/python3 opens an install
/// dialog. The developer folder is found as `xcode-select -p` finds it
/// ($DEVELOPER_DIR, the folder `xcode-select -s` chose, Xcode's, the
/// Command Line Tools'), without starting it: the Python's usable_python()
/// runs xcode-select, but only on its fallback path, which a status line
/// never takes.
fn developer_python() -> bool {
    let chosen = var_set("DEVELOPER_DIR").or_else(|| {
        std::fs::read_link("/var/db/xcode_select_link")
            .ok()
            .map(|p| p.to_string_lossy().into_owned())
    });
    let dir = chosen.or_else(|| {
        [
            "/Applications/Xcode.app/Contents/Developer",
            "/Library/Developer/CommandLineTools",
        ]
        .into_iter()
        .find(|d| is_dir(d))
        .map(str::to_string)
    });
    dir.is_some_and(|d| is_file(&join_all(&[&d, "usr", "bin", "python3"])))
}

/// usable_python(path): it runs Python 3.8 or later. macOS's
/// /usr/bin/python3 counts only with developer tools installed.
fn usable_python(path: &str) -> bool {
    if !std::path::Path::new(path).exists() {
        return false;
    }
    if path == "/usr/bin/python3" && cfg!(target_os = "macos") && !developer_python() {
        return false;
    }
    let mut cmd = Command::new(path);
    cmd.args(["-c", "import sys; sys.exit(sys.version_info < (3, 8))"])
        .stdin(Stdio::null());
    matches!(proc::run(cmd, None, Duration::from_secs(10)), Ok(out) if out.code == Some(0))
}

/// The newest PREFIX/opt/python@3.X/bin/python3 (a keg-only Homebrew
/// Python), if any.
fn opt_python(prefix: &str) -> Option<String> {
    let entries = std::fs::read_dir(join(prefix, "opt")).ok()?;
    entries
        .filter_map(|e| {
            let name = e.ok()?.file_name().to_string_lossy().into_owned();
            let minor: u32 = name.strip_prefix("python@3.")?.parse().ok()?;
            let bin = join_all(&[prefix, "opt", &name, "bin", "python3"]);
            is_file(&bin).then_some((minor, bin))
        })
        .max()
        .map(|(_, bin)| bin)
}

/// self_python() for the native side, which has no interpreter of its own
/// (design 6.1): the first usable one of Homebrew's bin/python3 or
/// opt/python@3.X, /usr/bin/python3 (with developer tools) and python3 on
/// PATH; "python3" (the stub's own default) when none is.
pub fn self_python() -> String {
    let mut candidates: Vec<String> = BREW_PREFIXES
        .iter()
        .map(|p| join_all(&[p, "bin", "python3"]))
        .collect();
    candidates.extend(BREW_PREFIXES.iter().filter_map(|p| opt_python(p)));
    candidates.push("/usr/bin/python3".to_string());
    candidates.extend(which("python3"));
    let mut seen = Vec::new();
    for c in candidates {
        if !seen.contains(&c) {
            if usable_python(&c) {
                return c;
            }
            seen.push(c);
        }
    }
    "python3".to_string()
}

/// HOMEBREW_PYTHON_RE's match: (prefix, formula) for
/// PREFIX/Cellar/python@3.X/... or PREFIX/opt/python@3.X/... (the shortest
/// prefix, at least one character, no newline in it).
fn homebrew_python_parts(path: &str) -> Option<(String, String)> {
    for (at, _) in path.match_indices('/') {
        let prefix = &path[..at];
        if prefix.contains('\n') {
            return None;
        }
        if prefix.is_empty() {
            continue;
        }
        let rest = &path[at + 1..];
        let Some(rest) = rest
            .strip_prefix("Cellar/")
            .or_else(|| rest.strip_prefix("opt/"))
        else {
            continue;
        };
        let Some(version) = rest.strip_prefix("python@") else {
            continue;
        };
        let digits = version
            .find(|c: char| !(c.is_ascii_digit() || c == '.'))
            .unwrap_or(version.len());
        if digits > 0 && version[digits..].starts_with('/') {
            let formula = format!("python@{}", &version[..digits]);
            return Some((prefix.to_string(), formula));
        }
    }
    None
}

/// lasting_python(path): an interpreter path to write down for later runs
/// (init.lua): a Homebrew Python becomes the prefix's bin/python3, which
/// follows whichever python@3 Homebrew links; a keg-only one its
/// opt/python@3.X path; anything else stays as it is.
pub fn lasting_python(path: &str) -> String {
    let Some((prefix, formula)) =
        homebrew_python_parts(path).or_else(|| homebrew_python_parts(&realpath(path)))
    else {
        return path.to_string();
    };
    let exists = |p: &str| std::path::Path::new(p).exists();
    let linked = join_all(&[&prefix, "bin", "python3"]);
    if exists(&linked) {
        return linked;
    }
    let opt_bin = join_all(&[&prefix, "opt", &formula, "bin"]);
    for name in [crate::paths::basename(path).as_str(), "python3"] {
        let candidate = join(&opt_bin, name);
        if exists(&candidate) {
            return candidate;
        }
    }
    path.to_string()
}

/// self_command(args): the argv that starts rex-crew again: the stub run
/// as a command, or `PYTHON -X utf8 STUB` when it isn't executable (UTF-8
/// mode, as the stub runs the Python).
pub fn self_command(args: &[&str]) -> Vec<String> {
    let script = stable_script();
    let mut argv = if is_executable(&script) {
        vec![script]
    } else {
        vec![self_python(), "-X".to_string(), "utf8".to_string(), script]
    };
    argv.extend(args.iter().map(|a| a.to_string()));
    argv
}

/// This process's environment.
pub fn environ() -> BTreeMap<OsString, OsString> {
    std::env::vars_os().collect()
}

/// outliving_env(): the environment for a process that outlives the action
/// that started it, without the pinned server's instance id (it changes
/// when Rex restarts; REX_SERVER, the socket path, stays).
pub fn outliving_env() -> BTreeMap<OsString, OsString> {
    let mut env = environ();
    env.remove(&OsString::from("REX_CREW_SERVER_INSTANCE"));
    env
}

/// self_env(env): env with REX_CREW_PYTHON naming the interpreter the
/// stub runs the Python with (never one inherited: it may be gone).
pub fn self_env(mut env: BTreeMap<OsString, OsString>) -> BTreeMap<OsString, OsString> {
    env.insert("REX_CREW_PYTHON".into(), self_python().into());
    env
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn package_root_shapes() {
        let base = std::env::temp_dir().join(format!("rex-crew-pkgroot-{}", std::process::id()));
        let base = base.to_string_lossy().into_owned();
        let _ = std::fs::remove_dir_all(&base);
        // A checkout: the folder above bin/.
        assert_eq!(
            package_root_of("/src/rex-crew/bin/rex-crew"),
            "/src/rex-crew"
        );
        // A keg with no opt/rex-crew/share/rex-crew: the keg's own share.
        let keg = format!("{}/Cellar/rex-crew/0.5.0/bin/rex-crew", base);
        assert_eq!(
            package_root_of(&keg),
            format!("{}/Cellar/rex-crew/0.5.0/share/rex-crew", base)
        );
        // opt has the formula's share folder: opt's, which outlives upgrades.
        std::fs::create_dir_all(format!("{}/opt/rex-crew/share/rex-crew", base)).unwrap();
        assert_eq!(
            package_root_of(&keg),
            format!("{}/opt/rex-crew/share/rex-crew", base)
        );
        // Not the keg's shape: a checkout's answer.
        assert_eq!(
            package_root_of("/Cellar/rex-crew/0.5.0/bin/rex-crew"),
            "/Cellar/rex-crew/0.5.0"
        );
        let _ = std::fs::remove_dir_all(&base);
    }

    #[test]
    fn lasting_python_cases() {
        let base = std::env::temp_dir().join(format!("rex-crew-lasting-{}", std::process::id()));
        let base = base.to_string_lossy().into_owned();
        let _ = std::fs::remove_dir_all(&base);
        let cellar = format!("{}/Cellar/python@3.12/3.12.8/bin/python3.12", base);
        // Not a Homebrew Python, or nothing better there: as it is.
        assert_eq!(lasting_python("/usr/bin/python3"), "/usr/bin/python3");
        assert_eq!(
            lasting_python("/x/Cellar/python@/bin/python3"),
            "/x/Cellar/python@/bin/python3"
        );
        assert_eq!(lasting_python(&cellar), cellar);
        // Keg-only: opt/python@3.X/bin, by the same name first.
        let opt_bin = format!("{}/opt/python@3.12/bin", base);
        std::fs::create_dir_all(&opt_bin).unwrap();
        std::fs::write(format!("{}/python3", opt_bin), "").unwrap();
        assert_eq!(lasting_python(&cellar), format!("{}/python3", opt_bin));
        std::fs::write(format!("{}/python3.12", opt_bin), "").unwrap();
        assert_eq!(lasting_python(&cellar), format!("{}/python3.12", opt_bin));
        let opt = format!("{}/opt/python@3.12/bin/python3.12", base);
        assert_eq!(lasting_python(&opt), opt);
        // Linked: the prefix's bin/python3, from Cellar or opt.
        std::fs::create_dir_all(format!("{}/bin", base)).unwrap();
        std::fs::write(format!("{}/bin/python3", base), "").unwrap();
        assert_eq!(lasting_python(&cellar), format!("{}/bin/python3", base));
        assert_eq!(lasting_python(&opt), format!("{}/bin/python3", base));
        // The shortest prefix, as the regex's lazy .+? takes it.
        assert_eq!(
            homebrew_python_parts("/a/opt/python@3.9/x/Cellar/python@3.12/y"),
            Some(("/a".to_string(), "python@3.9".to_string()))
        );
        assert_eq!(homebrew_python_parts("/Cellar/python@3.12/y"), None);
        let _ = std::fs::remove_dir_all(&base);
    }

    #[test]
    fn brew_paths() {
        assert_eq!(brew_bin("/x/checkout/bin/rex-crew"), None);
        assert_eq!(brew_bin("/Cellar/rex-crew/1.0/bin/rex-crew"), None); // no prefix
        assert_eq!(brew_bin("/p/Cellar/rex-crew//bin/rex-crew"), None);
        assert_eq!(brew_bin("/p/Cellar/rex-crew/1/2/bin/rex-crew"), None);
        // No opt/rex-crew/share/rex-crew under /nonexistent: the keg's own.
        assert_eq!(
            brew_bin("/nonexistent/Cellar/rex-crew/0.5.0/bin/rex-crew").as_deref(),
            Some("/nonexistent/Cellar/rex-crew/0.5.0/bin/rex-crew")
        );
    }
}
