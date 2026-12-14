"""`brief`, `log` and `peek` on files and screens the goldens can't hold:
notes and logs that aren't UTF-8, fields of other types, files that can't be
read, and how Python cuts a screen into lines. Their words are the goldens'
(brief-*.json, log*.json). Each crash listed here was a traceback before
phase 2 part 1a."""

import json
import os
import unittest

from cli.harness import CliCase, both_paths


@both_paths
class BriefNotesTest(CliCase):

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()
        self.notes = os.path.join(os.path.dirname(self.home_crew_path("demo")), "brief.md")

    def brief(self, *args):
        return self.ok("brief", *args, cwd=self.root)

    def project_notes(self, *args):
        """What follows "## Project notes", or None without that section."""
        out = self.brief(*args).out
        head, mark, notes = out.partition("\n\n## Project notes\n")
        return notes if mark else None

    def write_notes(self, data):
        with open(self.notes, "wb") as f:
            f.write(data)

    def test_no_notes(self):
        self.assertIsNone(self.project_notes())
        self.assertTrue(self.brief("dev").out.endswith("then end your turn.\n"))
        for empty in (b"", b"\n\n", b" \t\r\n \x0b\x0c\x1c\x1d\x1e\x1f\n", "  　\n".encode()):
            with self.subTest(notes=empty):
                self.write_notes(empty)
                self.assertIsNone(self.project_notes())
        # Not a file: not read.
        os.remove(self.notes)
        os.mkdir(self.notes)
        self.assertIsNone(self.project_notes("dev"))

    def test_notes_are_stripped_as_python_strips(self):
        # str.strip(): every Unicode space, and the separators \x1c-\x1f.
        self.write_notes("   \x1f first   line \n\n  second　\n \x85".encode())
        self.assertEqual(self.project_notes(), "first   line \n\n  second\n")
        self.edit_crew("demo", lambda c: c.update(brief=" from crew.json "))
        self.assertEqual(self.project_notes("dev"),
                         "from crew.json\n\nfirst   line \n\n  second\n")
        os.remove(self.notes)
        self.assertEqual(self.project_notes(), "from crew.json\n")

    def test_line_ends(self):
        # Read as text: \r\n and a lone \r are \n.
        self.write_notes(b"one\r\ntwo\rthree\n\r\nfour\r")
        self.assertEqual(self.project_notes(), "one\ntwo\nthree\n\nfour\n")
        self.write_notes(b"\xef\xbb\xbfafter a byte order mark")
        self.assertEqual(self.project_notes(), "﻿after a byte order mark\n")

    def test_brief_in_crew_json_of_another_type(self):
        for falsy in (None, 0, False, [], {}, ""):
            with self.subTest(brief=falsy):
                self.edit_crew("demo", lambda c: c.update(brief=falsy))
                r = self.brief()
                self.assertEqual(r.err, "")
                self.assertNotIn("## Project notes", r.out)
        # Notes written as a list of lines.
        self.edit_crew("demo", lambda c: c.update(brief=["  one", "", "two \u2713  "]))
        r = self.brief("dev")
        self.assertEqual(r.err, "")
        self.assertTrue(r.out.endswith("\n\n## Project notes\none\n\ntwo \u2713\n"), r)

    def test_a_brief_that_cant_be_used_never_stops_the_brief(self):
        # Every pane is told to run `brief` for its role and protocol.
        path = self.home_crew_path("demo")
        for bad in (5, True, {"a": 1}, 1.5, ["notes", 5], [["notes"]]):
            with self.subTest(brief=bad):
                self.left_out_with(lambda: self.edit_crew("demo", lambda c: c.update(brief=bad)),
                                   '%s: "brief" must be a string or a list of strings' % path)
        # brief.md is still read.
        self.write_notes(b"from the file\n")
        self.left_out_with(lambda: self.edit_crew("demo", lambda c: c.update(brief=5)),
                           '%s: "brief" must be a string or a list of strings' % path, "from the file\n")

    def left_out_with(self, spoil, said, notes=None):
        """After spoil(), each brief is whole: what it is without any notes,
        then the notes that could be used, and one line on stderr about the
        ones that couldn't."""
        self.edit_crew("demo", lambda c: c.update(brief=""))
        kept = None
        if os.path.exists(self.notes):
            os.chmod(self.notes, 0o644)
            with open(self.notes, "rb") as f:
                kept = f.read()
            os.remove(self.notes)
        plain = {args: self.brief(*args).out for args in ((), ("dev",))}
        if kept is not None:
            self.write_notes(kept)
        spoil()
        for args, whole in plain.items():
            r = self.brief(*args)
            self.assertEqual(r.err,
                             "rex-crew: warning: %s; left out of the project notes\n" % said)
            self.assertEqual(r.out, whole if notes is None else
                             whole + "\n## Project notes\n" + notes)

    def test_notes_that_arent_utf8(self):
        self.write_notes(b"caf\xe9 notes\n")
        self.left_out_with(lambda: None, "%s isn't valid UTF-8" % self.notes)
        # What crew.json holds is still there.
        self.left_out_with(lambda: self.edit_crew("demo", lambda c: c.update(brief="kept")),
                           "%s isn't valid UTF-8" % self.notes, "kept\n")

    def test_notes_that_cant_be_read(self):
        if os.geteuid() == 0:
            self.skipTest("root reads everything")
        self.write_notes(b"secret\n")
        self.left_out_with(lambda: os.chmod(self.notes, 0),
                           "%s: Permission denied" % self.notes)

    def test_both_notes_unusable(self):
        path = self.home_crew_path("demo")
        self.write_notes(b"\xff")
        self.edit_crew("demo", lambda c: c.update(brief={"a": 1}))
        r = self.brief("dev")
        self.assertEqual(r.err, "".join(
            "rex-crew: warning: %s; left out of the project notes\n" % said for said in
            ('%s: "brief" must be a string or a list of strings' % path, "%s isn't valid UTF-8" % self.notes)))
        self.assertTrue(r.out.endswith("then end your turn.\n"), r)


