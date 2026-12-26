//! Running a program as subprocess.run(capture_output=True, input=...,
//! timeout=...) does: its stdin is the input (inherited when there's none),
//! its output collected, and at the deadline it is killed. The deadline
//! covers reading the output too, as communicate() does: a child that exits
//! while something it started in the background still holds its stdout
//! times out at the deadline, not when that ends. A child that exits
//! without reading its input is no error: writing to it gets EPIPE (SIGPIPE
//! stays ignored in this process, out.rs), which is dropped, as Python's
//! communicate() drops BrokenPipeError.
//!
//! detach() starts one that outlives this process (a relay, a refresh).
//!
//! The only runner: every program the native side starts goes through it.

use std::collections::BTreeMap;
use std::ffi::OsString;
use std::fs::{File, OpenOptions};
use std::io::{Read, Write};
use std::os::unix::process::{CommandExt, ExitStatusExt};
use std::process::{Command, Stdio};
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant};

#[derive(Debug)]
pub struct Output {
    /// The exit code; None when a signal ended it.
    pub code: Option<i32>,
    /// The signal that ended it, if one did.
    pub signal: Option<i32>,
    pub stdout: Vec<u8>,
    pub stderr: Vec<u8>,
}

impl Output {
    /// subprocess's returncode: the exit code, or minus the signal's number.
    pub fn returncode(&self) -> i32 {
        self.code.unwrap_or_else(|| -self.signal.unwrap_or(0))
    }
}

#[derive(Debug)]
pub enum RunError {
    /// subprocess.TimeoutExpired: killed at the deadline.
    Timeout,
    /// OSError: it couldn't be started (no such file, not executable...).
    Os(std::io::Error),
}

/// What rex printed, as text (the Python's rex_text): UTF-8 whatever the
/// locale says, U+FFFD for each part that isn't (a pane's screen may hold
/// any bytes), and \r\n or a lone \r as \n, as subprocess's text mode reads
/// them. Every reader of rex's stdout or stderr goes through it.
pub fn text(bytes: &[u8]) -> String {
    String::from_utf8_lossy(bytes)
        .replace("\r\n", "\n")
        .replace('\r', "\n")
}

/// detach(argv, ...): subprocess.Popen(argv, stdin=DEVNULL, stdout=log,
/// stderr=log, cwd=cwd, env=env, close_fds=True, start_new_session=True)
/// for a process that outlives this one; never waited for. Std opens every
/// file close-on-exec, so the child gets only its three. An Err is the
/// OSError Popen raises (no such program, a cwd that's gone).
///
/// With REX_CREW_TEST_NO_DETACH=FILE nothing starts: a line
/// {"argv", "cwd"} goes to FILE. A FILE that can't be written ends the run.
pub fn detach(
    argv: &[String],
    cwd: Option<&str>,
    env: &BTreeMap<OsString, OsString>,
    log: &File,
) -> std::io::Result<()> {
    if let Some(path) = crate::paths::var_set("REX_CREW_TEST_NO_DETACH") {
        let mut record = serde_json::Map::new();
        record.insert("argv".into(), argv.iter().cloned().collect());
        record.insert("cwd".into(), cwd.map(str::to_string).into());
        let line = crate::jsonfmt::dumps(
            &serde_json::Value::Object(record),
            crate::jsonfmt::Shape::CompactAscii,
            false,
        );
        let written = OpenOptions::new()
            .create(true)
            .append(true)
            .open(&path)
            .and_then(|mut f| f.write_all(format!("{}\n", line).as_bytes()));
        if let Err(e) = written {
            crate::out::eprint(&format!(
                "rex-crew: test detach: {}: {}\n",
                path,
                crate::fsx::strerror(&e)
            ));
            crate::out::exit(1);
        }
        return Ok(());
    }
    let mut cmd = Command::new(&argv[0]);
    cmd.args(&argv[1..])
        .stdin(Stdio::null())
        .stdout(log.try_clone()?)
        .stderr(log.try_clone()?)
        .env_clear()
        .envs(env);
    if let Some(cwd) = cwd {
        cmd.current_dir(cwd);
    }
    // SAFETY: setsid() is async-signal-safe, and nothing else runs between
    // fork and exec.
    unsafe {
        cmd.pre_exec(|| {
            if libc::setsid() == -1 {
                return Err(std::io::Error::last_os_error());
            }
            Ok(())
        });
    }
    cmd.spawn().map(drop)
}

/// Read from to its end on a thread of its own; the result comes on the
/// channel (a thread left behind at a timeout ends with this process).
fn drain(mut from: impl Read + Send + 'static) -> mpsc::Receiver<Vec<u8>> {
    let (tx, rx) = mpsc::channel();
    thread::spawn(move || {
        let mut buf = Vec::new();
        let _ = from.read_to_end(&mut buf);
        let _ = tx.send(buf);
    });
    rx
}

