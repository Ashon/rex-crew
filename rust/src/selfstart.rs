//! Starting rex-crew again (a relay, a background refresh): always through
//! the stub, bin/rex-crew, which runs this build (rust/README.md rule 14,
//! design 6.1): update_self(), brew_keg(), stable_script(), self_command()
//! and outliving_env(). It starts no Python.

use std::collections::BTreeMap;
use std::ffi::OsString;

use crate::paths::{dirname, is_dir, is_executable, is_file, join, join_all, realpath, var_set};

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

/// cli_name(): the rex-crew command as other agents' shells can run it
/// (cli_path(), shell-quoted).
pub fn cli_name() -> String {
    match cli_path() {
        bare if bare == "rex-crew" => bare,
        path => shlex_quote(&path),
    }
}

/// cli_path(): the rex-crew program other agents can start, as a program
/// (not shell text: an MCP server's "command"). The bare name when the
/// user's PATH finds this stub; a copy in a Claude Code plugin's bin/
/// doesn't count (it is on PATH for Claude's own tools only), so other
/// agents get the full path instead.
pub fn cli_path() -> String {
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
    brew_bin(&me).unwrap_or(me)
}

/// self_command(args): the argv that starts rex-crew again: the stub run
/// as a command, or by /bin/sh when it isn't executable (its sh part runs
/// the native build either way).
pub fn self_command(args: &[&str]) -> Vec<String> {
    let script = stable_script();
    let mut argv = if is_executable(&script) {
        vec![script]
    } else {
        vec!["/bin/sh".to_string(), script]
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