@both_paths
class LogFilesTest(CliCase):

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()
        self.log_path = os.path.join(self.state_home, "projects", "demo.log.jsonl")
        os.makedirs(os.path.dirname(self.log_path), exist_ok=True)

    def write_log(self, *lines):
        with open(self.log_path, "wb") as f:
            for line in lines:
                f.write(line if isinstance(line, bytes) else (json.dumps(line) + "\n").encode())

    def entry(self, n, **more):
        return dict({"at": "2026-01-02T03:%02d:00Z" % n, "from": "leader", "to": "dev",
                     "text": "task %d" % n, "status": "delivered"}, **more)

    def test_lines_that_arent_entries(self):
        self.write_log(
            self.entry(1),
            b'{"at": "x", "from": "dev", "to": "rev", "text": "not UTF-8 \xff", "status": "delivered"}\n',
            b"\xff\xfe\xfd\n",
            b"  \t \n",
            b'{"at": "2026-01-02T03:02:00Z", "from": "dev", "to": "leader", "text": "crlf", '
            b'"status": "delivered"}\r\n',
            b"[1]\n", b'"text"\n', b"7\n", b"true\n", b"null\n", b"{}\n",
            b'\xef\xbb\xbf{"text": "after a byte order mark"}\n',
            b'   {"at": "2026-01-02T03:03:00Z", "from": "a", "to": "b", "text": "spaces", '
            b'"status": "delivered"}   \n',
            b'{"at": "2026-01-02T03:04:00Z", "from": "a", "to": "b", "text": "no newline", '
            b'"status": "delivered"}')
        r = self.ok("log", cwd=self.root)
        self.assertEqual(r.lines(), [
            "2026-01-02T03:01:00Z leader -> dev: task 1",
            "2026-01-02T03:02:00Z dev -> leader: crlf",
            " None -> None:   [None: ]",          # {}: an entry with nothing in it
            "2026-01-02T03:03:00Z a -> b: spaces",
            "2026-01-02T03:04:00Z a -> b: no newline"])
        self.assertEqual([e.get("text") for e in self.ok("log", "--json", cwd=self.root).json()],
                         ["task 1", "crlf", None, "spaces", "no newline"])

    def test_text_is_cut_by_characters(self):
        # 120 characters, whatever their width or bytes; the cut one ends in an ellipsis.
        wide = "한" * 121
        marks = "é" * 61          # 122 code points
        self.write_log(self.entry(1, text=wide), self.entry(2, text=marks),
                       self.entry(3, text=" a b c\x1fd\te \n"))
        lines = self.ok("log", cwd=self.root).lines()
        self.assertEqual(lines[0], "2026-01-02T03:01:00Z leader -> dev: " + "한" * 119 + "…")
        self.assertEqual(lines[1], "2026-01-02T03:02:00Z leader -> dev: " + marks[:119] + "…")
        # str.split(): every Unicode space and \x1c-\x1f separate words.
        self.assertEqual(lines[2], "2026-01-02T03:03:00Z leader -> dev: a b c d e")

    def test_many_entries(self):
        self.write_log(*[self.entry(n % 60, text="task %d" % n) for n in range(1, 101)])
        self.assertEqual([l.rsplit(" ", 1)[1] for l in self.ok("log", cwd=self.root).lines()],
                         [str(n) for n in range(81, 101)])
        self.assertEqual(len(self.ok("log", "-n", "1000", cwd=self.root).lines()), 100)
        self.assertEqual(len(self.ok("log", "-n", "-95", cwd=self.root).lines()), 5)
        self.assertEqual(self.ok("log", "-n", "-1000", cwd=self.root).out, "")

    def test_a_log_that_cant_be_read(self):
        os.mkdir(self.log_path)
        for args in (["log"], ["log", "--json"], ["log", "--pending"]):
            with self.subTest(args=args):
                r = self.fails(*args, cwd=self.root)
                self.assertEqual((r.out, r.err),
                                 ("", "rex-crew: %s: Is a directory\n" % self.log_path))

    def test_reading_writes_nothing(self):
        self.write_log(self.entry(1), b"{cut", self.entry(2, status="pending", reason="busy"))
        before = self.snapshot()
        for args in (["log"], ["log", "--json"], ["log", "--pending"], ["brief"], ["brief", "dev"],
                     ["config"], ["config", "--path"], ["projects"], ["projects", "--json"],
                     ["mail"], ["mail", "all"], ["whoami"], ["version"]):
            self.ok(*args, cwd=self.root)
        self.assertUnchanged(before)
        self.assertEqual(self.rex_calls(), [])


