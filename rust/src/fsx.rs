//! Files as bin/rex-crew reads and writes them: JSON read leniently
//! (a missing or unreadable file is "none"), JSON written whole to
//! PATH.tmp.PID and renamed into place.

use std::fs;
use std::io::ErrorKind;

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
    serde_json::from_str(&text).map(Some).map_err(|e| NotJson {
        path: path.to_string(),
        why: e.to_string(),
    })
}

/// write_json(path, data): the parent made, the pretty shape plus "\n"
/// written to PATH.tmp.PID, then renamed over PATH.
pub fn write_json(path: &str, value: &Value) -> std::io::Result<()> {
    if let Some(parent) = std::path::Path::new(path).parent() {
        if !parent.as_os_str().is_empty() {
            match fs::create_dir_all(parent) {
                Err(e) if e.kind() != ErrorKind::AlreadyExists => return Err(e),
                _ => {}
            }
        }
    }
    let tmp = format!("{}.tmp.{}", path, std::process::id());
    fs::write(&tmp, jsonfmt::file_text(value))?;
    fs::rename(&tmp, path)
}

#[cfg(test)]
mod tests {
    use super::*;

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
