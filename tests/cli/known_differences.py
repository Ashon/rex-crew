"""Where the Python build differs from the native one, on purpose.

The Python is frozen (2026-12-15): the native build defines the behaviour.
Where the Python crashes or differs on an edge case (input changed by hand,
bytes that aren't UTF-8), the difference is listed here instead of fixed in
the Python. Each key names the command it is about and says why in one line.

- A CLI test marked @python_differs(KEY) (cli/harness.py) runs only where
  that command runs natively; elsewhere it is skipped with the why. A case
  inside a test checks `if self.python_differs(KEY): continue`.
- A parity step run with known=KEY (tests/parity.py) may differ, and so may
  everything after it in that scenario (a traceback leaves other files).

A key the list doesn't have is an error where it is used. Phase 8 deletes the
Python, and this list with it.
"""

PYTHON_KNOWN_DIFFERENCES = {
    "statusline-base-output-not-utf8": (
        "statusline",
        "the user's own status line command printing bytes that aren't UTF-8: native shows "
        "U+FFFD; Python's background refresh dies (UnicodeDecodeError) and never writes "
        "its cache"),
    "statusline-stdin-not-utf8": (
        "statusline",
        "stdin that isn't UTF-8 is no input, and the refresh still starts; Python reads the "
        "bad bytes as surrogates that its .in write refuses, so no refresh starts"),
    "statusline-transcript-not-str": (
        "statusline",
        "a transcript_path that isn't a string is none; Python's os.path.getsize() takes "
        "an int as a file descriptor, and a list drops the user's lines"),
    "recrew-plan-not-utf8": (
        "recrew",
        "a plan that isn't UTF-8 (a --plan FILE or stdin) is \"the plan isn't valid UTF-8\"; "
        "Python reads a file with the locale's encoding (a UnicodeDecodeError traceback) and "
        "lets stdin's bytes through to the name check"),
    "recrew-member-name-not-str": (
        "recrew",
        "a member whose \"name\" isn't a string (or that isn't an object) is refused in one "
        "line; Python's NAME_RE.match() is a TypeError traceback"),
    "recrew-role-not-str": (
        "recrew",
        "a role that isn't a string is refused; Python writes it to crew.json as it came"),
    "recrew-args-shell-words": (
        "recrew",
        "changed args are shown as shell words (--model haiku), and args in crew.json that "
        "aren't strings as JSON; Python prints the Python list repr"),
    "recrew-effort-note-no-effort-agent": (
        "recrew",
        "the \"runs at effort max, the costliest\" note isn't given for a member whose "
        "agent takes no effort (OpenCode, a plain shell); Python gives it for every member"),
    "install-rex-init-not-utf8": (
        "install-rex",
        "an init.lua that isn't UTF-8 is \"INIT isn't valid UTF-8; nothing was changed\" "
        "(also with --uninstall); Python reads it with the locale's encoding: a "
        "UnicodeDecodeError traceback"),
    "install-rex-crlf-kept": (
        "install-rex",
        "the user's own lines in init.lua stay byte for byte (\\r\\n, a lone \\r), also when "
        "removed or put back; Python reads in text mode and writes them back with \\n"),
    "install-rex-test-rex-candidates": (
        "install-rex",
        "the test hook REX_CREW_TEST_REX_CANDIDATES (where find_rex() looks once REX_BIN "
        "and PATH found nothing) is native only: the frozen Python would find the real Rex, "
        "so its no-rex tests can't run"),
    "overview-mailbox-unreadable": (
        "overview",
        "a mailbox that can't be read (a folder in its place) is no mail; Python's "
        "OSError traceback leaves out every crew"),
}


def entry(key):
    """(command, why) for key; a key the list doesn't have is a KeyError."""
    try:
        return PYTHON_KNOWN_DIFFERENCES[key]
    except KeyError:
        raise KeyError("%r isn't in tests/cli/known_differences.py" % (key,)) from None
