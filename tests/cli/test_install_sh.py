"""install.sh in a temporary HOME, with stand-ins for claude and rex: a
checkout's install, Homebrew's pkgshare, a failed step, --uninstall and a moved
clone. Moved as is from tests/test_rex_crew.py when that file went (phase 8)."""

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


def make_keg(prefix, version, root=ROOT, opt=True):
    """A Homebrew keg of this checkout as the formula installs it, in
    prefix/Cellar/rex-crew/VERSION, with libexec/ (this checkout's native
    build and the frozen Python, which the stub runs); opt/rex-crew points
    at it if opt. Returns the keg's bin/rex-crew."""
    keg = os.path.join(prefix, "Cellar", "rex-crew", version)
    share = os.path.join(keg, "share", "rex-crew")
    os.makedirs(os.path.join(keg, "bin"))
    os.makedirs(share)
    shutil.copy2(os.path.join(root, "bin", "rex-crew"), os.path.join(keg, "bin", "rex-crew"))
    os.makedirs(os.path.join(keg, "libexec"))
    shutil.copy2(native.native_bin(), os.path.join(keg, "libexec", "rex-crew-native"))
    body = os.path.join(root, "libexec", "rex-crew.py")
    if os.path.exists(body):
        shutil.copy2(body, os.path.join(keg, "libexec", "rex-crew.py"))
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


class InstallShTest(unittest.TestCase):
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

    def test_fresh_install_then_again(self):
        p = self.run_sh()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.link(".local/bin/rex-crew"),
                         os.path.join(self.root, "bin", "rex-crew"))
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
                         os.path.join(self.root, "bin", "rex-crew"))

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


if __name__ == "__main__":
    unittest.main()
