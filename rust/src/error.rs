//! CrewError: a failure the Python reports as "rex-crew: TEXT" and exit 1.

use crate::fsx::{FsError, NotJson};

#[derive(Debug, PartialEq)]
pub struct CrewError(pub String);

pub type Result<T> = std::result::Result<T, CrewError>;

impl std::fmt::Display for CrewError {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}

impl From<NotJson> for CrewError {
    fn from(e: NotJson) -> Self {
        CrewError(e.to_string())
    }
}

/// An OS error about a file ends a command as the Python's main() ends it:
/// "rex-crew: PATH: STRERROR", exit 1.
impl From<FsError> for CrewError {
    fn from(e: FsError) -> Self {
        CrewError(e.to_string())
    }
}

/// CrewError from format!-style arguments.
#[macro_export]
macro_rules! crew_err {
    ($($arg:tt)*) => { $crate::error::CrewError(format!($($arg)*)) };
}