/// What a drain thread read, if it reached the end before the deadline.
fn collect(rx: &mpsc::Receiver<Vec<u8>>, deadline: Instant) -> Option<Vec<u8>> {
    match rx.recv_timeout(deadline.saturating_duration_since(Instant::now())) {
        Ok(buf) => Some(buf),
        Err(mpsc::RecvTimeoutError::Disconnected) => Some(Vec::new()),
        Err(mpsc::RecvTimeoutError::Timeout) => None,
    }
}

/// Run cmd (its program, args, env and cwd already set) to the end or the
/// deadline.
pub fn run(cmd: Command, input: Option<&[u8]>, timeout: Duration) -> Result<Output, RunError> {
    run_with(cmd, input, timeout, true)
}

/// run() with stderr=subprocess.DEVNULL: stderr is empty in the Output, and
/// a process the command leaves behind holding its stderr doesn't keep the
/// run waiting.
pub fn run_stdout(
    cmd: Command,
    input: Option<&[u8]>,
    timeout: Duration,
) -> Result<Output, RunError> {
    run_with(cmd, input, timeout, false)
}

/// wait_exited(pid): block until the child pid has exited, leaving it
/// unreaped (waitid with WNOWAIT), retrying when a signal interrupts.
fn wait_exited(pid: libc::id_t) -> std::io::Result<()> {
    loop {
        // SAFETY: siginfo_t is plain data that waitid fills in.
        let mut info: libc::siginfo_t = unsafe { std::mem::zeroed() };
        // SAFETY: waitid on a pid; it only reads its arguments and writes info.
        let r = unsafe { libc::waitid(libc::P_PID, pid, &mut info, libc::WEXITED | libc::WNOWAIT) };
        if r == 0 {
            return Ok(());
        }
        let err = std::io::Error::last_os_error();
        if err.raw_os_error() != Some(libc::EINTR) {
            return Err(err);
        }
    }
}

/// poll_exited(child, deadline): whether the child exits by the deadline,
/// asked every 2 ms. try_wait reaps it, and Child keeps the status, so the
/// caller's wait() returns that status at once.
fn poll_exited(child: &mut std::process::Child, deadline: Instant) -> std::io::Result<bool> {
    loop {
        if child.try_wait()?.is_some() {
            return Ok(true);
        }
        if Instant::now() >= deadline {
            return Ok(false);
        }
        thread::sleep(Duration::from_millis(2));
    }
}

