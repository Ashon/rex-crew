//! Output, in one place. A reader that goes away (`rex-crew ... | head`, a
//! status line its host stopped reading) ends the process the way it ends
//! most Unix tools: by SIGPIPE (141 in a shell), with nothing printed. Rust
//! ignores SIGPIPE and would panic on the write instead; Python exits 120
//! with "Exception ignored ... BrokenPipeError".
//!
//! SIGPIPE stays ignored for everything else: a write to a child's stdin or
//! a socket whose reader is gone is an EPIPE error to handle, as in Python
//! (proc.rs). Only stdout raises the signal, here, when its write fails so.
//! A stdout that isn't open at all (>&-) is ignored, as Rust's std does; so
//! is a closed stderr.

use std::io::{self, Write};
use std::process;

/// Die of SIGPIPE: its default action restored, then raised.
fn die_of_sigpipe() -> ! {
    // SAFETY: restoring a signal's default action and raising it have no
    // preconditions.
    unsafe {
        libc::signal(libc::SIGPIPE, libc::SIG_DFL);
        libc::raise(libc::SIGPIPE);
    }
    process::exit(141) // not reached
}

fn write(mut w: impl Write, text: &str, stdout: bool) {
    if let Err(e) = w.write_all(text.as_bytes()).and_then(|_| w.flush()) {
        match e.raw_os_error() {
            Some(libc::EBADF) => {} // no stdout/stderr at all
            Some(libc::EPIPE) if stdout => die_of_sigpipe(),
            Some(libc::EPIPE) => {} // stderr's reader is gone
            _ => process::exit(1),  // a full disk: no panic message
        }
    }
}

/// Write text to stdout as is (add the "\n" yourself).
pub fn print(text: &str) {
    write(io::stdout().lock(), text, true);
}

/// Write text to stderr as is.
pub fn eprint(text: &str) {
    write(io::stderr().lock(), text, false);
}

/// Exit with code, stdout flushed.
pub fn exit(code: i32) -> ! {
    let _ = io::stdout().flush();
    process::exit(code)
}
