//! Output, in one place. A reader that goes away (`rex-crew ... | head`, a
//! status line its host stopped reading) ends the process the way it ends
//! most Unix tools: SIGPIPE's default action, exit by signal (141 in a
//! shell), with nothing printed. Rust ignores SIGPIPE and would panic on the
//! write instead; Python exits 120 with "Exception ignored ... BrokenPipeError".
//! A stdout that isn't open at all (>&-) is ignored, as Rust's std does.

use std::io::{self, Write};
use std::process;

/// Restore SIGPIPE's default action: call first thing in main().
pub fn init() {
    // SAFETY: setting a signal's disposition to SIG_DFL has no preconditions.
    unsafe {
        libc::signal(libc::SIGPIPE, libc::SIG_DFL);
    }
}

fn write(mut w: impl Write, text: &str) {
    if let Err(e) = w.write_all(text.as_bytes()).and_then(|_| w.flush()) {
        if e.raw_os_error() == Some(libc::EBADF) {
            return; // no stdout/stderr at all
        }
        // EPIPE can't get here (SIGPIPE ends the process first); anything
        // else (a full disk) is a failure, without a panic message.
        process::exit(1);
    }
}

/// Write text to stdout as is (add the "\n" yourself).
pub fn print(text: &str) {
    write(io::stdout().lock(), text);
}

/// Write text to stderr as is.
pub fn eprint(text: &str) {
    write(io::stderr().lock(), text);
}

/// Exit with code, stdout flushed.
pub fn exit(code: i32) -> ! {
    let _ = io::stdout().flush();
    process::exit(code)
}
