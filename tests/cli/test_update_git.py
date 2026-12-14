"""`rex-crew update` in a git checkout, pinned from outside before it is
ported (docs/design/rust-port.md, phase 6, part 2): the refusals, "up to
date", --check and the update itself, the Rex reload (now, or later from a
Rex action), whether Rex runs the rex_crew.lua on disk, the relays' restart
on new code, --json, and the deferred reload's report. Against a throwaway
clone (REX_CREW_TEST_SELF) of a local origin, never this checkout; the
Claude Code plugin and Homebrew have their own tests (test_update.py)."""

import json
import os
import re
import subprocess
import sys
import zlib

from cli.harness import both_paths, python_differs
from cli.test_relay_stop import HOLDER
from cli.test_update import UpdatePluginCase

NOT_THROUGH = "rex-crew: 1 of 1 update(s) didn't go through\n"
NO_ACTIONS = ("  couldn't tell whether Rex runs the current rex_crew.lua: Rex hasn't loaded "
              "rex-crew's actions; run `install.sh --rex`")
RELOADED = "  Rex config reloaded (generation 1), no problems"
SKILLS_NEED = ("  still needs a restart: agents that should use the new skills: a Claude Code, "
               "Codex or OpenCode session loads them when it starts (or /reload-plugins in "
               "Claude Code); `rex-crew update --restart-idle` restarts the idle crew members, "
               "`rex-crew restart NAME` one member, and the leader is restarted by hand")


def fingerprint(data):
    """What rex_crew.lua's fingerprint() makes of a file's bytes."""
    adler = zlib.adler32(data) & 0xffffffff
    return "%04x%04x-%d" % (adler >> 16, adler & 0xffff, len(data))


def token(fp, path):
    """crew_open's keyword for a module that read itself from path."""
    where = re.sub(rb"[^A-Za-z0-9/._~-]", lambda m: b"%%%02X" % m.group(0)[0],
                   path.encode("utf-8")).decode("ascii")
    return "rexcrew-lua:%s@%s" % (fp, where)


class UpdateGitCase(UpdatePluginCase):
    """A throwaway clone of a local origin as the checkout update acts on,
    Rex running the clone's rex_crew.lua (test_update_hosts.py builds on it)."""

    def setUp(self):
        super().setUp()
        self.rex = self.fake_rex()
        self.virtual_clock()
        self.fake_command("claude", {"argv": ["plugin", "list", "--json"], "out": "[]\n"})
        self.env["REX_CREW_TEST_BREW_PREFIXES"] = self.path("no-homebrew")
        self.origin, self.seed = self.path("origin.git"), self.path("seed")
        self.root = self.path("checkout")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.origin], check=True,
                       env=self.env)
        subprocess.run(["git", "init", "-q", "-b", "main", self.seed], check=True, env=self.env)
        self.package(self.seed, "0.4.4")
        self.write(self.seed, "skills/crew-lead/SKILL.md", "one\n")
        self.commit("0.4.4")
        subprocess.run(["git", "clone", "-q", "file://" + self.origin, self.root], check=True,
                       env=self.env, capture_output=True)
        self.env["REX_CREW_TEST_SELF"] = os.path.join(self.root, "bin", "rex-crew")
        self.lua = os.path.join(self.root, "rex", "rex_crew.lua")
        self.loaded()  # Rex runs the clone's rex_crew.lua as it is

    # -- the checkout --------------------------------------------------------

    def write(self, root, rel, data):
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode("utf-8"))

    def commit(self, msg, files=None, root=None):
        root = root or self.seed
        for rel, data in (files or {}).items():
            self.write(root, rel, data)
        self.git(root, "add", "-A")
        self.git(root, "commit", "-qm", msg)
        if root == self.seed:
            self.git(root, "push", "-q", "file://" + self.origin, "main")

    def push(self, msg="0.4.5", files=None):
        """A new commit upstream (bin/rex-crew at 0.4.5 unless files say)."""
        self.commit(msg, files if files is not None else {"bin/rex-crew": 'VERSION = "0.4.5"\n'})

    def head(self, ref="HEAD", root=None):
        return self.git(root or self.root, "rev-parse", ref).strip()

    def short(self, ref="HEAD", root=None):
        return self.head(ref, root)[:7]

    # -- Rex -----------------------------------------------------------------

    def loaded(self, data=None, path=None, keywords=None, source=None):
        """crew_open as Rex lists it: the module read itself from path (the
        clone's rex_crew.lua) when it held data (what is on disk now)."""
        path = path or self.lua
        if data is None:
            with open(path, "rb") as f:
                data = f.read()
        action = {"name": "crew_open", "source": source or path + ":12",
                  "keywords": token(fingerprint(data), path) if keywords is None else keywords}
        self.rex.answers["actions"] = {"actions": [action]}

    def reloads(self):
        return [c["argv"] for c in self.rex_calls() if c["argv"][:2] == ["config", "reload"]]

    def update(self, *args, code=0):
        return self.ok("update", *args) if code == 0 else self.fails("update", *args, code=code)

    def refused(self, why, *args):
        before = self.head()
        r = self.update(*args, code=1)
        self.assertEqual(r.out.splitlines()[0], "rex-crew not updated: " + why)
        self.assertEqual(r.err, NOT_THROUGH)
        self.assertEqual((self.head(), self.reloads()), (before, []))
        return r



