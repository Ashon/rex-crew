"""install.sh in a temporary HOME, with stand-ins for claude and rex: a
checkout's install, Homebrew's pkgshare, a failed step, --uninstall and a moved
clone. Moved as is from tests/test_rex_crew.py when that file went (phase 8).

The native step (--native, the first default step, and --rex when the binary
is missing) runs on a staged copy of the checkout whose rust/install-native is
a fake: no test runs cargo or changes the checkout under test. The tests on
the checkout itself have no cargo on PATH (and a HOME without ~/.cargo), so
there the step keeps the build that is there."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from cli import native

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# What install-rex writes into init.lua, as bin/rex-crew writes it.
LUA_MARKER = "-- rex-crew: managed line"


def lua_quote(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


PKGSHARE = ("rex", "skills", ".claude-plugin", ".codex-plugin", ".agents", "rex-plugin.toml",
            "install.sh", "README.md")


def native_version(env):
    """What this checkout's build says to `version`."""
    return subprocess.run([native.native_bin(), "version"], env=env, capture_output=True,
                          text=True).stdout


def make_keg(prefix, version, root=ROOT, opt=True, stub=False):
    """A Homebrew keg of this checkout as the formula installs it, in
    prefix/Cellar/rex-crew/VERSION: bin/rex-crew is the native build itself
    (from 0.9.1), or with stub (as 0.9.0 and older did) the stub, beside
    libexec/rex-crew-native; opt/rex-crew points at it if opt. Returns the
    keg's bin/rex-crew."""
    keg = os.path.join(prefix, "Cellar", "rex-crew", version)
    share = os.path.join(keg, "share", "rex-crew")
    os.makedirs(os.path.join(keg, "bin"))
    os.makedirs(share)
    if stub:
        shutil.copy2(os.path.join(root, "bin", "rex-crew"), os.path.join(keg, "bin", "rex-crew"))
        os.makedirs(os.path.join(keg, "libexec"))
        shutil.copy2(native.native_bin(), os.path.join(keg, "libexec", "rex-crew-native"))
    else:
        shutil.copy2(native.native_bin(), os.path.join(keg, "bin", "rex-crew"))
    for part in PKGSHARE:
        src = os.path.join(root, part)
        if os.path.isdir(src):
            shutil.copytree(src, os.path.join(share, part))
        elif os.path.exists(src):
            shutil.copy2(src, os.path.join(share, part))
    os.makedirs(os.path.join(prefix, "opt"), exist_ok=True)
    os.makedirs(os.path.join(prefix, "bin"), exist_ok=True)
    if opt:
        link = os.path.join(prefix, "opt", "rex-crew")
        if os.path.lexists(link):
            os.remove(link)
        os.symlink(os.path.join("..", "Cellar", "rex-crew", version), link)
        bin_link = os.path.join(prefix, "bin", "rex-crew")
        if os.path.lexists(bin_link):
            os.remove(bin_link)
        os.symlink(os.path.join("..", "Cellar", "rex-crew", version, "bin", "rex-crew"), bin_link)
    return os.path.join(keg, "bin", "rex-crew")


