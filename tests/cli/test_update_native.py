"""`rex-crew update` in a git checkout builds its native side again
(rust/install-native) when it is stale: the update touched rust/, it is
older than a file it is built from, it reports another version, or it is
missing: from 0.6.0 every command runs natively, so a checkout needs one. A
build that fails keeps the old one in use (the stub has no Python to fall
back on, and an old build runs its commands; only rust/install-native's
rename replaces it), and the update exits 1; from a
Rex action (--reload-later) the build runs in the background instead, the old
one in use until it is done. Against a
throwaway clone (REX_CREW_TEST_SELF) whose rust/install-native is a fake
that records it ran."""

import json
import os
import subprocess

from cli.test_update import UpdatePluginCase

BUILD_OK = """#!/bin/sh
root=$(cd "$(dirname "$0")/.." && pwd -P)
echo ran >> "$root/../install-native.log"
mkdir -p "$root/libexec"
printf '#!/bin/sh\\necho "rex-crew %s"\\n' "$(sed -n 's/^VERSION = "\\(.*\\)"$/\\1/p' "$root/bin/rex-crew")" > "$root/libexec/rex-crew-native.tmp"
chmod +x "$root/libexec/rex-crew-native.tmp"
mv -f "$root/libexec/rex-crew-native.tmp" "$root/libexec/rex-crew-native"
echo "installed $root/libexec/rex-crew-native"
"""

BUILD_FAILS = """#!/bin/sh
root=$(cd "$(dirname "$0")/.." && pwd -P)
echo ran >> "$root/../install-native.log"
echo "   Compiling rex-crew v0.0.0" >&2
echo "error[E0425]: cannot find value \\`x\\` in this scope" >&2
echo "error: could not compile \\`rex-crew\\`" >&2
exit 101
"""


