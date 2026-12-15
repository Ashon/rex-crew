"""`rex-crew install-rex` pinned from outside, before it is ported
(docs/design/rust-port.md, phase 6): the lines it adds to Rex's init.lua and
removes again, the checks it has Rex run before and after, what it says, and
that the user's own lines come back byte for byte, whatever happens.

Natively the setup{} line names no `python = ...` (phase 8), and one an older
version wrote is dropped; the frozen Python still writes the interpreter that
runs it (a known difference: install-rex-python-line), checked by pattern
only."""

import os
import re
import shlex

from cli.harness import CliCase, python_differs, target

MARKER = "-- rex-crew: managed line"
ROOT = os.path.dirname(os.path.dirname(os.path.realpath(target())))
LUA_DIR = os.path.join(ROOT, "rex")
MODULE = os.path.join(LUA_DIR, "rex_crew.lua")
SETUP_RE = re.compile(r'^  local ok, err = pcall\(function\(\) require\("rex_crew"\)\.setup\{ '
                      r'(?P<python>python = "[^"]+", )?rex_bin = "(?P<rex>[^"]+)"(?P<extra>.*) '
                      r'\} end\) ' + re.escape(MARKER) + "$")
PALETTE = 'Rex palette: "Crew: Open Project…"  (CLI: rex do crew_open)\n'
FAILED = {"code": 1, "out": "init.lua:3: syntax error near 'end'\n", "err": ""}


def ours(text):
    return [ln for ln in text.splitlines() if MARKER in ln]