STUB_CLAUDE = r"""#!%s
# Stand-in for `claude plugin ...`: keeps marketplaces and plugins in a file.
import json, os, sys
home = os.environ["HOME"]
path = os.path.join(home, "claude-state.json")
try:
    with open(path) as f:
        state = json.load(f)
except (OSError, ValueError):
    state = {"marketplaces": {}, "plugins": []}
args = sys.argv[1:]
with open(os.path.join(home, "claude-calls.log"), "a") as f:
    f.write(" ".join(args) + "\n")
mk = state["marketplaces"]

def done(code=0):
    with open(path, "w") as f:
        json.dump(state, f)
    sys.exit(code)

if args[:3] == ["plugin", "marketplace", "list"]:
    if "STUB_CLAUDE_LIST" in os.environ:  # the list as given, for the parser
        print(os.environ["STUB_CLAUDE_LIST"])
        done()
    print(json.dumps([{"name": n, "source": "directory", "path": p, "installLocation": p}
                      for n, p in mk.items()]))
    done()
if args[:3] == ["plugin", "marketplace", "add"]:
    if "rex-crew" in mk and os.environ.get("STUB_CLAUDE_OLD_ADD"):
        sys.exit("marketplace rex-crew already exists")  # older Claude Code
    mk["rex-crew"] = args[3]
    done()
if args[:3] == ["plugin", "marketplace", "update"]:
    done(0 if args[3] in mk else 1)
if args[:3] == ["plugin", "marketplace", "remove"]:
    if args[3] not in mk:
        done(1)
    del mk[args[3]]
    state["plugins"] = [p for p in state["plugins"] if not p.endswith("@" + args[3])]
    done()
if args[:2] == ["plugin", "install"]:
    if os.environ.get("STUB_CLAUDE_INSTALL_FAIL") or args[2].split("@")[1] not in mk:
        sys.exit("install failed")
    if args[2] not in state["plugins"]:
        state["plugins"].append(args[2])
    done()
if args[:2] == ["plugin", "uninstall"]:
    if args[2] not in state["plugins"]:
        done(1)
    state["plugins"].remove(args[2])
    done()
sys.exit("unexpected: " + " ".join(args))
"""

STUB_REX = """#!/bin/sh
# Stand-in for the rex CLI: every config check passes, nothing runs.
echo "$*" >> "$HOME/rex-calls.log"
exit 0
"""


class InstallShCase(unittest.TestCase):
    """install.sh in a temporary HOME, with stand-ins for claude and rex."""

    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="rex-crew-install-"))
        self.root = os.path.realpath(ROOT)
        stubs = os.path.join(self.home, "stubs")
        os.makedirs(stubs)
        for name, text in (("claude", STUB_CLAUDE % sys.executable), ("rex", STUB_REX)):
            with open(os.path.join(stubs, name), "w") as f:
                f.write(text)
            os.chmod(os.path.join(stubs, name), 0o755)
        self.init = os.path.join(self.home, ".config", "rex", "init.lua")
        self.env = {
            "HOME": self.home,
            "PATH": stubs + ":/usr/bin:/bin:/usr/sbin:/sbin",
            "REX_CONFIG": self.init,
            "REX_CREW_HOME": os.path.join(self.home, "state"),
            "REX_CREW_CONFIG_HOME": os.path.join(self.home, "crew-config"),
            "TMPDIR": tempfile.gettempdir(),
        }

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def run_sh(self, *args, **env):
        e = dict(self.env)
        e.update(env)
        return subprocess.run(["sh", os.path.join(self.root, "install.sh")] + list(args),
                              env=e, cwd=self.home, capture_output=True, text=True,
                              timeout=120)

    def claude_state(self):
        path = os.path.join(self.home, "claude-state.json")
        if not os.path.exists(path):
            return {"marketplaces": {}, "plugins": []}
        with open(path) as f:
            return json.load(f)

    def set_claude_state(self, marketplaces, plugins):
        with open(os.path.join(self.home, "claude-state.json"), "w") as f:
            json.dump({"marketplaces": marketplaces, "plugins": plugins}, f)

    def lines(self, name):
        try:
            with open(os.path.join(self.home, name)) as f:
                return f.read().splitlines()
        except FileNotFoundError:
            return []

    def read(self, path):
        with open(path) as f:
            return f.read()

    def link(self, rel):
        return os.readlink(os.path.join(self.home, rel))