class UpdateNativeTest(UpdatePluginCase):

    def setUp(self):
        super().setUp()
        self.fake_rex()
        self.fake_command("claude", {"argv": ["plugin", "list", "--json"], "out": "[]\n"})
        self.origin, self.seed = self.path("origin.git"), self.path("seed")
        self.root = self.path("checkout")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.origin], check=True,
                       env=self.env)
        subprocess.run(["git", "init", "-q", "-b", "main", self.seed], check=True, env=self.env)
        self.package(self.seed, "0.4.4")
        self.write(self.seed, "rust/install-native", BUILD_OK)
        self.commit("0.4.4")
        subprocess.run(["git", "clone", "-q", "file://" + self.origin, self.root], check=True,
                       env=self.env, capture_output=True)
        self.env["REX_CREW_TEST_SELF"] = os.path.join(self.root, "bin", "rex-crew")
        self.native = os.path.join(self.root, "libexec", "rex-crew-native")
        self.wanted = self.native + ".wanted"

    def write(self, root, rel, text, mode=0o755):
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, mode)

    def commit(self, msg):
        self.git(self.seed, "add", "-A")
        self.git(self.seed, "commit", "-qm", msg)
        self.git(self.seed, "push", "-q", "file://" + self.origin, "main")

    def install_native(self, version="0.4.4"):
        """A native build in the checkout that reports version."""
        self.write(self.root, "libexec/rex-crew-native",
                   '#!/bin/sh\necho "rex-crew %s"\n' % version)

    def builds(self):
        try:
            with open(self.path("install-native.log")) as f:
                return len(f.read().splitlines())
        except FileNotFoundError:
            return 0

    def native_version(self):
        return subprocess.run([self.native, "version"], capture_output=True, text=True,
                              env=self.env).stdout.strip()

    def linked_version(self):
        """version through a link to the build, as install.sh --bin makes
        one: update replaces the build by rename only, so it never dangles."""
        link = self.path("local-bin", "rex-crew")
        if not os.path.lexists(link):
            os.makedirs(os.path.dirname(link), exist_ok=True)
            os.symlink(self.native, link)
        return subprocess.run([link, "version"], capture_output=True, text=True,
                              env=self.env).stdout.strip()

    def upstream_rust_change(self, build=None, version="0.4.4"):
        self.write(self.seed, "rust/src/x.rs", "// new\n", 0o644)
        if build:
            self.write(self.seed, "rust/install-native", build)
        if version != "0.4.4":
            self.package(self.seed, version)
        self.commit("rust")

    # -- built again -------------------------------------------------------------

    def test_a_rust_change_builds_it_again(self):
        self.install_native()
        self.upstream_rust_change(version="0.4.5")
        r = self.ok("update")
        self.assertIn("  native build: built again (the update changed rust/)\n", r.out)
        self.assertEqual(self.builds(), 1)
        self.assertEqual(self.native_version(), "rex-crew 0.4.5")
        self.assertEqual(self.linked_version(), "rex-crew 0.4.5")
        r = self.ok("update")  # nothing new now, and the build matches
        self.assertNotIn("native build", r.out)
        self.assertEqual(self.builds(), 1)

    def test_an_update_without_rust_leaves_a_current_build_alone(self):
        self.install_native()
        self.write(self.seed, "README.md", "new\n", 0o644)
        self.commit("docs")
        r = self.ok("update")
        self.assertIn("rex-crew updated:", r.out)
        self.assertNotIn("native build", r.out)
        self.assertEqual(self.builds(), 0)

    def test_a_build_that_reports_another_version(self):
        # A checkout pulled by hand: its build still says 0.4.3.
        self.install_native("0.4.3")
        r = self.ok("update")
        self.assertIn("rex-crew is up to date", r.out)
        self.assertIn("  native build: built again (it reported rex-crew 0.4.3, not rex-crew "
                      "0.4.4)\n", r.out)
        self.assertEqual(self.native_version(), "rex-crew 0.4.4")

    def test_a_build_older_than_its_sources(self):
        # The same version, but rust/ or the stub changed after it was built.
        self.install_native()
        stub = os.path.join(self.root, "bin", "rex-crew")
        then = os.path.getmtime(stub) - 3600
        os.utime(self.native, (then, then))
        r = self.ok("update")
        self.assertIn("  native build: built again (it was older than bin/rex-crew)\n", r.out)
        self.assertEqual(self.builds(), 1)

    def test_a_checkout_without_a_native_build_gets_one(self):
        self.write(self.seed, "README.md", "new\n", 0o644)
        self.commit("docs")
        r = self.ok("update")
        self.assertIn("  native build: built again (it was missing)\n", r.out)
        self.assertEqual(self.builds(), 1)
        self.assertEqual(self.native_version(), "rex-crew 0.4.4")

    # -- --check -------------------------------------------------------------------

    def test_check_only_says_so(self):
        self.install_native()
        self.upstream_rust_change()
        r = self.ok("update", "--check")
        self.assertIn("  native build: would build it again (the update changed rust/)\n",
                      r.out)
        self.assertEqual(self.builds(), 0)
        self.install_native("0.4.3")
        self.git(self.root, "merge", "-q", "--ff-only", "origin/main")
        self.install_native("0.4.3")  # newer than what the merge wrote
        r = self.ok("update", "--check")
        self.assertIn("rex-crew is up to date", r.out)
        self.assertIn("  native build: would build it again (it reported rex-crew 0.4.3, not "
                      "rex-crew 0.4.4)\n", r.out)
        self.assertEqual(self.builds(), 0)
        self.assertEqual(self.native_version(), "rex-crew 0.4.3")

    # -- a build that fails, and heals ----------------------------------------------

    def test_a_failed_build_keeps_the_old_one_and_the_next_update_builds_it(self):
        self.install_native()
        self.assertEqual(self.linked_version(), "rex-crew 0.4.4")
        self.upstream_rust_change(build=BUILD_FAILS, version="0.4.5")
        r = self.fails("update")
        self.assertIn("rex-crew updated:", r.out)  # the merge went through
        self.assertIn("  native build failed (the update changed rust/): error[E0425]: cannot "
                      "find value `x` in this scope; the old one stays in use until it is "
                      "built (the next update tries again, or run rust/install-native)\n",
                      r.out)
        self.assertEqual(r.err, "rex-crew: the native build failed\n")
        # The old build, untouched, under the newer stub; no marker.
        self.assertEqual(self.native_version(), "rex-crew 0.4.4")
        self.assertEqual(self.linked_version(), "rex-crew 0.4.4")
        self.assertFalse(os.path.lexists(self.wanted))
        # Nothing new comes in, but it is still stale: the next update tries again.
        r = self.fails("update")
        self.assertIn("rex-crew is up to date", r.out)
        self.assertIn("  native build failed (it ", r.out)
        self.assertEqual(self.native_version(), "rex-crew 0.4.4")
        # The build is fixed upstream: the next update builds it.
        self.write(self.seed, "rust/install-native", BUILD_OK)
        self.commit("fixed")
        r = self.ok("update")
        self.assertIn("  native build: built again (the update changed rust/)\n", r.out)
        self.assertEqual(self.native_version(), "rex-crew 0.4.5")
        self.assertEqual(self.linked_version(), "rex-crew 0.4.5")
        self.assertFalse(os.path.lexists(self.wanted))
        self.assertEqual(self.builds(), 3)

    def test_a_failed_build_without_an_old_one(self):
        # An older update removed the stale build and left the marker.
        os.makedirs(os.path.dirname(self.wanted))
        open(self.wanted, "w").close()
        self.upstream_rust_change(build=BUILD_FAILS)
        r = self.fails("update")
        self.assertIn("  native build failed (it was missing): error[E0425]: cannot find value "
                      "`x` in this scope; rex-crew can't run until it is built (the next update "
                      "tries again, or run rust/install-native)\n", r.out)
        self.assertFalse(os.path.lexists(self.native))

    def test_a_missing_build_with_an_old_marker_is_built_and_the_marker_goes(self):
        os.makedirs(os.path.dirname(self.wanted))
        open(self.wanted, "w").close()
        r = self.ok("update")
        self.assertIn("  native build: built again (it was missing)\n", r.out)
        self.assertFalse(os.path.lexists(self.wanted))

    def test_a_build_with_no_error_line_names_its_last(self):
        self.install_native()
        self.upstream_rust_change(build="#!/bin/sh\necho 'rust/install-native: 3: cargo: not "
                                        "found' >&2\nexit 127\n")
        r = self.fails("update")
        self.assertIn(": rust/install-native: 3: cargo: not found; the old one stays", r.out)

    def test_json(self):
        self.install_native()
        self.upstream_rust_change(build=BUILD_FAILS)
        r = self.fails("update", "--json")
        res = json.loads(r.out)
        self.assertEqual(res["status"], "updated")
        self.assertEqual(res["native"], {"why": "the update changed rust/",
                                         "error": "error[E0425]: cannot find value `x` in this "
                                                  "scope", "kept": self.native})

    # -- from a Rex action: in the background ---------------------------------------

    def test_an_action_builds_in_the_background(self):
        self.install_native()
        self.upstream_rust_change()
        r = self.ok("update", "--reload-later")
        log = os.path.join(self.env["REX_CREW_HOME"], "native-build.log")
        self.assertIn("  native build: building in the background (the update changed rust/), "
                      "log in %s; the old one stays in use until it is built\n" % log, r.out)
        self.assertEqual(self.native_version(), "rex-crew 0.4.4")  # still there meanwhile
        self.assertFalse(os.path.lexists(self.wanted))
        self.assertEqual(self.builds(), 0)
        # Not rex-crew starting itself (detached() checks those), so read
        # the record as it was written.
        with open(self.env["REX_CREW_TEST_NO_DETACH"]) as f:
            found = [json.loads(line) for line in f if line.strip()]
        build = [d for d in found if d["argv"][:2] == ["/bin/sh", "-c"]]
        self.assertEqual(len(build), 1)
        self.assertEqual(build[0]["argv"][3], "sh")
        self.assertEqual(os.path.realpath(build[0]["argv"][4]), os.path.realpath(self.root))
        # Run as it would have: built, the marker gone.
        subprocess.run(build[0]["argv"], cwd=build[0]["cwd"], check=True, env=self.env,
                       capture_output=True)
        self.assertEqual(self.native_version(), "rex-crew 0.4.4")
        self.assertFalse(os.path.lexists(self.wanted))
