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

/// os.path.normpath.
pub fn normpath(path: &str) -> String {
    if path.is_empty() {
        return ".".to_string();
    }
    // POSIX keeps exactly two leading slashes; three or more are one.
    let initial = if path.starts_with("//") && !path.starts_with("///") {
        2
    } else {
        usize::from(path.starts_with('/'))
    };
    let mut comps: Vec<&str> = Vec::new();
    for comp in path.split('/') {
        if comp.is_empty() || comp == "." {
            continue;
        }
        if comp != ".." || (initial == 0 && comps.is_empty()) || comps.last() == Some(&"..") {
            comps.push(comp);
        } else if !comps.is_empty() {
            comps.pop();
        }
    }
    let joined = format!("{}{}", "/".repeat(initial), comps.join("/"));
    if joined.is_empty() {
        ".".to_string()
    } else {
        joined
    }
}

/// os.getcwd() (lossily as a string; "" if it's gone).
pub fn cwd() -> String {
    env::current_dir()
        .map(|p| p.to_string_lossy().into_owned())
        .unwrap_or_default()
}

/// os.path.abspath.
pub fn abspath(path: &str) -> String {
    if path.starts_with('/') {
        normpath(path)
    } else {
        normpath(&join(&cwd(), path))
    }
}

/// os.path.dirname.
pub fn dirname(path: &str) -> String {
    let head = &path[..path.rfind('/').map_or(0, |i| i + 1)];
    if !head.is_empty() && head.bytes().any(|b| b != b'/') {
        head.trim_end_matches('/').to_string()
    } else {
        head.to_string()
    }
}

/// os.path.basename.
pub fn basename(path: &str) -> String {
    path[path.rfind('/').map_or(0, |i| i + 1)..].to_string()
}

/// os.path.split.
fn split(path: &str) -> (String, String) {
    (dirname(path), basename(path))
}

fn is_link(path: &str) -> bool {
    std::fs::symlink_metadata(path).is_ok_and(|m| m.file_type().is_symlink())
}

/// os.path.isfile (symlinks followed).
pub fn is_file(path: &str) -> bool {
    std::fs::metadata(path).is_ok_and(|m| m.is_file())
}

/// os.path.isdir (symlinks followed).
pub fn is_dir(path: &str) -> bool {
    std::fs::metadata(path).is_ok_and(|m| m.is_dir())
}

/// os.path.realpath (not strict): symlinks resolved one link at a time, as
/// far as the path exists; the rest kept as written; a loop left unresolved.
pub fn realpath(path: &str) -> String {
    let mut seen = std::collections::HashMap::new();
    let (resolved, _) = join_real("", path, &mut seen);
    abspath(&resolved)
}

fn join_real(
    path: &str,
    rest: &str,
    seen: &mut std::collections::HashMap<String, Option<String>>,
) -> (String, bool) {
    let mut path = path.to_string();
    let mut rest = rest.to_string();
    if rest.starts_with('/') {
        rest.remove(0);
        path = "/".to_string();
    }
    while !rest.is_empty() {
        let (name, tail) = match rest.find('/') {
            Some(i) => (rest[..i].to_string(), rest[i + 1..].to_string()),
            None => (rest.clone(), String::new()),
        };
        rest = tail;
        if name.is_empty() || name == "." {
            continue;
        }
        if name == ".." {
            if path.is_empty() {
                path = "..".to_string();
            } else {
                let (head, last) = split(&path);
                path = if last == ".." {
                    join_all(&[&head, "..", ".."])
                } else {
                    head
                };
            }
            continue;
        }
        let newpath = join(&path, &name);
        if !is_link(&newpath) {
            path = newpath;
            continue;
        }
        if let Some(known) = seen.get(&newpath) {
            match known {
                Some(p) => {
                    path = p.clone();
                    continue;
                }
                None => return (join(&newpath, &rest), false), // a loop
            }
        }
        seen.insert(newpath.clone(), None);
        let target = std::fs::read_link(&newpath)
            .map(|t| t.to_string_lossy().into_owned())
            .unwrap_or_default();
        let (p, ok) = join_real(&path, &target, seen);
        path = p;
        if !ok {
            return (join(&path, &rest), false);
        }
        seen.insert(newpath, Some(path.clone()));
    }
    (path, true)
}

/// os.path.expanduser: "~" and "~/..." from $HOME (else the password
/// database), "~NAME/..." from NAME's entry; anything else as it is.
/// os.path.relpath(path, start) for two absolute paths (posixpath's: the
/// common leading components, then ".." for each of start's that's left).
pub fn relpath(path: &str, start: &str) -> String {
    let parts = |p: &str| -> Vec<String> {
        abspath(p)
            .split('/')
            .filter(|x| !x.is_empty())
            .map(str::to_string)
            .collect()
    };
    let (path, start) = (parts(path), parts(start));
    let common = path.iter().zip(&start).take_while(|(a, b)| a == b).count();
    let mut rel: Vec<&str> = vec![".."; start.len() - common];
    rel.extend(path[common..].iter().map(String::as_str));
    if rel.is_empty() {
        ".".to_string()
    } else {
        rel.join("/")
    }
}

