//! Where rex-crew keeps things, as bin/rex-crew finds them. Paths are
//! strings joined the way Python's os.path.join joins them, so a path
//! printed by either side is the same bytes.

use std::env;
use std::ffi::CStr;

/// os.path.join(a, b) for POSIX: b alone when it's absolute.
pub fn join(a: &str, b: &str) -> String {
    if b.starts_with('/') || a.is_empty() {
        b.to_string()
    } else if a.ends_with('/') {
        format!("{}{}", a, b)
    } else {
        format!("{}/{}", a, b)
    }
}

/// os.path.join(a, b, c, ...).
pub fn join_all(parts: &[&str]) -> String {
    parts
        .iter()
        .skip(1)
        .fold(parts[0].to_string(), |acc, p| join(&acc, p))
}

/// An environment variable as Python's os.environ.get() gives it: None
/// when unset (non-UTF-8 values are read lossily).
pub fn var(name: &str) -> Option<String> {
    env::var_os(name).map(|v| v.to_string_lossy().into_owned())
}

/// os.environ.get(name) or None: unset and empty are the same.
pub fn var_set(name: &str) -> Option<String> {
    var(name).filter(|v| !v.is_empty())
}

/// os.path.expanduser("~"): $HOME when set (even empty), else the
/// password database's home for this user.
pub fn home() -> String {
    if let Some(h) = var("HOME") {
        return h;
    }
    // SAFETY: getpwuid returns a pointer into static storage or null; the
    // fields are read at once, on this thread, before any other call.
    unsafe {
        let pw = libc::getpwuid(libc::getuid());
        if pw.is_null() || (*pw).pw_dir.is_null() {
            return "~".to_string(); // expanduser leaves it as it was
        }
        CStr::from_ptr((*pw).pw_dir).to_string_lossy().into_owned()
    }
}

/// Where home crews live: $REX_CREW_CONFIG_HOME, else $XDG_CONFIG_HOME/rex-crew
/// (~/.config/rex-crew).
pub fn config_home() -> String {
    if let Some(base) = var_set("REX_CREW_CONFIG_HOME") {
        return base;
    }
    let xdg = var_set("XDG_CONFIG_HOME").unwrap_or_else(|| join(&home(), ".config"));
    join(&xdg, "rex-crew")
}

/// Where state lives: $REX_CREW_HOME, else $XDG_STATE_HOME/rex-crew
/// (~/.local/state/rex-crew).
pub fn state_home() -> String {
    if let Some(base) = var_set("REX_CREW_HOME") {
        return base;
    }
    let xdg = var_set("XDG_STATE_HOME").unwrap_or_else(|| join_all(&[&home(), ".local", "state"]));
    join(&xdg, "rex-crew")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn joins_like_posixpath() {
        assert_eq!(join("a", "b"), "a/b");
        assert_eq!(join("a/", "b"), "a/b");
        assert_eq!(join("a", "/b"), "/b");
        assert_eq!(join("", "b"), "b");
        assert_eq!(join("a", ""), "a/");
        assert_eq!(join_all(&["/x", "y", "z.json"]), "/x/y/z.json");
    }
}
