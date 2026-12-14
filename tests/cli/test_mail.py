"""`mail`: the read marks it keeps (NAME.mail.json, under the mailbox lock) and
mailboxes of odd shapes. The words it prints are the goldens' (mail.json,
mail-empty.json); this pins the file a native `mail` must write the same way,
since either side reads the other's marks. From MailboxTest
(test_next_reads_one_at_a_time, test_read_by_number_and_history,
test_a_line_cut_short_is_skipped)."""

import json
import os
import unittest

from cli.harness import CliCase, both_paths


def message(seq, text="text", sender="dev", **more):
    return dict({"seq": seq, "id": "id%d" % seq, "at": "2026-01-02T03:%02d:00Z" % (seq % 60),
                 "from": sender, "text": text}, **more)


class MailCase(CliCase):

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()
        self.projects = os.path.join(self.state_home, "projects")
        os.makedirs(self.projects, exist_ok=True)
        self.box = os.path.join(self.projects, "demo.mail.jsonl")
        self.marks_path = os.path.join(self.projects, "demo.mail.json")

    def mailbox(self, *messages, mode="w"):
        with open(self.box, mode + "b") as f:
            for m in messages:
                f.write(m if isinstance(m, bytes) else (json.dumps(m) + "\n").encode("utf-8"))

    def marks(self):
        with open(self.marks_path, encoding="utf-8") as f:
            return f.read()

    def set_marks(self, value):
        with open(self.marks_path, "w", encoding="utf-8") as f:
            f.write(value if isinstance(value, str) else json.dumps(value))

    def mail(self, *args):
        return self.ok("mail", *args, cwd=self.root)

    def taken(self, *args):
        """The number of the message `mail ARGS --json` gives, and how many are left."""
        got = self.mail(*args, "--json").json()
        return (got["message"] or {}).get("seq"), got["unread"]

    def unread(self):
        return [m["seq"] for m in self.mail("--json").json()["messages"]]


@both_paths
class MarksTest(MailCase):

    def test_next_marks_one_at_a_time(self):
        self.mailbox(message(1), message(2), message(3))
        self.assertFalse(os.path.exists(self.marks_path))
        self.mail()            # looking doesn't mark
        self.mail("all")
        self.assertFalse(os.path.exists(self.marks_path))
        self.assertEqual(self.taken("next"), (1, 2))
        # As write_json writes it: indent 2, these keys in this order.
        self.assertEqual(self.marks(), '{\n  "upto": 1,\n  "extra": [],\n  "reads": 1\n}\n')
        self.assertEqual(self.taken("next"), (2, 1))
        self.assertEqual(self.taken("next"), (3, 0))
        self.assertEqual(json.loads(self.marks()), {"upto": 3, "extra": [], "reads": 3})
        before = self.snapshot()
        self.assertEqual(self.taken("next"), (None, 0))
        self.assertUnchanged(before)   # nothing to take: nothing written
        self.assertEqual(os.listdir(self.projects).count("demo.mail.lock"), 1)

    def test_read_out_of_order(self):
        self.mailbox(message(1), message(2), message(3), message(4))
        self.assertEqual(self.taken("read", "3"), (3, 3))
        self.assertEqual(self.marks(), '{\n  "upto": 0,\n  "extra": [\n    3\n  ],\n  "reads": 1\n}\n')
        self.assertEqual(self.taken("read", "#1"), (1, 2))
        self.assertEqual(json.loads(self.marks()), {"upto": 1, "extra": [3], "reads": 2})
        self.assertEqual(self.unread(), [2, 4])
        self.assertEqual(self.taken("read", "id4"), (4, 1))
        self.assertEqual(json.loads(self.marks()), {"upto": 1, "extra": [3, 4], "reads": 3})
        self.assertEqual(self.taken("next"), (2, 0))    # the gap closes: extra folds into upto
        self.assertEqual(json.loads(self.marks()), {"upto": 4, "extra": [], "reads": 4})

    def test_reading_one_again_writes_nothing(self):
        self.mailbox(message(1), message(2))
        self.assertEqual(self.taken("read", "2"), (2, 1))
        before = self.snapshot()
        self.assertEqual(self.taken("read", "2"), (2, 1))
        self.assertEqual(self.taken("read", "id2"), (2, 1))
        self.assertUnchanged(before)
        r = self.fails("mail", "read", "7", cwd=self.root)
        self.assertEqual(r.err, "rex-crew: no message 7 in the mailbox (`rex-crew mail all` "
                                "lists them)\n")
        self.assertUnchanged(before)

    def test_numbers_that_are_missing(self):
        # 2 never arrived (its line was cut short): upto waits at 1.
        self.mailbox(message(1), b'{"seq": 2, "id": "id2", "fr', b"\n", message(3))
        self.assertEqual(self.taken("next"), (1, 1))
        self.assertEqual(self.taken("next"), (3, 0))
        self.assertEqual(json.loads(self.marks()), {"upto": 1, "extra": [3], "reads": 2})
        self.mailbox(message(4), mode="a")
        self.assertEqual(self.taken("next"), (4, 0))
        self.assertEqual(json.loads(self.marks()), {"upto": 1, "extra": [3, 4], "reads": 3})

    def test_other_keys_keep_their_place(self):
        # The relay keeps its last notice in the same file; a newer rex-crew
        # may keep more.
        self.mailbox(message(1), message(2))
        self.set_marks('{"notice": {"at": "2026-01-02T03:00:00Z", "count": 2, "한글": "✓"}, '
                       '"reads": 7, "later": [1.5, null], "upto": 0}')
        self.assertEqual(self.taken("next"), (1, 1))
        self.assertEqual(self.marks(), (
            '{\n  "notice": {\n    "at": "2026-01-02T03:00:00Z",\n    "count": 2,\n'
            '    "한글": "✓"\n  },\n  "reads": 8,\n  "later": [\n    1.5,\n    null\n  ],\n'
            '  "upto": 1,\n  "extra": []\n}\n'))

    def test_marks_past_what_they_should_hold(self):
        self.mailbox(message(1), message(2), message(3), message(6))
        # extra holds numbers at or under upto, twice, out of order.
        self.set_marks({"upto": 1, "extra": [6, 1, 2, 6, 0, -3], "reads": 0})
        self.assertEqual(self.unread(), [3])
        self.assertEqual(self.taken("next"), (3, 0))
        self.assertEqual(json.loads(self.marks()), {"upto": 3, "extra": [6], "reads": 1})
        # upto past the newest message: nothing is unread, nothing is written.
        self.set_marks({"upto": 99})
        before = self.snapshot()
        self.assertEqual(self.taken("next"), (None, 0))
        self.assertEqual(self.taken("read", "3"), (3, 0))
        self.assertUnchanged(before)

    def test_marks_that_cant_be_read_count_as_none(self):
        self.mailbox(message(1), message(2))
        for bad in ("{nope", "", "[1, 2]", '"text"', "7", "null"):
            with self.subTest(marks=bad):
                self.set_marks(bad)
                self.assertEqual(self.unread(), [1, 2])
                self.assertEqual(self.taken("next"), (1, 1))
                self.assertEqual(self.marks(), '{\n  "upto": 1,\n  "extra": [],\n  "reads": 1\n}\n')


