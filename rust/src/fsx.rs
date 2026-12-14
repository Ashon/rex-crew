//! Files as bin/rex-crew reads and writes them: JSON read leniently
//! (a missing or unreadable file is "none"), JSON written whole to
//! PATH.tmp.PID and renamed into place.

use std::fs;

use serde_json::Value;

use crate::jsonfmt;

/// An OS error's words as Python's `e.strerror` has them ("No such file or
/// directory"): Rust's Display adds " (os error 2)", which no message of
/// rex-crew's has.
pub fn strerror(e: &std::io::Error) -> String {
    let Some(code) = e.raw_os_error() else {
        return e.to_string();
    };
    let mut buf = [0 as libc::c_char; 256];
    // SAFETY: strerror_r (thread-safe, unlike strerror) writes a
    // NUL-terminated message of at most buf.len() bytes into buf.
    let ok = unsafe { libc::strerror_r(code, buf.as_mut_ptr(), buf.len()) } == 0;
    if !ok {
        return e.to_string();
    }
    // SAFETY: on success buf holds a NUL-terminated string.
    unsafe { std::ffi::CStr::from_ptr(buf.as_ptr()) }
        .to_string_lossy()
        .into_owned()
}

/// Why a JSON file couldn't be used: the Python's CrewError text.
#[derive(Debug, PartialEq)]
pub struct NotJson {
    pub path: String,
    pub why: String,
}

impl std::fmt::Display for NotJson {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        // Python adds json's own words after the colon ("Expecting value:
        // line 1 column 1 (char 0)"); the native side gives serde's.
        write!(f, "{} is not valid JSON: {}", self.path, self.why)
    }
}

/// read_json(path): Ok(None) when the file is missing or can't be read
/// (inside an agent's sandbox), Err when it isn't JSON.
pub fn read_json(path: &str) -> Result<Option<Value>, NotJson> {
    let bytes = match fs::read(path) {
        Ok(b) => b,
        Err(_) => return Ok(None),
    };
    let text = String::from_utf8(bytes).map_err(|e| NotJson {
        path: path.to_string(),
        why: e.to_string(),
    })?;
    crate::jsonfmt::loads(&text)
        .map(Some)
        .map_err(|why| NotJson {
            path: path.to_string(),
            why,
        })
}

/// An OS error about one file, as the Python's main() prints it:
/// "PATH: STRERROR".
#[derive(Debug)]
pub struct FsError {
    pub path: String,
    pub err: std::io::Error,
}

impl std::fmt::Display for FsError {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        write!(f, "{}: {}", self.path, strerror(&self.err))
    }
}

/// os.makedirs(path, exist_ok=True): the missing parents first, then path;
/// an existing folder is fine, anything else there is mkdir's own error
/// (EEXIST for a file, where Rust's create_dir_all says EINVAL).
pub fn makedirs(path: &std::path::Path) -> std::io::Result<()> {
    if let Some(parent) = path.parent() {
        if !parent.as_os_str().is_empty() && !parent.exists() {
            match makedirs(parent) {
                Err(e) if e.kind() != std::io::ErrorKind::AlreadyExists => return Err(e),
                _ => {}
            }
        }
    }
    match fs::create_dir(path) {
        Err(_) if path.is_dir() => Ok(()),
        other => other,
    }
}

/// os.makedirs(path, exist_ok=True) where the Python lets the OSError
/// through: it names the folder mkdir failed on (OSError.filename), which
/// may be one above path.
pub fn makedirs_named(path: &str) -> Result<(), FsError> {
    let at = std::path::Path::new(path);
    if let Some(parent) = at.parent().and_then(|p| p.to_str()) {
        if !parent.is_empty() && !std::path::Path::new(parent).exists() {
            match makedirs_named(parent) {
                Err(e) if e.err.kind() != std::io::ErrorKind::AlreadyExists => return Err(e),
                _ => {}
            }
        }
    }
    match fs::create_dir(at) {
        Err(err) if !at.is_dir() => Err(FsError {
            path: path.to_string(),
            err,
        }),
        _ => Ok(()),
    }
}