class InstallRexTest(CliCase):

    def setUp(self):
        super().setUp()
        self.rex = self.fake_rex()
        self.init = self.path("xdg-config", "rex", "init.lua")

    def write_init(self, data, path=None):
        path = path or self.init
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode("utf-8"))

    def read_init(self, path=None):
        with open(path or self.init, "rb") as f:
            return f.read()

    def install(self, *args, **kw):
        return self.ok("install-rex", *args, **kw)

    def rex_argv(self):
        return [c["argv"][:2] for c in self.rex_calls()]

    def user_text(self, text):
        """text as the user wrote it, \r\n and lone \r included; on Python,
        which reads init.lua in text mode, with \n instead (a known
        difference: install-rex-crlf-kept)."""
        if self.python_differs("install-rex-crlf-kept"):
            return text.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        return text

    def checked(self):
        return self.fake_rex().extra.get("checked") or []

    def assertLoader(self, text, extra=""):
        lines = ours(text)
        self.assertEqual(len(lines), 12, text)
        self.assertEqual(lines[0], "do " + MARKER)
        self.assertEqual(lines[2], '  package.path = "%s/?.lua;" .. path %s' % (LUA_DIR, MARKER))
        m = SETUP_RE.match(lines[3])
        self.assertTrue(m, lines[3])
        self.assertEqual(bool(m.group("python")), self.python_differs("install-rex-python-line"),
                         lines[3])
        self.assertEqual(m.group("rex"), self.env["REX_BIN"])
        self.assertEqual(m.group("extra"), extra)
        self.assertEqual(lines[-1], "end " + MARKER)

    # -- adding ----------------------------------------------------------------

    def test_a_new_init_lua(self):
        r = self.install()
        self.assertEqual(r.out, "%s now loads %s\n%s" % (self.init, MODULE, PALETTE))
        self.assertEqual(r.err, "")
        text = self.read_init().decode("utf-8")
        self.assertLoader(text)
        self.assertTrue(text.endswith(" %s\n" % MARKER))
        self.assertEqual(oct(os.stat(self.init).st_mode & 0o777), oct(0o666 & ~self.umask()))
        # Rex checked the module alone first (a probe file, gone now), then
        # the new init.lua, then reloaded it.
        self.assertEqual(self.rex_argv(), [["config", "check"], ["config", "check"],
                                        ["config", "reload"]])
        probe, after = self.checked()
        self.assertFalse(os.path.exists(probe["path"]))
        self.assertEqual(probe["text"].splitlines()[0],
                         'package.path = "%s/?.lua;" .. package.path' % LUA_DIR)
        python = '(python = "[^"]+", )?' if self.python_differs("install-rex-python-line") else ""
        self.assertRegex(probe["text"].splitlines()[1],
                         r'^require\("rex_crew"\)\.setup\{ %srex_bin = "%s" \}$'
                         % (python, re.escape(self.env["REX_BIN"])))
        self.assertEqual(after, {"path": self.init, "text": text})
        self.assertEqual(self.rex_calls()[-1]["argv"], ["config", "reload", "--autostart=false"])

    def umask(self):
        um = os.umask(0)
        os.umask(um)
        return um

    def test_the_users_lines_stay_byte_for_byte(self):
        # No final newline.
        mine = self.user_text(b'-- my config\r\nrex.theme("dark")\r\nlocal x = "caf\xc3\xa9"')
        self.write_init(mine)
        os.chmod(self.init, 0o600)
        r = self.install()
        self.assertEqual(r.out, "%s now loads %s\n%ssaved the old init.lua as %s\n"
                         % (self.init, MODULE, PALETTE, self.init + ".rex-crew.bak"))
        data = self.read_init()
        self.assertTrue(data.startswith(mine + b"\n"), data)
        self.assertLoader(data.decode("utf-8"))
        self.assertEqual(os.stat(self.init).st_mode & 0o777, 0o600)
        self.assertEqual(self.read_init(self.init + ".rex-crew.bak"), mine)
        # Rex checked the old file before anything changed.
        self.assertEqual(self.checked()[0], {"path": self.init, "text": mine.decode("utf-8")})
        # Again: nothing changes, nothing is checked after or reloaded.
        calls = len(self.rex_calls())
        r = self.install()
        self.assertEqual(r.out, "%s already loads %s\n%s" % (self.init, MODULE, PALETTE))
        self.assertEqual(self.read_init(), data)
        self.assertNotIn(["config", "reload"], self.rex_argv()[calls:])
        # Only the first change is backed up.
        self.install("--uninstall")
        self.install()
        self.assertEqual(self.read_init(self.init + ".rex-crew.bak"), mine)

    def test_older_lines_are_replaced_and_the_users_setup_options_kept(self):
        self.write_init('rex.theme("dark")\n'
                        '  local ok, err = pcall(function() require("rex_crew").setup{ '
                        'python = "/old/python3", rex_bin = "/old/rex", grace = 30, '
                        'name = "x; y", on = true, f = os.getenv("X") } end) ' + MARKER + "\n")
        r = self.install()
        self.assertEqual(r.err, "rex-crew: dropped a setup option from init.lua it can't keep: "
                                "'f = os.getenv(\"X\")'\n")
        text = self.read_init().decode("utf-8")
        self.assertTrue(text.startswith('rex.theme("dark")\ndo ' + MARKER), text)
        self.assertLoader(text, extra=', grace = 30, name = "x; y", on = true')

    @python_differs("install-rex-python-line")
    def test_the_python_an_older_version_wrote_goes(self):
        # 0.5.0 and older wrote the Python that ran them into the setup{}
        # line; the native build needs none, so running it again drops it.
        self.install()
        current = self.read_init()
        older = current.replace(b'setup{ rex_bin', b'setup{ python = "/usr/bin/python3", rex_bin')
        self.assertNotEqual(older, current)
        self.write_init(older)
        calls = len(self.rex_calls())
        r = self.install()
        self.assertEqual(r.out, "%s now loads %s\n%ssaved the old init.lua as %s\n"
                         % (self.init, MODULE, PALETTE, self.init + ".rex-crew.bak"))
        self.assertEqual(self.read_init(), current)
        self.assertEqual(self.rex_argv()[-1], ["config", "reload"])
        self.assertGreater(len(self.rex_calls()), calls)

    def test_unbalanced_setup_options_are_dropped_whole(self):
        self.write_init('  local ok, err = pcall(function() require("rex_crew").setup{ '
                        'python = "p", name = "x } end) ' + MARKER + "\n")
        r = self.install()
        self.assertEqual(r.err, "rex-crew: dropped the setup options in init.lua: unbalanced "
                                "quotes or braces in 'python = \"p\", name = \"x'\n")
        self.assertLoader(self.read_init().decode("utf-8"))

    def test_through_a_link(self):
        real = self.path("dotfiles", "init.lua")
        self.write_init("-- mine\n", real)
        os.makedirs(os.path.dirname(self.init))
        os.symlink(real, self.init)
        self.install()
        self.assertTrue(os.path.islink(self.init))
        self.assertEqual(os.readlink(self.init), real)
        self.assertTrue(self.read_init(real).startswith(b"-- mine\ndo "))
        self.assertEqual([n for n in os.listdir(os.path.dirname(real))], ["init.lua"])

    def test_rex_config_names_another_file(self):
        other = self.path("elsewhere", "my.lua")
        r = self.install(env={"REX_CONFIG": other})
        self.assertEqual(r.out.splitlines()[0], "%s now loads %s" % (other, MODULE))
        self.assertLoader(self.read_init(other).decode("utf-8"))
        self.assertFalse(os.path.exists(self.init))

    def test_no_reload(self):
        r = self.install("--no-reload")
        self.assertEqual(r.out, "%s now loads %s\n%s" % (self.init, MODULE, PALETTE))
        self.assertNotIn(["config", "reload"], self.rex_argv())

    def test_rex_not_running(self):
        self.rex.answers["config reload"] = {"code": 1, "err": "no server"}
        r = self.install()
        self.assertEqual(r.out.splitlines()[-1],
                         "Rex isn't running here; it reads init.lua when it starts")

    def test_a_stale_loader_is_named(self):
        gone = self.path("gone-checkout", "rex")
        self.write_init('do %s\n  package.path = "%s/?.lua;" .. path %s\nend %s\n'
                        % (MARKER, gone, MARKER, MARKER))
        r = self.install()
        self.assertEqual(r.out.splitlines()[0],
                         "note: %s loaded rex-crew from a checkout that is gone; it loads %s now"
                         % (self.init, MODULE))
        self.assertLoader(self.read_init().decode("utf-8"))
        self.assertNotIn(gone, self.read_init().decode("utf-8"))

    def test_the_copy_older_versions_left_is_removed(self):
        old = self.path("xdg-config", "rex", "rex_crew.lua")
        self.write_init("-- my config\n")
        self.write_init("-- `rex-crew install-rex` copies this file to Rex's config directory\n",
                        old)
        r = self.install()
        self.assertIn("removed %s, the copy that older versions installed\n" % old, r.out)
        self.assertFalse(os.path.exists(old))
        # Anything else of that name stays.
        self.write_init("-- the user's own\n", old)
        self.install()
        self.assertTrue(os.path.exists(old))

    # -- refusing, and putting back ---------------------------------------------

    @python_differs("install-rex-init-not-utf8")
    def test_an_init_lua_that_isnt_utf8(self):
        # It was a UnicodeDecodeError traceback.
        self.write_init(b"-- caf\xe9\n")
        before = self.snapshot(self.path("xdg-config"))
        for args in ([], ["--uninstall"]):
            r = self.fails("install-rex", *args)
            self.assertEqual((r.out, r.err), ("", "rex-crew: %s isn't valid UTF-8; nothing was "
                                                  "changed\n" % self.init))
        self.assertUnchanged(before)
        self.assertEqual(self.read_init(), b"-- caf\xe9\n")

    def test_errors_before_any_change(self):
        mine = b"-- mine\r\nbroken(\r\n"
        self.write_init(mine)
        self.rex.answers["config check"] = FAILED
        r = self.fails("install-rex")
        self.assertEqual(r.out, "")
        self.assertEqual(r.err, "init.lua:3: syntax error near 'end'\n\nrex-crew: rex config "
                                "check already reports errors in %s, before any change; fix "
                                "them and run install-rex again (nothing was changed)\n"
                         % self.init)
        self.assertEqual(self.read_init(), mine)
        self.assertEqual(self.rex_argv(), [["config", "check"]])

    def test_a_module_with_errors_changes_nothing(self):
        self.write_init("-- mine\n")
        self.rex.answers["config check"] = {"seq": [{"ok": True}, FAILED]}
        r = self.fails("install-rex")
        self.assertEqual(r.err, "init.lua:3: syntax error near 'end'\n\nrex-crew: %s/rex_crew.lua "
                                "has errors, so %s was not changed\n" % (LUA_DIR, self.init))
        self.assertEqual(self.read_init(), b"-- mine\n")
        self.assertFalse(os.path.exists(self.init + ".rex-crew.bak"))

    def test_errors_after_the_change_put_it_back(self):
        mine = self.user_text(b"-- mine\r\nlocal a = 1\r")
        self.write_init(mine)
        self.rex.answers["config check"] = {"seq": [{"ok": True}, {"ok": True}, FAILED]}
        r = self.fails("install-rex")
        self.assertEqual(r.err, "init.lua:3: syntax error near 'end'\n\nrex-crew: rex config "
                                "check reports errors in %s with the rex-crew lines in it, so it "
                                "was put back as it was\n" % self.init)
        self.assertEqual(self.read_init(), mine)
        self.assertNotIn(["config", "reload"], self.rex_argv())
        # With no init.lua before, none after.
        os.remove(self.init)
        self.rex.extra.pop("seq_used", None)  # the sequence starts again
        self.rex.answers["config check"] = {"seq": [{"ok": True}, FAILED]}
        self.fails("install-rex")
        self.assertFalse(os.path.exists(self.init))

    # -- removing ---------------------------------------------------------------

    def test_uninstall(self):
        mine = self.user_text(b"-- mine\r\nrex.theme('dark')\r\n")
        self.write_init(mine)
        self.install()
        r = self.install("--uninstall")
        self.assertEqual(r.out, "removed the rex-crew lines from %s\n" % self.init)
        self.assertEqual(self.read_init(), mine)
        self.assertEqual(self.rex_calls()[-1]["argv"], ["config", "reload", "--autostart=false"])
        r = self.install("--uninstall")
        self.assertEqual(r.out, "%s has no rex-crew lines\n" % self.init)

    def test_uninstall_when_rex_complains_after(self):
        self.write_init("-- mine\n")
        self.install()
        self.rex.answers["config check"] = FAILED
        r = self.install("--uninstall")
        self.assertEqual(r.err, "init.lua:3: syntax error near 'end'\n\nnote: rex config check "
                                "reports errors in %s\n" % self.init)
        self.assertEqual(self.read_init(), b"-- mine\n")

    # -- without Rex ------------------------------------------------------------

    def no_rex(self):
        """No REX_BIN, nothing on PATH, none of the places Rex installs to. A
        server of the test's own, so a build that ignored the hook and found
        the real rex would still never reach the real Rex (tests/guard.py)."""
        bindir = self.path("bin-without-rex")
        os.makedirs(bindir)
        os.symlink(os.path.join(os.path.dirname(self.env["REX_BIN"]), "python3"),
                   os.path.join(bindir, "python3"))
        return {"REX_BIN": None, "PATH": bindir + ":/usr/bin:/bin",
                "REX_SERVER": "unix:///nonexistent/rex.sock",
                "REX_CREW_TEST_REX_CANDIDATES": ""}

    @python_differs("install-rex-test-rex-candidates")
    def test_without_rex(self):
        env = self.no_rex()
        r = self.fails("install-rex", env=env)
        self.assertEqual(r.err, "rex-crew: the rex command was not found; install Rex or set "
                                "REX_BIN\n")
        r = self.install("--skip-without-rex", env=env)
        self.assertEqual(r.out, "rex: Rex isn't installed, skipped; install Rex, then run "
                                "`rex-crew install-rex`\n")
        self.assertFalse(os.path.exists(self.init))
        self.assertEqual(self.rex_calls(), [])

    @python_differs("install-rex-test-rex-candidates")
    def test_uninstall_needs_no_rex(self):
        self.write_init("-- mine\n")
        self.install()
        r = self.install("--uninstall", env=self.no_rex())
        self.assertEqual(r.out, "removed the rex-crew lines from %s\n" % self.init)
        self.assertEqual(self.read_init(), b"-- mine\n")

    @python_differs("install-rex-test-rex-candidates")
    def test_a_candidate_is_found(self):
        env = self.no_rex()
        env["REX_CREW_TEST_REX_CANDIDATES"] = self.path("nope") + ":" + \
            os.path.join(os.path.dirname(self.env["REX_BIN"]), "rex-fake")
        self.install(env=env)
        self.assertEqual(SETUP_RE.match(ours(self.read_init().decode("utf-8"))[3]).group("rex"),
                         shlex.split(env["REX_CREW_TEST_REX_CANDIDATES"].split(":")[1])[0])
