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