@both_paths
class UpdateGitTest(UpdateGitCase):

    # -- refused -------------------------------------------------------------

    def test_not_a_checkout(self):
        plain = self.path("plain")
        self.write(plain, "bin/rex-crew", 'VERSION = "0.4.4"\n')
        self.env["REX_CREW_TEST_SELF"] = os.path.join(plain, "bin", "rex-crew")
        self.refused("%s isn't a git checkout; update rex-crew the way it was installed" % plain)

    def test_inside_another_checkout(self):
        inner = os.path.join(self.root, "vendor", "rc")
        self.write(inner, "bin/rex-crew", 'VERSION = "0.4.4"\n')
        self.env["REX_CREW_TEST_SELF"] = os.path.join(inner, "bin", "rex-crew")
        self.refused("%s is inside the git checkout %s, not one of its own"
                     % (inner, os.path.realpath(self.root)))

    def test_detached_head(self):
        self.git(self.root, "checkout", "-q", "--detach")
        self.refused("%s has no branch checked out (detached HEAD); check one out first"
                     % self.root)

    def test_a_branch_without_upstream(self):
        self.git(self.root, "checkout", "-q", "-b", "pro-wip")
        self.refused("branch pro-wip in %s has no upstream, so there is nothing to pull. Merge "
                     "main into it by hand (git fetch origin && git merge origin/main), then "
                     "run `rex-crew update` again to apply it" % self.root)

    def test_uncommitted_changes(self):
        self.push()
        self.write(self.root, "skills/crew-lead/SKILL.md", "mine\n")
        r = self.refused("%s has uncommitted changes; commit or stash them first:" % self.root)
        # git status --porcelain, stripped: the first line loses its leading space.
        self.assertEqual(r.out.splitlines()[1:], ["M skills/crew-lead/SKILL.md"])

    def test_untracked_files_dont_block(self):
        self.write(self.root, "notes.txt", "mine\n")
        r = self.update()
        self.assertEqual(r.out, "rex-crew is up to date (%s, 0.4.4)\n" % self.short())

    def test_a_fetch_that_fails(self):
        self.git(self.root, "remote", "set-url", "origin", "file://" + self.path("gone.git"))
        r = self.refused_prefix("git fetch origin failed: ")
        self.assertIn("gone.git", r.out)

    def refused_prefix(self, prefix):
        before = self.head()
        r = self.update(code=1)
        self.assertTrue(r.out.startswith("rex-crew not updated: " + prefix), r.out)
        self.assertEqual((r.err, self.head()), (NOT_THROUGH, before))
        return r

    def test_not_a_fast_forward(self):
        self.push()
        self.commit("mine", {"local.txt": "x\n"}, root=self.root)
        self.refused("main has 1 commit(s) that origin/main doesn't: not a fast-forward. "
                     "Merge origin/main by hand, then run `rex-crew update` again to apply it")

    def test_a_refusal_says_when_rex_runs_an_older_module(self):
        self.loaded(b"-- older\n")
        self.git(self.root, "checkout", "-q", "--detach")
        r = self.refused("%s has no branch checked out (detached HEAD); check one out first"
                         % self.root)
        self.assertEqual(r.out.splitlines()[1:], [
            "  note: the rex_crew.lua Rex runs is older than %s; `rex config reload` applies "
            "the file on disk" % self.lua])

    def test_json_of_a_refusal(self):
        self.git(self.root, "checkout", "-q", "--detach")
        r = self.update("--json", code=1)
        self.assertEqual(json.loads(r.out), {
            "host": None, "root": self.root, "status": "refused",
            "reason": "%s has no branch checked out (detached HEAD); check one out first"
                      % self.root, "needs": [], "notes": []})
        self.assertEqual(r.err, NOT_THROUGH)

    # -- up to date ----------------------------------------------------------

    def test_up_to_date(self):
        r = self.update()
        self.assertEqual(r.out, "rex-crew is up to date (%s, 0.4.4)\n" % self.short())
        self.assertEqual((r.err, self.reloads()), ("", []))

    def test_local_commits_only(self):
        self.commit("mine", {"local.txt": "x\n"}, root=self.root)
        r = self.update()
        self.assertEqual(r.out.splitlines()[1:], ["  main has 1 commit(s) not in origin/main"])

    def test_rex_without_rex_crew_actions(self):
        self.rex.answers["actions"] = {"actions": []}
        r = self.update()
        self.assertEqual(r.out.splitlines()[1:], [NO_ACTIONS])

    def test_rex_runs_an_older_module(self):
        self.loaded(b"-- older\n")
        r = self.update()
        self.assertEqual(r.out.splitlines()[1:], [
            "  the rex_crew.lua Rex runs is older than %s, so:" % self.lua, RELOADED])
        self.assertEqual(self.reloads(), [["config", "reload", "--json"]])

    def test_check_only_says_it_would_reload(self):
        self.loaded(b"-- older\n")
        r = self.update("--check")
        self.assertEqual(r.out.splitlines()[1:], [
            "  would reload Rex: the rex_crew.lua Rex runs is older than %s" % self.lua])
        self.assertEqual(self.reloads(), [])

    def test_a_module_from_before_fingerprints(self):
        # The file it came from has them now: Rex hasn't loaded it yet.
        self.write(self.root, "rex/rex_crew.lua", "-- rexcrew-lua fingerprint()\n")
        self.git(self.root, "commit", "-qam", "fp")
        self.git(self.root, "push", "-q")
        self.loaded(keywords="crew project")
        r = self.update()
        self.assertEqual(r.out.splitlines()[1:], [
            "  Rex runs a rex_crew.lua from before this version, so:", RELOADED])
        # It hasn't them either: Rex runs a copy update doesn't refresh.
        other = self.path("rexd", "rex_crew.lua")
        self.write(self.path("rexd"), "rex_crew.lua", "-- rexd's\n")
        self.loaded(keywords="crew project", source=other + ":3")
        r = self.update()
        self.assertEqual(r.out.splitlines()[1:], [
            "  couldn't tell whether Rex runs the current rex_crew.lua: Rex runs an older copy "
            "of rex_crew.lua (%s) that update doesn't refresh" % other])

    def test_a_module_that_couldnt_read_itself(self):
        self.loaded(keywords="rexcrew-lua:none@%s" % self.lua)
        r = self.update()
        self.assertEqual(r.out.splitlines()[1:], [
            "  couldn't tell whether Rex runs the current rex_crew.lua: the rex_crew.lua Rex "
            "loaded couldn't read itself"])

    def test_a_module_rex_loaded_relative_to_its_folder(self):
        # A source below init.lua's folder is relative to it; one that isn't
        # there can't be placed from here.
        self.loaded(keywords="crew project", source="rex-crew/rex/rex_crew.lua:12")
        r = self.update()
        self.assertEqual(r.out.splitlines()[1:], [
            "  couldn't tell whether Rex runs the current rex_crew.lua: Rex runs a rex_crew.lua "
            "from before this version, from rex-crew/rex/rex_crew.lua:12, which can't be found "
            "from here"])

    def test_reload_problems_are_named(self):
        self.loaded(b"-- older\n")
        self.rex.answers["config reload"] = {
            "code": 1, "out": json.dumps({"generation": 2, "diagnostics": [
                {"severity": "error", "message": "rex_crew.lua:3: boom"},
                {"severity": "warning"}]}) + "\n", "err": ""}
        r = self.update()
        self.assertEqual(r.out.splitlines()[2:], [
            "  Rex config reload: rex_crew.lua:3: boom; {'severity': 'warning'}"])
        self.rex.answers["config reload"] = {"code": 1, "out": "", "err": "no config\nat all\n"}
        r = self.update()
        self.assertEqual(r.out.splitlines()[2:], ["  Rex config reload: no config"])

    def test_rex_loads_another_copy(self):
        other = self.path("rexd", "rex_crew.lua")
        self.write(self.path("rexd"), "rex_crew.lua", "-- rexd's\n")
        self.loaded(b"-- older\n", path=self.lua, source=other + ":12")
        r = self.update()
        self.assertEqual(r.out.splitlines()[2:], [
            RELOADED, "  note: Rex loads rex-crew from %s, not from this checkout; update that "
            "copy (rexd?) too" % other])

    def test_another_machines_rex_is_left_alone(self):
        self.loaded(b"-- older\n")
        self.env["REX_SERVER"] = "tcp://10.9.8.7:7000"
        self.rex.answers["whoami"] = {"code": 1, "out": "", "err": "connection refused\n"}
        r = self.update()
        self.assertEqual(r.out.splitlines()[1:], [
            "  couldn't tell whether Rex runs the current rex_crew.lua: REX_SERVER="
            "tcp://10.9.8.7:7000 can't be matched to this machine (no answer from it); "
            "skipped, as it may be another machine's Rex. Run it without REX_SERVER, or there "
            "with `rex-crew update --host HOST`"])
        self.assertEqual(self.reloads(), [])

    def test_the_server_an_action_named_is_checked(self):
        self.loaded(b"-- older\n")
        self.env["REX_CREW_SERVER_INSTANCE"] = "another-instance"
        r = self.update()
        self.assertEqual(r.out.splitlines()[1:], [
            "  couldn't tell whether Rex runs the current rex_crew.lua: the rex CLI reaches "
            "server fake-instance (REX_SERVER=unset), not the one that ran this action "
            "(another-instance); refusing to act on it"])
        self.assertEqual(self.reloads(), [])

    def test_from_an_action_the_reload_comes_later(self):
        self.loaded(b"-- older\n")
        r = self.update("--reload-later")
        self.assertEqual(r.out.splitlines()[1:], [
            "  the rex_crew.lua Rex runs is older than %s, so:" % self.lua,
            "  Rex config: reload scheduled"])
        self.assertEqual(self.reloads(), [])
        self.assertEqual([d["argv"] for d in self.detached()], [["update", "--reload-now"]])
        self.assertEqual(self.read_json(os.path.join(self.state_home, "update-reload.json")),
                         {"scheduled_at": 1767323045.0, "done": False})

    def test_json_up_to_date(self):
        self.loaded(b"-- older\n")
        r = self.update("--json")
        res = json.loads(r.out)
        self.assertEqual(list(res), ["host", "root", "status", "reason", "needs", "notes",
                                     "branch", "upstream", "old", "new", "ahead", "commits",
                                     "files", "old_version", "new_version", "claude_plugin",
                                     "lua", "reload", "stuck_relays"][:len(res)])
        head = self.head()
        self.assertEqual(res, {
            "host": None, "root": self.root, "status": "up to date", "reason": None,
            "needs": [], "notes": [], "branch": "main", "upstream": "origin/main",
            "old": head, "new": head, "ahead": 0, "commits": [], "files": [],
            "old_version": "0.4.4", "new_version": "0.4.4",
            "claude_plugin": {"installed": False},
            "lua": {"stale": True, "why": "the rex_crew.lua Rex runs is older than %s"
                    % self.lua},
            "reload": {"ok": True, "generation": 1, "diagnostics": [], "error": None,
                       "loaded_from": self.lua, "note": None,
                       "why": "the rex_crew.lua Rex runs is older than %s" % self.lua}})

    # -- --check with something new ------------------------------------------

    def test_check_says_what_would_change(self):
        self.push()
        self.push("second", {"skills/crew-lead/SKILL.md": "two\n"})
        before = self.head()
        r = self.update("--check")
        log = self.git(self.root, "log", "--oneline", "--no-decorate", "HEAD..origin/main")
        self.assertEqual(r.out, "rex-crew would update: %s -> %s (0.4.4 -> 0.4.5), 2 commit(s), "
                         "2 file(s)\n%s" % (before[:7], self.short("origin/main"),
                                            "".join("  " + ln + "\n" for ln in
                                                    log.splitlines())))
        self.assertEqual((self.head(), self.reloads()), (before, []))

    def test_check_lists_ten_commits(self):
        for n in range(12):
            self.push("c%d" % n, {"n.txt": "%d\n" % n})
        r = self.update("--check")
        lines = r.out.splitlines()
        self.assertTrue(lines[0].endswith(" (0.4.4), 12 commit(s), 1 file(s)"), lines[0])
        self.assertEqual([ln.split(" ", 3)[-1] for ln in lines[1:]],
                         ["c%d" % n for n in range(11, 1, -1)])

    @python_differs("update-git-not-utf8")
    def test_a_branch_name_that_isnt_utf8(self):
        # git keeps a branch name's bytes (a commit message it re-encodes).
        # macOS can't name a file so: the branch is only in packed-refs.
        git_dir = os.path.join(self.root, ".git")
        packed = os.path.join(git_dir, "packed-refs")
        with open(packed, "rb") as f:  # without its "sorted" header: one more ref
            refs = [ln for ln in f.read().splitlines(True) if not ln.startswith(b"#")]
        with open(packed, "wb") as f:
            f.writelines(refs + [b"%s refs/heads/caf\xe9\n" % self.head().encode()])
        with open(os.path.join(git_dir, "HEAD"), "wb") as f:
            f.write(b"ref: refs/heads/caf\xe9\n")
        self.refused("branch caf\ufffd in %s has no upstream, so there is nothing to pull. "
                     "Merge main into it by hand (git fetch origin && git merge origin/main), "
                     "then run `rex-crew update` again to apply it" % self.root)

    # -- updated -------------------------------------------------------------

    def test_an_update(self):
        self.push("skills", {"skills/crew-lead/SKILL.md": "two\n"})
        old, new = self.head(), self.head(root=self.seed)
        r = self.update()
        self.assertEqual(self.head(), new)
        self.assertEqual(r.out.splitlines(), [
            "rex-crew updated: %s -> %s (0.4.4), 1 commit(s), 1 file(s)" % (old[:7], new[:7]),
            RELOADED, "  relays: no new relay code", SKILLS_NEED])
        self.assertEqual(self.reloads(), [["config", "reload", "--json"]])

    def test_an_update_without_rex(self):
        self.push()
        self.env["REX_BIN"] = self.path("no-rex")
        r = self.update()
        self.assertEqual(r.out.splitlines()[1], "  Rex config reload: [Errno 2] No such file "
                         "or directory: '%s'" % self.path("no-rex"))

    def test_an_update_whose_merge_fails(self):
        self.push("adds", {"notes.txt": "theirs\n"})
        self.write(self.root, "notes.txt", "mine\n")
        before = self.head()
        r = self.update(code=1)
        self.assertTrue(r.out.startswith("rex-crew not updated: git merge --ff-only failed: "
                                         "error: "), r.out)
        self.assertEqual((r.err, self.head(), self.reloads()), (NOT_THROUGH, before, []))

    def test_an_update_from_an_action(self):
        self.push("lua", {"rex/rex_crew.lua": "-- new\n"})
        r = self.update("--reload-later")
        self.assertEqual(r.out.splitlines()[1:], ["  Rex config: reload scheduled",
                                                  "  relays: no new relay code"])
        self.assertEqual(self.reloads(), [])
        self.assertEqual([d["argv"] for d in self.detached()], [["update", "--reload-now"]])

    def test_json_of_an_update(self):
        self.push()
        old, new = self.head(), self.head(root=self.seed)
        r = self.update("--json")
        res = json.loads(r.out)
        self.assertEqual(list(res)[:16], ["host", "root", "status", "reason", "needs", "notes",
                                          "branch", "upstream", "old", "new", "ahead",
                                          "commits", "files", "old_version", "new_version",
                                          "reload"])
        self.assertEqual((res["status"], res["old"], res["new"], res["files"], res["relays"]),
                         ("updated", old, new, ["bin/rex-crew"], []))
        self.assertEqual(res["commits"], [new[:7] + " 0.4.5"])

    # -- relays on new code ----------------------------------------------------

    def hold_relay(self, name):
        lock = os.path.join(self.state_home, "projects", name + ".relay.lock")
        os.makedirs(os.path.dirname(lock), exist_ok=True)
        p = subprocess.Popen([sys.executable, "-c", HOLDER, lock], stdout=subprocess.PIPE,
                             text=True)
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdout.close()))
        self.assertEqual(p.stdout.readline(), "locked\n")

    def relay_log(self, name, *lines):
        with open(os.path.join(self.state_home, "projects", name + ".relay.log"), "a") as f:
            f.writelines(ln + "\n" for ln in lines)

    def test_relays_are_read_for_their_restart(self):
        # (A relay that logs "doesn't load" is stuck, which update also stops:
        # test_relay_stop.py.)
        for name in ("alpha", "gamma", "delta"):
            self.init_crew(name)
        for name in ("alpha", "gamma"):
            self.hold_relay(name)
        self.relay_log("alpha", "2026-01-02T03:04:04Z relay 7: code changed on disk; "
                       "restarting", "2026-01-02T03:04:06Z relay 7: code changed on disk; "
                       "restarting")
        self.relay_log("gamma", "2026-01-02T03:04:04Z relay 8: code changed on disk; "
                       "restarting")  # before this update
        self.push()
        start = self.clock()["mono"]
        r = self.update()
        self.assertIn("  relays: not running delta; restarted alpha; unconfirmed gamma",
                      r.out.splitlines())
        self.assertGreaterEqual(self.clock()["mono"] - start, 25)  # it waited for gamma
        res = json.loads(self.update("--json").out)  # nothing new: no relay wait
        self.assertNotIn("relays", res)

    # -- the deferred reload ---------------------------------------------------

    def test_the_deferred_reload_and_its_report(self):
        report = os.path.join(self.state_home, "update-reload.json")
        self.assertEqual(self.update("--reload-report").out, "{}\n")
        self.write_json(report, {"scheduled_at": 1767323000.0, "done": False})
        start = self.clock()["mono"]
        r = self.update("--reload-now")
        self.assertEqual(r.out, "")
        self.assertGreaterEqual(self.clock()["mono"] - start, 2)
        self.assertEqual(self.reloads(), [["config", "reload", "--json"]])
        done = self.read_json(report)
        self.assertEqual(list(done), ["scheduled_at", "done", "ok", "generation", "diagnostics",
                                      "error", "loaded_from", "note", "done_at"])
        self.assertEqual((done["done"], done["ok"], done["generation"], done["error"]),
                         (True, True, 1, None))
        self.assertEqual(json.loads(self.update("--reload-report").out), done)
        self.assertEqual(self.update("--reload-report").out, json.dumps(done) + "\n")
