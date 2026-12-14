"""Golden CLI cases (tests/fixtures/cli/*.json): a crew, a fake Rex tab, and
commands with their exact output, colours and all. Every build must print the
same bytes; the native build's tests replay these files too.

A file:
    {"about": "...",
     "crew": {"name": "demo", "crew": ["dev:claude", ...], "in_repo": true,
              "config": {extra crew.json keys}},
     "tab": {"leader": "idle", "dev": "working", ...},   # states; null: no tab
     "dirs": ["{root}/pkg/web"],                          # folders to make
     "files": {"{root}/.rex-crew/outbox/demo/1.json": {...} | "text"},
     "rex": {"answers": {...}, "remotes": {host: world}},  # merged into the fake Rex
     "env": {...},                                        # for every case
     "cases": [{"name", "args": [...], "env": {...}, "stdin": "..." | null,
                "stdin_json": {...}, "code": 0, "out": "...", "err": "...",
                "known": "KEY"}]}                       # see below
{root}, {state}, {config}, {claude} (CLAUDE_CONFIG_DIR) and {home} stand for
the test's paths; {cli} for the build as it names itself to agents (its path,
quoted for a shell), {bindir} for its folder and {path} for the test's PATH
(so "PATH": "{bindir}:{path}" is a PATH that finds the build). Before the cases
run, `status` writes the snapshot the status line reads, under a virtual
clock that starts at 2026-01-02T03:04:05Z and never moves by itself.

A case with "known": KEY (cli/known_differences.py) pins what only the native
build does: where its command runs on Python it still runs (the cases after
it see the same calls and ids) but isn't compared, nor rewritten below. One
that crashes on Python can leave other files behind: put it last in its file.

To write the expected outputs from bin/rex-crew (and only from it):
    REX_CREW_TEST_WRITE_GOLDEN=1 python3 -m unittest cli.test_golden
Such a run rewrites files and tests nothing: each test ends skipped, saying
how many cases it rewrote.
"""

import json
import os
import shlex
import unittest

from cli import known_differences
from cli.harness import DEFAULT_BIN, CliCase, target, usage_error_key

FIXTURES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "fixtures", "cli")
WRITE = os.environ.get("REX_CREW_TEST_WRITE_GOLDEN") == "1"
BIN = os.path.realpath(DEFAULT_BIN)


class GoldenTest(CliCase):

    def places(self):
        build = os.path.realpath(self.build())
        return {"{root}": self.root, "{state}": self.state_home, "{config}": self.config_home,
                "{claude}": self.env["CLAUDE_CONFIG_DIR"], "{home}": self.home,
                "{cli}": shlex.quote(build), "{bindir}": os.path.dirname(build),
                "{path}": self.env["PATH"]}

    def fill(self, value):
        if isinstance(value, str):
            for k, v in self.places().items():
                value = value.replace(k, v)
            return value
        if isinstance(value, list):
            return [self.fill(v) for v in value]
        if isinstance(value, dict):
            return {k: self.fill(v) for k, v in value.items()}
        return value

    def unfill(self, text):
        for k, v in sorted(self.places().items(), key=lambda kv: -len(kv[1])):
            text = text.replace(v, k)
        return text

    def set_up(self, fx):
        crew = fx["crew"]
        name = crew.get("name", "demo")
        self.root = self.project_dir(name)
        extra = ["--in-repo"] if crew.get("in_repo") else []
        self.ok("init", "--name", name, "--crew", *crew.get("crew", []), *extra, cwd=self.root)
        if crew.get("config"):
            self.edit_crew(name, lambda c: c.update(self.fill(crew["config"])))
        for d in fx.get("dirs", []):
            os.makedirs(self.fill(d), exist_ok=True)
        for path, content in (fx.get("files") or {}).items():
            path = self.fill(path)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(content if isinstance(content, str) else json.dumps(self.fill(content)))
        self.virtual_clock()
        if fx.get("rex"):
            rex = self.fake_rex()
            rex.answers.update(self.fill(fx["rex"].get("answers") or {}))
            rex.remotes.update(self.fill(fx["rex"].get("remotes") or {}))
        if fx.get("tab") is not None:
            blocks = self.crew_tab(name)
            rex = self.fake_rex()
            for member, state in fx["tab"].items():
                rex.blocks[blocks[member]]["status"] = [{"state": state, "updated_at": "1"}]
            self.ok("status", cwd=self.root)

    def run_file(self, path):
        if WRITE and os.path.realpath(target()) != BIN:
            self.fail("REX_CREW_TEST_WRITE_GOLDEN writes the goldens from bin/rex-crew only, "
                      "not from %s" % target())
        with open(path, encoding="utf-8") as f:
            fx = json.load(f)
        self.set_up(fx)
        changed = 0
        for case in fx["cases"]:
            stdin = case.get("stdin")
            if "stdin_json" in case:
                stdin = json.dumps(self.fill(case["stdin_json"]))
            env = dict(fx.get("env") or {}, **(case.get("env") or {}))
            r = self.run_cli(*self.fill(case["args"]), stdin=self.fill(stdin or ""),
                             env=self.fill(env), cwd=self.root)
            got = {"code": r.code, "out": self.unfill(r.out), "err": self.unfill(r.err)}
            known = case.get("known")
            if known is not None:
                known_differences.entry(known)  # a key it doesn't have fails here
                if self.python_differs(known):
                    continue  # what only native prints: not compared, never rewritten
            if WRITE:
                changed += any(case.get(k) != v for k, v in got.items())
                case.update(got)
                continue
            want = {k: case.get(k, "" if k != "code" else 0) for k in got}
            if got["code"] == want["code"] == 2 and want["err"].startswith("usage:"):
                # A usage error: its usage lines and first words (see
                # usage_error_key), not argparse's wording of the rest.
                got["err"], want["err"] = usage_error_key(got["err"]), usage_error_key(want["err"])
            with self.subTest(file=os.path.basename(path), case=case["name"]):
                self.assertEqual(got, want)
        if WRITE:
            if changed:
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(fx, f, indent=1, ensure_ascii=False)
                    f.write("\n")
            self.skipTest("rewrote %d of %d cases in %s" % (changed, len(fx["cases"]),
                                                            os.path.basename(path)))

    def test_there_are_files(self):
        self.assertTrue([n for n in os.listdir(FIXTURES) if n.endswith(".json")])


def _add_tests():
    """One test per file (fresh homes each): test_<file name>."""
    for n in sorted(os.listdir(FIXTURES)):
        if n.endswith(".json"):
            path = os.path.join(FIXTURES, n)
            name = "test_" + n[:-5].replace("-", "_")
            setattr(GoldenTest, name, lambda self, path=path: self.run_file(path))


_add_tests()


if __name__ == "__main__":
    unittest.main()