fn run_with(
    mut cmd: Command,
    input: Option<&[u8]>,
    timeout: Duration,
    stderr: bool,
) -> Result<Output, RunError> {
    cmd.stdin(if input.is_some() {
        Stdio::piped()
    } else {
        Stdio::inherit()
    })
    .stdout(Stdio::piped())
    .stderr(if stderr {
        Stdio::piped()
    } else {
        Stdio::null()
    });
    let mut child = cmd.spawn().map_err(RunError::Os)?;
    let feeder = match (child.stdin.take(), input) {
        (Some(mut stdin), Some(data)) => {
            let data = data.to_vec();
            Some(thread::spawn(move || {
                let _ = stdin.write_all(&data); // EPIPE: it didn't want it
            }))
        }
        _ => None,
    };
    let out = drain(child.stdout.take().expect("piped stdout"));
    let err = match child.stderr.take() {
        Some(pipe) => drain(pipe),
        None => {
            let (tx, rx) = mpsc::channel();
            let _ = tx.send(Vec::new());
            rx
        }
    };
    let deadline = Instant::now() + timeout;
    // The exit is awaited on a thread of its own, which the kernel wakes the
    // moment the child exits (a try_wait poll made every program rex-crew
    // starts pay up to a poll's latency). It only waits, with WNOWAIT: the
    // child stays unreaped, its pid held, until this thread reaps it below,
    // so a kill at the deadline can never reach another process.
    let pid = child.id() as libc::id_t;
    let (tx, rx) = mpsc::channel();
    thread::spawn(move || {
        let _ = tx.send(wait_exited(pid));
    });
    let exited = match rx.recv_timeout(deadline.saturating_duration_since(Instant::now())) {
        Ok(Ok(())) => true,
        Err(mpsc::RecvTimeoutError::Timeout) => false,
        // waitid failed (or the thread died): poll as before.
        Ok(Err(_)) | Err(mpsc::RecvTimeoutError::Disconnected) => {
            poll_exited(&mut child, deadline).map_err(RunError::Os)?
        }
    };
    if !exited {
        let _ = child.kill(); // SIGKILL, on a child not reaped yet
        let _ = child.wait();
        return Err(RunError::Timeout);
    }
    // It has exited: this reaps it at once.
    let status = child.wait().map_err(RunError::Os)?;
    // The child is gone, but whatever it started may still hold the pipes.
    let (Some(stdout), Some(stderr)) = (collect(&out, deadline), collect(&err, deadline)) else {
        return Err(RunError::Timeout); // kill() on an exited child does nothing
    };
    drop(feeder); // done or stuck on a full pipe nobody reads: not waited for
    Ok(Output {
        code: status.code(),
        signal: status.signal(),
        stdout,
        stderr,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The shared fixture: what bin/rex-crew's rex_text() gives.
    #[test]
    fn text_fixture() {
        let path = concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../tests/fixtures/pure/rex_text.json"
        );
        let fixture: serde_json::Value =
            serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
        let cases = fixture["cases"].as_array().unwrap();
        assert!(cases.len() >= 40);
        for case in cases {
            let hex = case["args"][0].as_str().unwrap();
            let bytes: Vec<u8> = (0..hex.len())
                .step_by(2)
                .map(|i| u8::from_str_radix(&hex[i..i + 2], 16).unwrap())
                .collect();
            assert_eq!(
                text(&bytes),
                case["want"].as_str().unwrap(),
                "{}",
                case["name"]
            );
        }
    }

    fn sh(script: &str) -> Command {
        let mut cmd = Command::new("/bin/sh");
        cmd.arg("-c").arg(script);
        cmd
    }

    #[test]
    fn output_and_codes() {
        let o = run(
            sh("printf out; printf err >&2; exit 3"),
            None,
            Duration::from_secs(10),
        )
        .unwrap();
        assert_eq!(
            (o.code, &o.stdout[..], &o.stderr[..]),
            (Some(3), &b"out"[..], &b"err"[..])
        );
        let o = run(sh("cat"), Some(b"fed"), Duration::from_secs(10)).unwrap();
        assert_eq!(o.stdout, b"fed");
    }

    #[test]
    fn a_child_that_never_reads_its_input() {
        // More than a pipe holds, to a child that exits first: EPIPE, dropped.
        let big = vec![b'x'; 1 << 20];
        let o = run(
            sh("echo base-statusline"),
            Some(&big),
            Duration::from_secs(10),
        )
        .unwrap();
        assert_eq!(
            (o.code, &o.stdout[..]),
            (Some(0), &b"base-statusline\n"[..])
        );
    }

    #[test]
    fn timeout_and_missing_program() {
        let started = Instant::now();
        assert!(matches!(
            run(sh("sleep 5"), None, Duration::from_millis(200)),
            Err(RunError::Timeout)
        ));
        assert!(started.elapsed() < Duration::from_secs(3));
        // The child exits, but a background job keeps its stdout open:
        // subprocess.run times out at the deadline, not when the job ends.
        let started = Instant::now();
        assert!(matches!(
            run(
                sh("sleep 5 & echo hi"),
                Some(b"x"),
                Duration::from_millis(300)
            ),
            Err(RunError::Timeout)
        ));
        assert!(started.elapsed() < Duration::from_secs(3));
        // The same job with its output sent elsewhere doesn't hold it up.
        let o = run(
            sh("sleep 5 >/dev/null 2>&1 & echo hi"),
            None,
            Duration::from_secs(3),
        )
        .unwrap();
        assert_eq!(o.stdout, b"hi\n");
        let missing = Command::new("/nonexistent/rex");
        assert!(matches!(
            run(missing, None, Duration::from_secs(1)),
            Err(RunError::Os(_))
        ));
    }

    #[test]
    fn signals_and_reaping() {
        // A child a signal ends: no code, the signal.
        let o = run(sh("kill -TERM $$"), None, Duration::from_secs(10)).unwrap();
        assert_eq!((o.code, o.signal), (None, Some(libc::SIGTERM)));
        // One killed at the deadline is reaped, not left a zombie (which
        // would still answer kill(pid, 0)).
        let dir = std::env::temp_dir().join(format!("proc-test-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let pidfile = dir.join("pid");
        let script = format!("echo $$ > '{}'; exec sleep 5", pidfile.display());
        assert!(matches!(
            run(sh(&script), None, Duration::from_millis(300)),
            Err(RunError::Timeout)
        ));
        let pid: libc::pid_t = std::fs::read_to_string(&pidfile)
            .unwrap()
            .trim()
            .parse()
            .unwrap();
        // SAFETY: signal 0 only asks whether the pid exists.
        assert_eq!(
            unsafe { libc::kill(pid, 0) },
            -1,
            "pid {} is still there",
            pid
        );
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn the_poll_it_falls_back_to() {
        let mut child = sh("exit 4").spawn().unwrap();
        let soon = Instant::now() + Duration::from_secs(10);
        assert!(poll_exited(&mut child, soon).unwrap());
        assert_eq!(child.wait().unwrap().code(), Some(4));
        let mut child = sh("sleep 5").spawn().unwrap();
        let now = Instant::now() + Duration::from_millis(50);
        assert!(!poll_exited(&mut child, now).unwrap());
        child.kill().unwrap();
        child.wait().unwrap();
    }
}
