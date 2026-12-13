"""The shared golden fixtures (tests/fixtures): pure functions' inputs and the
outputs bin/rex-crew gives, read here and, after the port, by `cargo test`.

pure/NAME.json is {"function", "about", "cases": [{"name", "args", "want"}]};
the case passes when NAME(*args) == want. A few files need an adapter (below).
vt/*.vt are raw `format vt` screens, read as UTF-8 with nothing translated.
"""

import json
import os
import unittest
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FIXTURES = os.path.join(HERE, "fixtures")

os.environ.setdefault("REX_CREW_HOSTS", "")
rc = SourceFileLoader("rexcrew_fixtures", os.path.join(ROOT, "bin", "rex-crew")).load_module()


def load(name):
    with open(os.path.join(FIXTURES, "pure", name + ".json"), encoding="utf-8") as f:
        return json.load(f)


def read_vt(name):
    if name is None:
        return None
    with open(os.path.join(FIXTURES, "vt", name), encoding="utf-8", newline="") as f:
        return f.read()


def program_state(answer, session):
    rex = rc.Rex.__new__(rc.Rex)  # no find_rex(), no subprocess
    rex.block_call = lambda block, method: answer
    return rex.program_state("B", session)


ADAPTERS = {
    "program_state": program_state,
    "prompt_input": None,  # its cases name a screen file: see test_prompt_input
    "cycle": None,         # a file of its own shape: see test_cycle
}


class PureFixturesTest(unittest.TestCase):

    def test_every_table(self):
        names = sorted(n[:-5] for n in os.listdir(os.path.join(FIXTURES, "pure"))
                       if n.endswith(".json"))
        self.assertIn("slugify", names)
        for name in names:
            if name in ADAPTERS and ADAPTERS[name] is None:
                continue
            fixture = load(name)
            self.assertEqual(fixture["function"], name)
            fn = ADAPTERS.get(name) or getattr(rc, name)
            for case in fixture["cases"]:
                with self.subTest(fixture=name, case=case["name"]):
                    self.assertEqual(fn(*case["args"]), case["want"])

    def test_prompt_input(self):
        cases = load("prompt_input")["cases"]
        self.assertGreaterEqual(len(cases), 19)
        for case in cases:
            with self.subTest(case=case["name"]):
                self.assertEqual(rc.prompt_input(read_vt(case["screen"]), case["marker"]),
                                 case["want"])

    def test_every_screen_is_used(self):
        used = {c["screen"] for c in load("prompt_input")["cases"]}
        files = {n for n in os.listdir(os.path.join(FIXTURES, "vt")) if n.endswith(".vt")}
        self.assertEqual(files, used - {None})

    def test_cycle(self):
        fx = load("cycle")

        def rows(spec):
            out = []
            for name, host, session, blocks, is_open in spec:
                r = rc.label_row({"name": name, "crew": [], "config": True}, host)
                r["tab"] = {"session_id": session, "window_id": "w-" + name,
                            "blocks": blocks} if is_open else None
                out.append(r)
            return out

        tabs = rc.tab_order(rows(fx["local"]), rows(fx["remote"]))
        self.assertEqual([r["label"] for r in tabs], fx["order"])
        for case in fx["current_tab"]:
            with self.subTest(case=case["name"]):
                self.assertEqual(rc.current_tab(tabs, *case["args"]), case["want"])
        which = {"all": tabs, "none": [], "first": tabs[:1]}
        for case in fx["cycle_target"]:
            with self.subTest(case=case["name"]):
                tabs_for, direction, current = case["args"]
                self.assertEqual(rc.cycle_target(which[tabs_for], direction, current),
                                 case["want"])


if __name__ == "__main__":
    unittest.main()