class InstallShTest(InstallShCase):
    """install.sh run from the checkout under test."""

    def test_fresh_install_then_again(self):
        p = self.run_sh()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("native: cargo not found, so the build in %s was kept as it is"
                      % os.path.join(self.root, "libexec"), p.stdout)
        self.assertEqual(self.link(".local/bin/rex-crew"),
                         os.path.join(self.root, "libexec", "rex-crew-native"))
        for skill in ("crew-setup", "crew-lead", "crew-recrew"):
            self.assertEqual(self.link(".agents/skills/" + skill),
                             os.path.join(self.root, "skills", skill))
        self.assertEqual(self.claude_state(), {"marketplaces": {"rex-crew": self.root},
                                               "plugins": ["rex-crew@rex-crew"]})
        text = self.read(self.init)
        self.assertIn(lua_quote(os.path.join(self.root, "rex") + "/?.lua;"), text)
        self.assertIn("config reload --autostart=false", self.lines("rex-calls.log"))

        p = self.run_sh()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.read(self.init), text)
        self.assertIn("already loads", p.stdout)
        self.assertEqual(self.lines("rex-calls.log").count("config reload --autostart=false"), 1)
        self.assertNotIn("plugin marketplace remove rex-crew", self.lines("claude-calls.log"))

    def test_from_homebrews_pkgshare(self):
        prefix = os.path.join(self.home, "brew")
        make_keg(prefix, "1.0.0")
        share = os.path.join(prefix, "opt", "rex-crew", "share", "rex-crew")
        p = subprocess.run(["sh", os.path.join(share, "install.sh")], env=self.env,
                           cwd=self.home, capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("native: Homebrew's rex-crew comes built; nothing to build", p.stdout)
        self.assertIn("Homebrew puts rex-crew on PATH", p.stdout)
        self.assertFalse(os.path.lexists(os.path.join(self.home, ".local/bin/rex-crew")))
        for skill in ("crew-setup", "crew-lead"):
            self.assertEqual(self.link(".agents/skills/" + skill),
                             os.path.join(share, "skills", skill))
        self.assertEqual(self.claude_state()["marketplaces"], {"rex-crew": share})
        text = self.read(self.init)
        self.assertIn(lua_quote(os.path.join(share, "rex") + "/?.lua;"), text)
        self.assertNotIn("Cellar", text + p.stdout)
        # Run again (the same opt path): nothing moves.
        p = subprocess.run(["sh", os.path.join(share, "install.sh")], env=self.env,
                           cwd=self.home, capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("marketplace remove rex-crew", self.lines("claude-calls.log"))
        # A link left from a checkout install shadows Homebrew's: said, not removed.
        os.makedirs(os.path.join(self.home, ".local/bin"))
        os.symlink(os.path.join(self.root, "bin", "rex-crew"),
                   os.path.join(self.home, ".local/bin/rex-crew"))
        p = subprocess.run(["sh", os.path.join(share, "install.sh"), "--bin"], env=self.env,
                           cwd=self.home, capture_output=True, text=True, timeout=120)
        self.assertIn("comes before Homebrew's on PATH; remove it to use Homebrew's: rm ", p.stdout)
        self.assertTrue(os.path.islink(os.path.join(self.home, ".local/bin/rex-crew")))

    def test_checkout_install_says_homebrews_is_installed(self):
        prefix = os.path.join(self.home, "brew")
        make_keg(prefix, "1.0.0")
        stub = os.path.join(self.home, "stubs", "brew")
        with open(stub, "w") as f:
            f.write("#!/bin/sh\n[ \"$1\" = --prefix ] && echo %s\n" % prefix)
        os.chmod(stub, 0o755)
        p = self.run_sh("--bin")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Homebrew's rex-crew is installed too", p.stdout)
        self.assertEqual(self.link(".local/bin/rex-crew"),
                         os.path.join(self.root, "libexec", "rex-crew-native"))

    def test_failed_step_keeps_going(self):
        p = self.run_sh(STUB_CLAUDE_INSTALL_FAIL="1")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("claude plugin install rex-crew@rex-crew` failed", p.stderr)
        self.assertIn(LUA_MARKER, self.read(self.init))  # --rex still ran

    def test_unwritable_bin_dir_keeps_going(self):
        blocker = os.path.join(self.home, "not-a-dir")
        with open(blocker, "w") as f:
            f.write("")
        p = self.run_sh("--bin", "--skills", REX_CREW_BIN_DIR=os.path.join(blocker, "bin"))
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("bin: could not link", p.stderr)
        self.assertTrue(os.path.islink(os.path.join(self.home, ".agents/skills/crew-lead")))

    def test_mcp_hints(self):
        """How to give agents outside crews the MCP tools: printed, never
        written; Codex's names the variables it must pass on."""
        cli = os.path.join(self.root, "bin", "rex-crew")
        p = self.run_sh("--skills")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("  claude mcp add --scope user rex-crew -- '%s' mcp\n" % cli, p.stdout)
        self.assertNotIn("codex:", p.stdout)   # no codex here
        stub = os.path.join(self.home, "stubs", "codex")
        with open(stub, "w") as f:
            f.write("#!/bin/sh\nexit 0\n")
        os.chmod(stub, 0o755)
        p = self.run_sh("--skills")
        self.assertIn('    command = "%s"\n    args = ["mcp"]\n    env_vars = ["REX_SERVER", '
                      % cli, p.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.home, ".codex")))
        self.assertNotIn("mcp", " ".join(self.lines("claude-calls.log") or []))
        p = self.run_sh("--uninstall")
        self.assertNotIn("MCP tools", p.stdout)

    def test_uninstall(self):
        self.assertEqual(self.run_sh().returncode, 0)
        other = os.path.join(self.home, "other-checkout", "skills", "crew-lead")
        os.makedirs(other)
        crew_lead = os.path.join(self.home, ".agents", "skills", "crew-lead")
        os.remove(crew_lead)
        os.symlink(other, crew_lead)
        p = self.run_sh("--uninstall")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(os.path.lexists(os.path.join(self.home, ".local/bin/rex-crew")))
        self.assertFalse(os.path.lexists(os.path.join(self.home, ".agents/skills/crew-setup")))
        self.assertEqual(os.readlink(crew_lead), other)  # another checkout's link stays
        self.assertIn("kept %s" % crew_lead, p.stdout)
        self.assertEqual(self.claude_state(), {"marketplaces": {}, "plugins": []})
        self.assertNotIn(LUA_MARKER, self.read(self.init))

    def test_uninstall_keeps_another_checkouts_plugin(self):
        other = os.path.join(self.home, "other-checkout")
        os.makedirs(other)
        self.set_claude_state({"rex-crew": other}, ["rex-crew@rex-crew"])
        p = self.run_sh("--uninstall")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.claude_state()["plugins"], ["rex-crew@rex-crew"])
        self.assertIn("kept the Claude plugin", p.stdout)

    def moved_clone(self, **env):
        old = os.path.join(self.home, "old-clone")
        os.makedirs(old)
        self.set_claude_state({"rex-crew": old}, ["rex-crew@rex-crew"])
        p = self.run_sh("--claude", **env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("marketplace rex-crew moved from %s to %s" % (old, self.root), p.stdout)
        self.assertEqual(self.claude_state(), {"marketplaces": {"rex-crew": self.root},
                                               "plugins": ["rex-crew@rex-crew"]})
        return self.lines("claude-calls.log")

    def test_moved_clone_switches_the_marketplace(self):
        calls = self.moved_clone()  # Claude Code that points the marketplace on add
        self.assertNotIn("plugin marketplace remove rex-crew", calls)

    def test_moved_clone_with_an_older_claude(self):
        calls = self.moved_clone(STUB_CLAUDE_OLD_ADD="1")  # add fails while it exists
        self.assertIn("plugin marketplace remove rex-crew", calls)
        self.assertIn("plugin marketplace add %s" % self.root, calls)

    def test_the_marketplace_list_is_read_without_python(self):
        # plutil reads it: the rex-crew item's path, else its installLocation
        # (an empty path counts as none); other items, items that aren't
        # objects and a list that isn't JSON are passed over.
        other = os.path.join(self.home, "other checkout")
        os.makedirs(other)
        for listed, found in (
                ([{"name": "x", "path": "/x"}, {"name": "rex-crew", "path": other}], True),
                ([1, "rex-crew", {"name": "rex-crew", "path": "", "installLocation": other}],
                 True),
                ([{"name": "rex-crew"}], False),
                ({"name": "rex-crew", "path": other}, False),
                ("not json", False)):
            with self.subTest(listed=listed):
                self.set_claude_state({}, ["rex-crew@rex-crew"])
                text = listed if isinstance(listed, str) else json.dumps(listed)
                p = self.run_sh("--uninstall", STUB_CLAUDE_LIST=text)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                if found:  # another checkout's marketplace that still exists
                    self.assertIn("kept the Claude plugin: its marketplace is %s, not this "
                                  "checkout" % other, p.stdout)
                else:
                    self.assertNotIn("kept the Claude plugin", p.stdout)


FAKE_INSTALL_NATIVE = """#!/bin/sh
# Stand-in for rust/install-native: records the cargo it would run, then
# installs the given build by rename, or fails as cargo does.
root=$(cd "$(dirname "$0")/.." && pwd -P)
echo "cargo=$(command -v cargo)" >> "$HOME/install-native.log"
if [ -n "${FAKE_BUILD_FAILS:-}" ]; then
    echo "error: could not compile \`rex-crew\`" >&2
    exit 101
fi
mkdir -p "$root/libexec"
cp "$FAKE_BUILT" "$root/libexec/rex-crew-native.tmp.$$"
mv -f "$root/libexec/rex-crew-native.tmp.$$" "$root/libexec/rex-crew-native"
echo "installed $root/libexec/rex-crew-native"
"""


class InstallShNativeTest(InstallShCase):
    """The native step, on a staged copy of the checkout."""

    def setUp(self):
        super().setUp()
        self.root = os.path.join(self.home, "checkout")
        for part in PKGSHARE + ("bin",):
            src = os.path.join(ROOT, part)
            if os.path.isdir(src):
                shutil.copytree(src, os.path.join(self.root, part))
            elif os.path.exists(src):
                shutil.copy2(src, os.path.join(self.root, part))
        os.makedirs(os.path.join(self.root, "rust"))
        with open(os.path.join(self.root, "rust", "install-native"), "w") as f:
            f.write(FAKE_INSTALL_NATIVE)
        os.chmod(os.path.join(self.root, "rust", "install-native"), 0o755)
        self.native = os.path.join(self.root, "libexec", "rex-crew-native")
        self.env["FAKE_BUILT"] = native.native_bin()
        self.cargo_dir = os.path.join(self.home, "cargo-bin")
        os.makedirs(self.cargo_dir)
        with open(os.path.join(self.cargo_dir, "cargo"), "w") as f:
            f.write("#!/bin/sh\nexit 0\n")
        os.chmod(os.path.join(self.cargo_dir, "cargo"), 0o755)

    def with_cargo(self):
        return {"PATH": self.cargo_dir + ":" + self.env["PATH"]}

    def builds(self):
        return self.lines("install-native.log")

    def test_native_builds_with_cargo(self):
        p = self.run_sh("--native", **self.with_cargo())
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("native: built %s\n" % self.native, p.stdout)
        self.assertEqual(self.builds(), ["cargo=" + os.path.join(self.cargo_dir, "cargo")])
        self.assertTrue(os.access(self.native, os.X_OK))
        self.assertEqual(os.listdir(os.path.dirname(self.native)), ["rex-crew-native"])

    def test_cargo_from_home(self):
        # Not on PATH, but where rustup puts it.
        home_cargo = os.path.join(self.home, ".cargo", "bin")
        shutil.copytree(self.cargo_dir, home_cargo)
        p = self.run_sh("--native")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.builds(), ["cargo=" + os.path.join(home_cargo, "cargo")])

    def test_the_default_builds_first(self):
        p = self.run_sh(**self.with_cargo())
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("native: built %s\n" % self.native, p.stdout)
        self.assertEqual(len(self.builds()), 1)  # --rex doesn't build again
        self.assertIn(LUA_MARKER, self.read(self.init))

    def test_rex_builds_a_missing_binary_first(self):
        p = self.run_sh("--rex", **self.with_cargo())
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(self.builds()), 1)
        self.assertIn(LUA_MARKER, self.read(self.init))
        # With the binary there, --rex alone doesn't build.
        p = self.run_sh("--rex", **self.with_cargo())
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(self.builds()), 1)

    def test_no_cargo_and_no_build_fails_the_step(self):
        p = self.run_sh("--native", "--skills")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("native: a checkout needs cargo to build rex-crew; install Rust "
                      "(https://rustup.rs), then run ./install.sh again\n", p.stderr)
        self.assertEqual(self.builds(), [])
        self.assertTrue(os.path.islink(os.path.join(self.home, ".agents/skills/crew-lead")))

    def test_no_cargo_keeps_a_build(self):
        self.assertEqual(self.run_sh("--native", **self.with_cargo()).returncode, 0)
        p = self.run_sh("--native")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("native: cargo not found, so the build in %s was kept as it is; install "
                      "Rust (https://rustup.rs) to build it again\n"
                      % os.path.dirname(self.native), p.stdout)
        self.assertEqual(len(self.builds()), 1)

    def test_the_link_runs_the_build_when_there_is_one(self):
        link = os.path.join(self.home, ".local", "bin", "rex-crew")
        stub = os.path.join(self.root, "bin", "rex-crew")

        def version():
            return subprocess.run([link, "version"], env=self.env, capture_output=True,
                                  text=True)
        # No build yet: the stub, which says how to get one.
        p = self.run_sh("--bin")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("bin: %s -> %s\n" % (link, stub), p.stdout)
        v = version()
        self.assertEqual(v.returncode, 127)
        self.assertIn("no native build at", v.stderr)
        # Built: the build itself, which runs without the stub.
        p = self.run_sh("--native", "--bin", **self.with_cargo())
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(os.readlink(link), self.native)
        self.assertEqual(version().stdout, native_version(self.env))
        # A failed build later keeps the old one: the link still leads to it.
        p = self.run_sh("--native", FAKE_BUILD_FAILS="1", **self.with_cargo())
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual(version().stdout, native_version(self.env))
        # --uninstall removes a link to the build as to the stub...
        p = self.run_sh("--uninstall")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(os.path.lexists(link))
        # ...but not one to another checkout's build.
        other = os.path.join(self.home, "other", "libexec", "rex-crew-native")
        os.makedirs(os.path.dirname(other))
        shutil.copy2(self.native, other)
        os.symlink(other, link)
        p = self.run_sh("--uninstall")
        self.assertEqual(os.readlink(link), other)
        self.assertIn("kept %s: it points at %s, not this checkout" % (link, other), p.stdout)

    def test_a_failed_build_fails_the_step_and_the_others_run(self):
        p = self.run_sh("--native", "--skills", FAKE_BUILD_FAILS="1", **self.with_cargo())
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("error: could not compile `rex-crew`\n", p.stderr)
        self.assertIn("native: `rust/install-native` failed (see above); continuing\n",
                      p.stderr)
        self.assertFalse(os.path.lexists(self.native))
        self.assertTrue(os.path.islink(os.path.join(self.home, ".agents/skills/crew-lead")))


if __name__ == "__main__":
    unittest.main()
