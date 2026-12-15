"""UTF-8 under any locale (rust-port.md 6.1), as the native build always
works. The frozen Python (REX_CREW_IMPL=python) runs with -X utf8 from both
of the stub's parts, and so does everything it starts itself. Files, pipes,
stdin and stdout are then UTF-8 whatever LC_ALL says. Before, a Korean report under LC_ALL=ko_KR.eucKR or
en_US.ISO8859-1 was filed, then a UnicodeEncodeError while logging it (a retry
filed it twice), and `mail` and `log` couldn't print it."""

import json
import os
import subprocess

from cli.harness import DEFAULT_BIN, CliCase

LOCALES = ("en_US.ISO8859-1", "ko_KR.eucKR")
IMPLS = ({}, {"REX_CREW_IMPL": "python"})  # the native build, the frozen Python
TEXT = "완료: tests ✓ — 테스트 통과"
ROLE = "검토자: 코드 리뷰 ✓"


class Utf8ModeTest(CliCase):

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()
        self.ok("add", "qa", "--agent", "claude", "--role", ROLE, cwd=self.root)
        self.mailbox = os.path.join(self.state_home, "projects", "demo.mail.jsonl")
        self.log = os.path.join(self.state_home, "projects", "demo.log.jsonl")

    def lines(self, path):
        with open(path, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def check_locale(self, locale, run):
        env = {"LC_ALL": locale, "LANG": locale, "LC_CTYPE": locale}
        before = len(self.lines(self.mailbox)) if os.path.exists(self.mailbox) else 0
        r = run(["report", "--from", "dev", TEXT], env)
        self.assertEqual((r.code, r.err), (0, ""), r)
        r = run(["report", "--from", "dev"], env, stdin=TEXT + " (stdin)\n")
        self.assertEqual((r.code, r.err), (0, ""), r)
        texts = [m["text"] for m in self.lines(self.mailbox)[before:]]
        self.assertEqual(len(texts), 2, texts)      # each filed once
        self.assertIn(TEXT, texts[0])
        self.assertIn(TEXT + " (stdin)", texts[1])
        self.assertTrue(any(TEXT in e.get("text", "") for e in self.lines(self.log)))
        for args, shown in ((["mail", "all"], TEXT), (["log"], TEXT), (["brief", "qa"], ROLE)):
            r = run(args, env)
            self.assertEqual((r.code, r.err), (0, ""), (args, r))
            self.assertIn(shown, r.out, (args, r))

    def test_a_korean_report_under_a_locale_that_isnt_utf8(self):
        for impl in IMPLS:
            for locale in LOCALES:
                with self.subTest(impl=impl, locale=locale):
                    self.check_locale(locale, lambda args, env, stdin="": self.run_cli(
                        *args, env=dict(env, **impl), stdin=stdin, cwd=self.root))

    def test_a_direct_run_goes_to_utf8_mode_itself(self):
        # `python3 bin/rex-crew`, no -X utf8.
        def run(args, env, stdin=""):
            full_env = {k: v for k, v in dict(self.env, **dict(env, **impl)).items()
                        if v is not None}
            p = subprocess.run(["python3", DEFAULT_BIN] + args, input=stdin,
                               capture_output=True, text=True, encoding="utf-8",
                               cwd=self.root, env=full_env, timeout=60)
            return type("R", (), {"code": p.returncode, "out": p.stdout, "err": p.stderr})
        for impl in IMPLS:
            for locale in LOCALES:
                with self.subTest(impl=impl, locale=locale):
                    self.check_locale(locale, run)
