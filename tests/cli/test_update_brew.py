"""`rex-crew update` for a Homebrew install: brew update, brew outdated,
brew upgrade rex-crew and what they say when they fail, pinned before
update joins REX_CREW_PORTED (docs/design/rust-port.md, phase 6). A fake
prefix: Cellar/rex-crew/0.4.4 runs (REX_CREW_TEST_SELF), and opt/rex-crew
already points at 0.4.5, as `brew upgrade` leaves it; the fake brew only
answers. The plugin record's own steps are in test_update.py."""

import json
import os

from cli.harness import both_paths, python_differs
from cli.test_update import UpdatePluginCase

NOT_THROUGH = "rex-crew: 1 of 1 update(s) didn't go through\n"
# The fake Rex lists no rex-crew actions.
LUA_NOTE = ("  note: couldn't tell whether Rex runs the current rex_crew.lua: Rex hasn't loaded "
            "rex-crew's actions; run `install.sh --rex`")
UP_TO_DATE = ["rex-crew 0.4.4 (Homebrew) is up to date", LUA_NOTE]


def outdated(installed=("0.4.4",), current="0.4.5", name="rex-crew"):
    return json.dumps({"formulae": [{"name": name, "installed_versions": list(installed),
                                     "current_version": current}], "casks": []}) + "\n"


NOTHING_NEWER = json.dumps({"formulae": [], "casks": []}) + "\n"