@both_paths
class PeekScreenTest(CliCase):

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()
        self.blocks = self.crew_tab()

    def screen(self, text, name="dev"):
        self.fake_rex().blocks[self.blocks[name]]["screen"] = text

    def peek(self, *args):
        return self.ok("peek", *args, cwd=self.root).out

    def test_the_leader_and_an_empty_screen(self):
        self.screen("leader's\n", "leader")
        self.assertEqual(self.peek("leader"), "leader's\n")
        self.screen("")
        self.assertEqual(self.peek("dev"), "\n")
        self.screen("\n \n\t\n")
        self.assertEqual(self.peek("dev", "--compact"), "\n")
        self.assertEqual(self.fails("peek", "user", cwd=self.root).err,
                         "rex-crew: no crew member named 'user'\n")

    def test_lines(self):
        self.screen("\n".join("l%d" % i for i in range(1, 51)))
        self.assertEqual(self.peek("dev").split("\n")[:2], ["l11", "l12"])   # the last 40
        self.assertEqual(self.peek("dev", "-n", "2"), "l49\nl50\n")
        self.assertEqual(self.peek("dev", "--lines=1"), "l50\n")
        self.assertEqual(len(self.peek("dev", "-n", "0").splitlines()), 50)  # 0: all of it
        self.assertEqual(self.peek("dev", "-n", "-48"), "l49\nl50\n")        # all but the first 48
        self.assertEqual(self.peek("dev", "-n", "-50"), "\n")
        self.assertEqual(self.peek("dev", "-n", "500").split("\n")[0], "l1")
        # Blank lines count unless --compact drops them first.
        self.screen("a\n\n\nb\n\nc\n\n\n")
        self.assertEqual(self.peek("dev", "-n", "3"), "b\n\nc\n")
        self.assertEqual(self.peek("dev", "-n", "3", "--compact"), "a\nb\nc\n")

    def test_lines_are_cut_and_trimmed_as_python_does(self):
        # str.splitlines() also cuts at \x0b, \x0c, \x1c-\x1e, \x85, U+2028 and
        # U+2029; rstrip() drops every Unicode space at a line's end, and a
        # line of only those is blank.
        self.screen("a\x0bb\x0cc\x1cd\x1de\x1ef\x85g h i   　\n"
                    "  keeps its indent\t\n  \n\x1f\nend​\n　\n")
        self.assertEqual(self.peek("dev"), "\n".join([
            "a", "b", "c", "d", "e", "f", "g", "h", "i", "  keeps its indent", "", "",
            "end​"]) + "\n")
        self.assertEqual(self.peek("dev", "--compact", "-n", "3"),
                         "i\n  keeps its indent\nend​\n")

    def test_a_block_id_of_another_type(self):
        for bad in (5, True, ["block:x"], {"id": 1}, "", None):
            with self.subTest(block_id=bad):
                self.edit_state("demo", lambda s: s["crew"]["dev"].update(block_id=bad))
                self.assertEqual(self.fails("peek", "dev", cwd=self.root).err,
                                 "rex-crew: dev has no pane yet\n")

    def test_usage(self):
        for args in ([], ["dev", "rev"], ["dev", "-n"], ["dev", "-n", "x"], ["dev", "--json"]):
            with self.subTest(args=args):
                r = self.fails("peek", *args, code=2, cwd=self.root)
                self.assertTrue(r.err.startswith("usage: rex-crew"), r)


