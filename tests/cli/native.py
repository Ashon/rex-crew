"""Testing the native build through the real dispatch: a staged copy of a
build whose REX_CREW_PORTED line names the commands under test, beside a copy
of libexec/rex-crew-native and the rex/ folder. The stub then sends exactly
those commands to the native side, through both entry paths (the sh prelude
and `python3 bin/rex-crew`), and runs everything else in Python, as a
release with that list would. The stub's own behaviour is unchanged.

    REX_CREW_TEST_NATIVE="version" python3 tests/run.py      # the CLI suite
    python3 tests/parity.py --b-native "version"             # parity vs Python

The native binary is this checkout's libexec/rex-crew-native (built by
rust/install-native), or REX_CREW_TEST_NATIVE_BIN.
"""

import os
import re
import shutil

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PORTED_RE = re.compile(r'^REX_CREW_PORTED="[^"]*"$', re.M)


def native_bin():
    return os.path.abspath(os.environ.get("REX_CREW_TEST_NATIVE_BIN") or
                           os.path.join(REPO, "libexec", "rex-crew-native"))


def ported_line(text):
    """The stub's REX_CREW_PORTED value, as a list."""
    m = PORTED_RE.search(text)
    return m.group(0).split('"')[1].split() if m else None


def stage(build, ported, dest):
    """dest/bin/rex-crew: build with REX_CREW_PORTED set to ported (a list),
    dest/libexec/rex-crew-native and dest/rex copied. Returns the stub's path."""
    native = native_bin()
    if not os.access(native, os.X_OK):
        raise SystemExit("no native build at %s: run rust/install-native" % native)
    if native == os.path.join(REPO, "libexec", "rex-crew-native") and stale(native):
        raise SystemExit("%s: run rust/install-native" % stale(native))
    with open(build) as f:
        text = f.read()
    if ported_line(text) is None:
        raise SystemExit("%s has no REX_CREW_PORTED line" % build)
    for word in ported:
        if not re.match(r"^[a-z-]+$", word):
            raise SystemExit("not a command name: %r" % word)
    text = PORTED_RE.sub('REX_CREW_PORTED="%s"' % " ".join(ported), text, count=1)
    stub = os.path.join(dest, "bin", "rex-crew")
    os.makedirs(os.path.dirname(stub), exist_ok=True)
    os.makedirs(os.path.join(dest, "libexec"), exist_ok=True)
    with open(stub + ".tmp", "w") as f:
        f.write(text)
    os.chmod(stub + ".tmp", 0o755)
    os.replace(stub + ".tmp", stub)
    shutil.copy2(native, os.path.join(dest, "libexec", "rex-crew-native.tmp"))
    os.replace(os.path.join(dest, "libexec", "rex-crew-native.tmp"),
               os.path.join(dest, "libexec", "rex-crew-native"))
    rex = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(build))), "rex")
    if os.path.isdir(rex) and not os.path.isdir(os.path.join(dest, "rex")):
        shutil.copytree(rex, os.path.join(dest, "rex"))
    return stub


def stale(binary):
    """Why binary can't stand for this checkout's Rust (None when it can):
    missing, or older than a file it is built from. Only for the checkout's
    own build: an installed one (REX_CREW_TEST_BIN elsewhere) isn't checked."""
    if not os.access(binary, os.X_OK):
        return "there is no native build at %s" % binary
    built = os.path.getmtime(binary)
    rust = os.path.join(REPO, "rust")
    sources = [os.path.join(REPO, "bin", "rex-crew"), os.path.join(rust, "build.rs"),
               os.path.join(rust, "Cargo.toml"), os.path.join(rust, "Cargo.lock")]
    for folder, _, names in os.walk(os.path.join(rust, "src")):
        sources += [os.path.join(folder, n) for n in names if n.endswith(".rs")]
    newer = [p for p in sources if os.path.exists(p) and os.path.getmtime(p) > built]
    if newer:
        return "%s is older than %s" % (binary, os.path.relpath(newer[0], REPO))
    return None