@both_paths
class UpdateHomebrewTest(UpdatePluginCase):

    def setUp(self):
        super().setUp()
        self.rex = self.fake_rex()
        self.virtual_clock()
        self.fake_command("claude", {"argv": ["plugin", "list", "--json"], "out": "[]\n"})
        self.prefix = self.path("homebrew")
        cellar = os.path.join(self.prefix, "Cellar", "rex-crew")
        for v in ("0.4.4", "0.4.5"):
            self.package(os.path.join(cellar, v, "share", "rex-crew"), v)
            os.makedirs(os.path.join(cellar, v, "bin"), exist_ok=True)
            with open(os.path.join(cellar, v, "bin", "rex-crew"), "w") as f:
                f.write('VERSION = "%s"\n' % v)
        os.makedirs(os.path.join(self.prefix, "opt"))
        os.symlink(os.path.join("..", "Cellar", "rex-crew", "0.4.5"),
                   os.path.join(self.prefix, "opt", "rex-crew"))
        self.share = os.path.join(self.prefix, "opt", "rex-crew", "share", "rex-crew")
        self.env["REX_CREW_TEST_SELF"] = os.path.join(cellar, "0.4.4", "bin", "rex-crew")

    def brew(self, update=None, answer=None, upgrade=None):
        """The fake brew's answers: each a rule's {"code", "out", "err"}."""
        self.fake_command("brew", dict({"argv": ["update"]}, **(update or {})),
                          dict({"argv": ["outdated"]}, **(answer or {"out": outdated()})),
                          dict({"argv": ["upgrade"]}, **(upgrade or {})))

    def brew_calls(self):
        return [c["argv"] for c in self.calls("brew")]

    def test_up_to_date(self):
        self.brew(answer={"out": NOTHING_NEWER})
        r = self.ok("update")
        self.assertEqual(r.lines(), UP_TO_DATE)
        self.assertEqual(self.brew_calls(), [["update", "--quiet"],
                                             ["outdated", "--json=v2", "rex-crew"]])

    def test_check_says_what_would_come(self):
        self.brew()
        r = self.ok("update", "--check")
        self.assertEqual(r.out, "rex-crew would update (Homebrew): 0.4.4 -> 0.4.5\n")
        self.assertEqual(self.brew_calls(), [["update", "--quiet"],
                                             ["outdated", "--json=v2", "rex-crew"]])

    def test_an_upgrade(self):
        self.brew()
        r = self.ok("update")
        self.assertEqual(r.lines(), [
            "rex-crew updated by Homebrew: 0.4.4 -> 0.4.5",
            "  Rex config reloaded (generation 1), no problems",
            "  note: Rex hasn't loaded rex-crew's actions; run `install.sh --rex`",
            "  relays: no new relay code"])
        self.assertEqual(self.brew_calls(), [["update", "--quiet"],
                                             ["outdated", "--json=v2", "rex-crew"],
                                             ["upgrade", "rex-crew"]])
        self.assertEqual(r.err, "")

    def test_an_upgrade_as_json(self):
        self.brew()
        r = self.ok("update", "--json")
        got = r.json()
        self.assertEqual((got["install"], got["status"], got["root"], got["old_version"],
                          got["new_version"]),
                         ("homebrew", "updated", self.share, "0.4.4", "0.4.5"))

    def test_a_tap_formula_and_its_last_version(self):
        self.brew(answer={"out": outdated(("0.4.2", "0.4.4"), "0.5.0",
                                          name="ashon/tap/rex-crew")})
        r = self.ok("update", "--check")
        self.assertEqual(r.out, "rex-crew would update (Homebrew): 0.4.4 -> 0.5.0\n")
        for entry, line in (({"name": "rex-crew"}, "? -> ?"),
                            ({"name": "other"}, None),
                            ({"name": "rex-crew", "installed_versions": [],
                              "current_version": ""}, "? -> ?")):
            with self.subTest(entry=entry):
                self.brew(answer={"out": json.dumps({"formulae": [entry]})})
                r = self.ok("update", "--check")
                self.assertEqual(r.lines(), UP_TO_DATE if line is None
                                 else ["rex-crew would update (Homebrew): %s" % line])

    def test_a_failed_brew_update_is_a_note(self):
        self.brew(update={"code": 1, "err": "Error: no network\nmore\n"},
                  answer={"out": NOTHING_NEWER})
        r = self.ok("update")
        self.assertEqual(r.lines(), [
            "rex-crew 0.4.4 (Homebrew) is up to date",
            "  note: `brew update` failed (Error: no network); checked against what Homebrew "
            "already knew", LUA_NOTE])
        self.brew(update={"code": 7}, answer={"out": NOTHING_NEWER})
        r = self.ok("update")
        self.assertIn("`brew update` failed (exit status 7)", r.out)

    def test_brew_outdated_that_fails(self):
        for answer, why in (({"code": 1, "err": "Error: broken\n"}, "Error: broken"),
                            ({"code": 3}, "exit status 3"),
                            ({"out": "not json\n"}, "exit status 0"),
                            ({"out": "[1]\n", "err": "odd\n"}, "odd")):
            with self.subTest(answer=answer):
                self.brew(answer=answer)
                r = self.fails("update", code=1)
                self.assertEqual(r.out, "rex-crew not updated: `brew outdated rex-crew` "
                                        "failed: %s\n" % why)
                self.assertEqual(r.err, NOT_THROUGH)
                self.assertNotIn(["upgrade", "rex-crew"], self.brew_calls())

    @python_differs("update-brew-answer")
    def test_an_outdated_answer_of_another_shape(self):
        for formulae in ("rex-crew", {"name": "rex-crew"}, ["rex-crew"]):
            with self.subTest(formulae=formulae):
                self.brew(answer={"out": json.dumps({"formulae": formulae})})
                r = self.fails("update", code=1)
                self.assertEqual(r.out, "rex-crew not updated: `brew outdated rex-crew`'s "
                                        "answer isn't understood\n")

    def test_brew_upgrade_that_fails(self):
        for upgrade, why in (({"code": 1, "err": "Error: locked\nmore\n"}, "Error: locked"),
                             ({"code": 1, "out": "Warning: odd\n"}, "Warning: odd"),
                             ({"code": 5}, "exit status 5")):
            with self.subTest(upgrade=upgrade):
                self.brew(upgrade=upgrade)
                r = self.fails("update", code=1)
                self.assertEqual(r.out, "rex-crew not updated: `brew upgrade rex-crew` "
                                        "failed: %s\n" % why)
                self.assertEqual(r.err, NOT_THROUGH)

    @python_differs("update-brew-action-build")
    def test_an_action_leaves_the_build_to_a_terminal(self):
        # The formula compiles at install: past a Rex action's deadline, and
        # brew killed mid-build leaves no rex-crew on PATH.
        self.brew()
        r = self.fails("update", "--reload-later", code=1)
        self.assertEqual(r.out, "rex-crew not updated: the new version builds from source (a "
                                "minute or more), longer than a Rex action waits; run "
                                "`rex-crew update` in a terminal on that Mac\n")
        self.assertEqual(r.err, NOT_THROUGH)
        self.assertEqual(self.brew_calls(), [["update", "--quiet"],
                                             ["outdated", "--json=v2", "rex-crew"]])
        r = self.ok("update", "--reload-later", "--check")
        self.assertEqual(r.out, "rex-crew would update (Homebrew): 0.4.4 -> 0.4.5\n")

    def test_a_rex_crew_before_homebrews_on_path(self):
        self.brew(answer={"out": NOTHING_NEWER})
        early = self.path("early-bin")
        os.makedirs(early)
        checkout = self.path("checkout", "bin", "rex-crew")
        os.makedirs(os.path.dirname(checkout))
        with open(checkout, "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(checkout, 0o755)
        os.symlink(checkout, os.path.join(early, "rex-crew"))
        self.env["PATH"] = early + os.pathsep + self.env["PATH"]
        r = self.ok("update")
        link = os.path.join(early, "rex-crew")
        self.assertEqual(r.lines()[1:], [
            "  note: %s (%s) comes before Homebrew's rex-crew on PATH, so shells and agents "
            "run that one; remove it to use Homebrew's: `rm %s` (or `install.sh --uninstall` "
            "in that checkout, which also removes its skill links and plugin)"
            % (link, os.path.realpath(checkout), link), LUA_NOTE])