@both_paths
class ArgumentsThatArentUtf8Test(CliCase):
    """A name or number with bytes that aren't UTF-8: the usual error, the
    bytes shown as \\udcXX (how Python's argv keeps them)."""

    BAD = b"a\xffb".decode("utf-8", "surrogateescape")
    # -p: refused before anything looks for it (a path can't be followed as
    # text, and nothing rex-crew wrote has such a name).
    NO_PROJECT = "the project's name or path isn't valid UTF-8"

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()
        self.fake_rex()

    def test_names(self):
        for args, err in (
                (["brief", self.BAD], "no crew member named 'a\\udcffb'"),
                (["peek", self.BAD], "no crew member named 'a\\udcffb'"),
                (["mail", "read", self.BAD],
                 "no message a\\udcffb in the mailbox (`rex-crew mail all` lists them)"),
                (["mail", "read", "#" + self.BAD, "--json"],
                 "no message #a\\udcffb in the mailbox (`rex-crew mail all` lists them)"),
                (["-p", self.BAD, "config"], self.NO_PROJECT),
                (["-p", self.BAD, "log"], self.NO_PROJECT),
                (["-p", self.BAD, "statusline"], self.NO_PROJECT)):
            with self.subTest(args=args[:-1]):
                r = self.fails(*args, cwd=self.root)
                self.assertEqual((r.out, r.err), ("", "rex-crew: %s\n" % err))

    def test_a_path(self):
        # Nowhere, or in the crew's own folder (which a path that is UTF-8
        # would find the crew from): refused alike.
        for path in ("/nowhere/" + self.BAD, os.path.join(self.root, self.BAD)):
            for command in (["brief"], ["config", "--path"]):
                with self.subTest(path=path, command=command):
                    r = self.fails("-p", path, *command, cwd=self.root)
                    self.assertEqual((r.out, r.err), ("", "rex-crew: %s\n" % self.NO_PROJECT))

    def test_commands_that_never_look_for_the_project(self):
        self.assertEqual(self.ok("-p", self.BAD, "whoami", cwd=self.root).out,
                         "not a rex-crew pane\n")
        self.assertEqual(self.ok("-p", self.BAD, "version", cwd=self.root).err, "")
        # Claude Code's status line never fails: the info line alone.
        r = self.ok("-p", self.BAD, "statusline", "--claude", "--base", "show",
                    stdin=json.dumps({"model": {"display_name": "Opus"}}), cwd=self.root)
        self.assertEqual(r.err, "")

    def test_a_host(self):
        if self.python_differs("projects-host-not-utf8"):
            r = self.ok("projects", "--host", self.BAD, "--json", cwd=self.root)
            self.assertEqual((r.out, r.err), (
                "[]\n", "rex-crew: skipped a\\udcffb: fake rex: a\\udcffb: host unreachable\n"))
            return
        r = self.fails("projects", "--host", self.BAD, "--json", cwd=self.root)
        self.assertEqual((r.out, r.err), ("", "rex-crew: --host isn't valid UTF-8\n"))

    def test_usage(self):
        for args in (["log", "-n", self.BAD], ["mail", self.BAD],
                     ["projects", "--timeout", self.BAD], ["peek", "dev", "-n", self.BAD]):
            with self.subTest(args=args[:-1]):
                r = self.fails(*args, code=2, cwd=self.root)
                self.assertTrue(r.err.startswith("usage: rex-crew %s " % args[0]), r)
                self.assertIn("a\\udcffb", r.err)


if __name__ == "__main__":
    unittest.main()
