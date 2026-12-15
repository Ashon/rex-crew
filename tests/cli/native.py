"""The native build for the tests: this checkout's libexec/rex-crew-native
(built by rust/install-native), or REX_CREW_TEST_NATIVE_BIN, and a staged
copy of a build with what bin/rex-crew runs beside it (docs/design/
rust-port.md 6.1): ../libexec/rex-crew-native, ../libexec/rex-crew.py (the
frozen Python, for REX_CREW_IMPL=python) and ../rex.
"""

import os
import shutil

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def native_bin():
    return os.path.abspath(os.environ.get("REX_CREW_TEST_NATIVE_BIN") or
                           os.path.join(REPO, "libexec", "rex-crew-native"))


def stage(build, dest):
    """dest/bin/rex-crew: a copy of build, with this checkout's native binary
    and the build's ../libexec/rex-crew.py and ../rex beside it, as a
    package has them. Each file goes by rename. Returns the stub's path."""
    native = native_bin()
    if not os.access(native, os.X_OK):
        raise SystemExit("no native build at %s: run rust/install-native" % native)
    if native == os.path.join(REPO, "libexec", "rex-crew-native") and stale(native):
        raise SystemExit("%s: run rust/install-native" % stale(native))
    stub = os.path.join(dest, "bin", "rex-crew")
    here = os.path.dirname(os.path.dirname(os.path.abspath(build)))
    body = os.path.join(here, "libexec", "rex-crew.py")
    copies = [(build, stub), (native, os.path.join(dest, "libexec", "rex-crew-native"))]
    if os.path.exists(body):
        copies.append((body, os.path.join(dest, "libexec", "rex-crew.py")))
    for src, dst in copies:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst + ".tmp")
        os.replace(dst + ".tmp", dst)
    rex = os.path.join(here, "rex")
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
