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
        "a member that isn't an object, or whose \"name\" is missing or isn't a string, is "
        "refused in one line; Python refuses a missing or empty one as \"bad member name "
        "None\" and gives a TypeError traceback (NAME_RE.match()) for any other non-string"),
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
    "update-git-not-utf8": (
        "update",
        "git output that isn't UTF-8 (a commit message, a branch name): native shows U+FFFD; "
        "Python reads it as strict UTF-8, a UnicodeDecodeError traceback"),
    "update-brew-answer": (
        "update",
        "a `brew outdated --json=v2` answer whose formulae isn't a list of objects: native "
        "refuses the update (\"`brew outdated rex-crew`'s answer isn't understood\"); Python "
        "crashes with an AttributeError traceback"),
    "update-brew-action-build": (
        "update",
        "from a Rex action (--reload-later, crew_update), a Homebrew install with a newer "
        "version isn't upgraded: native fails with \"the new version builds from source ...; "
        "run `rex-crew update` in a terminal on that Mac\", since the formula compiles and brew "
        "killed at the action's deadline leaves no rex-crew on PATH; Python runs `brew upgrade`"),
    "install-rex-crlf-kept": (
        "install-rex",
        "the user's own lines in init.lua stay byte for byte (\\r\\n, a lone \\r), also when "
        "removed or put back; Python reads in text mode and writes them back with \\n"),
    "install-rex-python-line": (
        "install-rex",
        "the setup{} line names no python (the native build needs none, phase 8), and one "
        "an older version wrote is dropped; Python writes the interpreter that runs it"),
    "install-rex-test-rex-candidates": (
        "install-rex",
        "the test hook REX_CREW_TEST_REX_CANDIDATES (where find_rex() looks once REX_BIN "
        "and PATH found nothing) is native only: the frozen Python would find the real Rex, "
        "so its no-rex tests can't run"),
    "overview-mailbox-unreadable": (
        "overview",
        "a mailbox that can't be read (a folder in its place) is no mail; Python's "
        "OSError traceback leaves out every crew"),
    "projects-host-not-utf8": (
        "projects",
        "a --host that isn't valid UTF-8 is refused in one line, as open's is; Python asks "
        "rex for it and skips it as unreachable"),
    "status-recrew-pending-shape": (
        "status",
        "a \"recrew_pending\" in the state that isn't an object, or an entry of it that "
        "isn't one, is left out; Python's member_rows gives a TypeError"),
    "status-session-not-text": (
        "status",
        "a \"session\" in the state that is a list or an object is nobody's session; "
        "Python's look-up of a Codex member's session gives a TypeError (unhashable)"),
    "status-started-at-not-text": (
        "status",
        "a \"started_at\" that isn't text is no time; Python's strptime gives a TypeError"),
    "status-pending-without-to": (
        "status",
        "a pending log entry without \"to\" is counted for nobody; Python gives a KeyError"),
    "status-preset-flags-shape": (
        "status",
        "a preset's \"effort_flags\" or \"model_flags\" that isn't a list of strings is "
        "the strings of a list, else none; Python gives a TypeError or reads a string's "
        "letters as flags"),
    "status-leader-cwd-not-text": (
        "status",
        "the leader's \"cwd\" that isn't text is none when Claude Code's own effort or "
        "model is looked up; Python's expanduser gives a TypeError"),
    "status-rollout-shape": (
        "status",
        "a Codex rollout whose first line isn't what Codex writes (not an object, a "
        "payload, id or cwd of another type) isn't the pane's session, and the line is the "
        "bytes up to the first newline; Python gives an AttributeError or TypeError, and "
        "reads text, so other bytes in the first 8 KiB hide the file"),
    "status-codex-equal-timestamps": (
        "status",
        "Codex rollouts with equal timestamps go by path; Python takes them in the order "
        "of a set, which changes from run to run"),
    "status-codex-home-brackets": (
        "status",
        "a CODEX_HOME with [ or * in its name finds its rollouts; Python's glob takes the "
        "name for a pattern and finds none"),
    "status-ps-not-utf8": (
        "status",
        "a command line from ps that isn't UTF-8 has U+FFFD for those bytes; Python reads "
        "no command line, so no launch record"),
    "restart-preset-format-spec": (
        "restart",
        "a preset argument with more than a name in braces ({name!r}, {name:>8}, "
        "{name[0]}, {name.x}) is left as written; Python formats the first three as "
        "str.format does and gives an AttributeError on the last"),
    "up-layout-shape": (
        "up",
        "a \"layout\" in crew.json that is true but no object gives the default leader "
        "ratio; Python's leader_ratio gives an AttributeError"),
    "up-preset-env-not-text": (
        "up",
        "a preset's \"env\" value that isn't a string is left out of the pane's "
        "environment; Python's fill gives an AttributeError"),
    "up-statusline-shape": (
        "up",
        "a \"statusLine\" in .claude/settings.local.json that is true but no object is "
        "the user's own and kept; Python gives an AttributeError"),
    "relay-outbox-shape": (
        "relay",
        "an outbox file whose JSON isn't an object, or whose \"text\" isn't a string, is "
        "logged as rejected and removed; Python's relay dies on it every tick"),
    "relay-recrew-pending-shape": (
        "relay",
        "a \"recrew_pending\" in the state that isn't an object, or an entry of it that "
        "isn't one, is dropped as the state is read; Python's relay dies on it every tick"),
}


def entry(key):
    """(command, why) for key; a key the list doesn't have is a KeyError."""
    try:
        return PYTHON_KNOWN_DIFFERENCES[key]
    except KeyError:
        raise KeyError("%r isn't in tests/cli/known_differences.py" % (key,)) from None