pub fn expanduser(path: &str) -> String {
    if !path.starts_with('~') {
        return path.to_string();
    }
    let end = path[1..].find('/').map_or(path.len(), |i| i + 1);
    let home = if end == 1 {
        home()
    } else {
        let Ok(name) = std::ffi::CString::new(&path[1..end]) else {
            return path.to_string();
        };
        // SAFETY: getpwnam returns null or a pointer into static storage,
        // read at once.
        unsafe {
            let pw = libc::getpwnam(name.as_ptr());
            if pw.is_null() || (*pw).pw_dir.is_null() {
                return path.to_string();
            }
            CStr::from_ptr((*pw).pw_dir).to_string_lossy().into_owned()
        }
    };
    let joined = format!("{}{}", home.trim_end_matches('/'), &path[end..]);
    if joined.is_empty() {
        "/".to_string()
    } else {
        joined
    }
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

/// shutil.which(name) for a bare name: the first PATH entry (the system's
/// default when PATH is unset; none when it is empty) holding an executable
/// file of that name. An empty entry is the current directory, and the
/// answer then is the bare name, as Python's is.
pub fn which(name: &str) -> Option<String> {
    let path = var("PATH").unwrap_or_else(|| "/usr/bin:/bin:/usr/sbin:/sbin".to_string());
    if path.is_empty() {
        return None;
    }
    let mut seen = Vec::new();
    for dir in path.split(':') {
        if seen.contains(&dir) {
            continue;
        }
        seen.push(dir);
        let candidate = join(dir, name);
        if is_executable(&candidate) && !is_dir(&candidate) {
            return Some(candidate);
        }
    }
    None
}

/// os.access(path, os.X_OK).
pub fn is_executable(path: &str) -> bool {
    let Ok(c) = std::ffi::CString::new(path) else {
        return false;
    };
    // SAFETY: c is a valid NUL-terminated string for the call's duration.
    unsafe { libc::access(c.as_ptr(), libc::X_OK) == 0 }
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

    /// The shared fixture: posixpath's answers.
    #[test]
    fn posixpath_fixture() {
        let path = concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../tests/fixtures/pure/posixpath.json"
        );
        let v: serde_json::Value =
            serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
        for case in v["cases"].as_array().unwrap() {
            let (f, arg) = (
                case["args"][0].as_str().unwrap(),
                case["args"][1].as_str().unwrap(),
            );
            let got = match f {
                "normpath" => normpath(arg),
                "dirname" => dirname(arg),
                "basename" => basename(arg),
                _ => panic!("{}", f),
            };
            assert_eq!(got, case["want"].as_str().unwrap(), "{}", case["name"]);
        }
    }

    #[test]
    fn realpath_resolves_link_by_link() {
        let base = realpath(
            &std::env::temp_dir()
                .join(format!("rex-crew-paths-{}", std::process::id()))
                .to_string_lossy(),
        );
        let _ = std::fs::remove_dir_all(&base);
        std::fs::create_dir_all(join(&base, "real/sub")).unwrap();
        std::os::unix::fs::symlink(join(&base, "real"), join(&base, "link")).unwrap();
        std::os::unix::fs::symlink("../real/sub", join(&base, "real/rel")).unwrap();
        std::os::unix::fs::symlink("loop", join(&base, "loop")).unwrap();
        assert_eq!(realpath(&join(&base, "link/sub")), join(&base, "real/sub"));
        assert_eq!(
            realpath(&join(&base, "link/rel/x/../y")),
            join(&base, "real/sub/y")
        );
        assert_eq!(
            realpath(&join(&base, "link/missing/z")),
            join(&base, "real/missing/z")
        );
        assert_eq!(realpath(&join(&base, "loop/a")), join(&base, "loop/a"));
        std::fs::remove_dir_all(&base).unwrap();
    }

    #[test]
    fn expands_the_home() {
        let home = home();
        assert_eq!(
            expanduser("~"),
            if home.trim_end_matches('/').is_empty() {
                "/".to_string()
            } else {
                home.trim_end_matches('/').to_string()
            }
        );
        assert_eq!(expanduser("x/~"), "x/~");
        assert_eq!(expanduser("~nosuchuser-rexcrew/x"), "~nosuchuser-rexcrew/x");
        assert!(expanduser("~root/x").ends_with("/x"));
    }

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
