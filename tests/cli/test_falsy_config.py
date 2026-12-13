"""What every falsy value ([], {}, "", 0, false, null) of an optional
crew.json section does today, pinned so the native build matches it."""

import unittest

from cli.harness import CliCase

FALSY = ([], {}, "", 0, False, None)


class FalsySectionsTest(CliCase):

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()
        self.base = self.crew_json("demo")
        self.plain = self.ok("brief", "dev", cwd=self.root).out

    def brief_with(self, key, value):
        cfg = dict(self.base)
        cfg[key] = value
        self.write_json(self.home_crew_path("demo"), cfg)
        return self.run_cli("brief", "dev", cwd=self.root)

    def test_lenient_sections_act_as_empty(self):
        for key in ("agents", "layout", "brief"):
            for value in FALSY:
                with self.subTest(key=key, value=value):
                    r = self.brief_with(key, value)
                    self.assertEqual((r.code, r.err), (0, ""), r)
                    if key != "brief":
                        self.assertEqual(r.out, self.plain)

    def test_strict_sections_take_only_an_object_or_a_list(self):
        for key, kind, ok in (("defaults", "an object", {}), ("statusline", "an object", {}),
                              ("crew", "a list", [])):
            for value in FALSY:
                with self.subTest(key=key, value=value):
                    r = self.brief_with(key, value)
                    if value == ok and type(value) is type(ok):
                        if key == "crew":  # valid, but dev is gone
                            self.assertEqual(r.err, "rex-crew: no crew member named 'dev'\n")
                        else:
                            self.assertEqual((r.code, r.err), (0, ""), r)
                        continue
                    self.assertEqual(r.code, 1, r)
                    self.assertEqual(r.err, 'rex-crew: %s: "%s" must be %s\n'
                                     % (self.home_crew_path("demo"), key, kind))

    def test_leader_empty_object(self):
        self.assertEqual(self.brief_with("leader", {}).code, 0)

    @unittest.expectedFailure
    def test_leader_falsy_values(self):
        # Today a falsy "leader" other than {} crashes (AttributeError: '...'
        # object has no attribute 'get'). The expected behaviour is pending a
        # decision; this pins the clean error that defaults/statusline give.
        for value in ([], "", 0, False, None):
            with self.subTest(value=value):
                r = self.brief_with("leader", value)
                self.assertEqual(r.err, 'rex-crew: %s: "leader" must be an object\n'
                                 % self.home_crew_path("demo"))


if __name__ == "__main__":
    unittest.main()