@both_paths
class MailboxShapesTest(MailCase):

    def test_lines_that_arent_messages(self):
        self.mailbox(
            message(1, "first"),
            b'{"seq": 2, "id": "id2", "from": "dev", "text": "not UTF-8 \xff"}\n',
            b"\xff\xfe\n",
            b"   \t \n",
            b"\n",
            b'{"seq": 3, "id": "id3", "from": "rev", "text": "crlf"}\r\n',
            b"[4]\n", b'"5"\n', b"6\n", b"null\n", b'{"id": "no seq"}\n',
            b'{"seq": 7.0, "text": "a float"}\n', b'{"seq": true, "text": "a bool"}\n',
            b'{"seq": "8", "text": "a string"}\n', b'{"seq": null}\n',
            b'\xef\xbb\xbf{"seq": 9, "text": "after a byte order mark"}\n',
            b'  {"seq": 10, "id": "id10", "from": "dev", "text": "spaces around"}  \n',
            b'{"seq": 11, "id": "id11", "from": "dev", "text": "no newline at the end"}')
        self.assertEqual([(m["seq"], m["text"]) for m in self.mail("all", "--json").json()],
                         [(1, "first"), (3, "crlf"), (10, "spaces around"),
                          (11, "no newline at the end")])
        self.assertEqual(self.unread(), [1, 3, 10, 11])

    def test_numbers_at_or_under_zero_and_twice(self):
        # Never written by rex-crew; read as Python reads them: a number at
        # or under 0 is never unread, and of two with one number `read` gives
        # the first and both count as read.
        self.mailbox(message(0, "zero"), message(-2, "minus"), message(5, "five"),
                     message(5, "five again"), message(3, "three"))
        rows = self.mail("all", "--json").json()
        self.assertEqual([(m["seq"], m["text"], m["read"]) for m in rows], [
            (-2, "minus", True), (0, "zero", True), (3, "three", False), (5, "five", False),
            (5, "five again", False)])
        self.assertEqual(self.mail("all").lines()[:2], [
            "  #-2   2026-01-02T03:58:00Z dev: minus", "  #0    2026-01-02T03:00:00Z dev: zero"])
        got = self.mail("read", "5", "--json").json()
        self.assertEqual((got["message"]["text"], got["unread"]), ("five", 1))
        self.assertEqual(self.taken("read", "-2"), (-2, 1))
        self.assertEqual(self.unread(), [3])
        self.assertEqual(json.loads(self.marks()), {"upto": 0, "extra": [5], "reads": 1})

    def test_a_long_mailbox(self):
        self.mailbox(*[message(n, "message %d" % n) for n in range(1, 301)])
        self.set_marks({"upto": 290, "extra": [295], "reads": 291})
        self.assertEqual(self.unread(), [291, 292, 293, 294, 296, 297, 298, 299, 300])
        self.assertEqual(self.mail().lines()[1], "  #291  2026-01-02T03:51:00Z dev: message 291")
        self.assertEqual(len(self.mail("all").lines()), 50)   # the last 50, -n's default
        self.assertEqual(len(self.mail("all", "-n", "1000").lines()), 300)

    def test_a_mailbox_that_cant_be_read(self):
        os.mkdir(self.box)
        for args in (["mail"], ["mail", "next"], ["mail", "all", "--json"], ["mail", "read", "1"]):
            with self.subTest(args=args):
                r = self.fails(*args, cwd=self.root)
                self.assertEqual((r.out, r.err), ("", "rex-crew: %s: Is a directory\n" % self.box))

    def test_marks_that_are_a_folder(self):
        self.mailbox(message(1))
        os.mkdir(self.marks_path)
        r = self.fails("mail", "next", cwd=self.root)
        self.assertEqual((r.out, r.err),
                         ("", "rex-crew: %s: Is a directory\n" % self.marks_path))

    def test_the_leaders_mailbox_whoever_asks(self):
        # There is one mailbox, the leader's: a member's pane reads the same.
        self.mailbox(message(1, "for the leader"))
        b = self.crew_tab()
        r = self.ok("mail", "--json", cwd=self.root, env={"REX_BLOCK": b["dev"]})
        self.assertEqual(r.json()["unread"], 1)


if __name__ == "__main__":
    unittest.main()