/// write_json(path, data): the parent made, the pretty shape plus "\n"
/// written to PATH.tmp.PID, then renamed over PATH. When that fails, the
/// temp file is removed and the error names PATH itself. A file where its
/// folder goes is "Not a directory" (makedirs says "File exists", of a path
/// the line doesn't name).
pub fn write_json(path: &str, value: &Value) -> Result<(), FsError> {
    let named = |err| FsError {
        path: path.to_string(),
        err,
    };
    if let Some(parent) = std::path::Path::new(path).parent() {
        if !parent.as_os_str().is_empty() {
            makedirs(parent).map_err(|e| {
                named(if e.kind() == std::io::ErrorKind::AlreadyExists {
                    std::io::Error::from_raw_os_error(libc::ENOTDIR)
                } else {
                    e
                })
            })?;
        }
    }
    let tmp = format!("{}.tmp.{}", path, std::process::id());
    let written = fs::write(&tmp, jsonfmt::file_text(value)).and_then(|()| fs::rename(&tmp, path));
    if let Err(e) = written {
        let _ = fs::remove_file(&tmp);
        return Err(named(e));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn write_json_failures_name_the_file_and_leave_no_tmp() {
        let base = std::env::temp_dir().join(format!("rex-crew-fsx-fail-{}", std::process::id()));
        let base = base.to_string_lossy().into_owned();
        let _ = fs::remove_dir_all(&base);
        fs::create_dir_all(format!("{}/dir.json", base)).unwrap();
        fs::write(format!("{}/file", base), "x").unwrap();
        let v = serde_json::json!({"a": 1});
        // The target is a folder: the rename fails, the tmp goes.
        let target = format!("{}/dir.json", base);
        let e = write_json(&target, &v).unwrap_err();
        assert_eq!(e.path, target);
        assert!(!std::path::Path::new(&format!("{}.tmp.{}", target, std::process::id())).exists());
        // Its folder is a file: makedirs says EEXIST, write_json ENOTDIR of the target.
        let target = format!("{}/file/x.json", base);
        let e = write_json(&target, &v).unwrap_err();
        assert_eq!(e.to_string(), format!("{}: Not a directory", target));
        let e = makedirs(std::path::Path::new(&format!("{}/file", base))).unwrap_err();
        assert_eq!(e.kind(), std::io::ErrorKind::AlreadyExists);
        // A folder to make under a file: ENOTDIR, as os.makedirs says.
        let target = format!("{}/file/sub/x.json", base);
        let e = write_json(&target, &v).unwrap_err();
        assert_eq!(e.to_string(), format!("{}: Not a directory", target));
        write_json(&format!("{}/new/ok.json", base), &v).unwrap();
        assert_eq!(
            fs::read_to_string(format!("{}/new/ok.json", base)).unwrap(),
            "{\n  \"a\": 1\n}\n"
        );
        fs::remove_dir_all(&base).unwrap();
    }

    #[test]
    fn strerror_words() {
        let e = fs::read("/nonexistent/x").unwrap_err();
        assert_eq!(strerror(&e), "No such file or directory");
        assert_eq!(
            strerror(&std::io::Error::from_raw_os_error(libc::EACCES)),
            "Permission denied"
        );
    }

    #[test]
    fn round_trip() {
        let dir = std::env::temp_dir().join(format!("rex-crew-fsx-{}", std::process::id()));
        let path = dir.join("a/b.json").to_string_lossy().into_owned();
        assert_eq!(read_json(&path), Ok(None));
        let v: Value = serde_json::from_str(r#"{"z": 1, "a": [1.0, "é"], "e": {}}"#).unwrap();
        write_json(&path, &v).unwrap();
        assert_eq!(
            fs::read_to_string(&path).unwrap(),
            "{\n  \"z\": 1,\n  \"a\": [\n    1.0,\n    \"é\"\n  ],\n  \"e\": {}\n}\n"
        );
        assert_eq!(read_json(&path), Ok(Some(v)));
        fs::write(&path, "{nope").unwrap();
        assert!(read_json(&path)
            .unwrap_err()
            .to_string()
            .starts_with(&format!("{} is not valid JSON: ", path)));
        fs::remove_dir_all(dir).unwrap();
    }
}
