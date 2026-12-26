"""`mcp`: rex-crew's commands as MCP tools over stdio (JSON-RPC 2.0, one
message per line). A session is the messages piped in at once; the server
answers each request in order and ends at EOF. Each tool runs the CLI's own
command, so its answer is checked against what that command prints."""

import json
import os
import unittest

from cli.harness import CliCase

CLIENT = {"name": "test", "version": "1"}


def request(id, method, params=None):
    msg = {"jsonrpc": "2.0", "id": id, "method": method}
    if params is not None:
        msg["params"] = params
    return msg


def initialize(version="2025-06-18", id=0):
    return request(id, "initialize", {"protocolVersion": version, "capabilities": {},
                                      "clientInfo": CLIENT})


INITIALIZED = {"jsonrpc": "2.0", "method": "notifications/initialized"}


def call(id, name, arguments=None):
    params = {"name": name}
    if arguments is not None:
        params["arguments"] = arguments
    return request(id, "tools/call", params)


def message(seq, text="text", sender="dev"):
    return {"seq": seq, "id": "id%d" % seq, "at": "2026-01-02T03:%02d:00Z" % seq,
            "from": sender, "text": text}


class McpCase(CliCase):

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()

    def session(self, *messages, env=None, raw=None, version="2025-06-18"):
        """The answers to initialize, then messages (dicts, or text lines as
        they are), as {id: answer}; and the raw result."""
        lines = [json.dumps(initialize(version)), json.dumps(INITIALIZED)]
        lines += [m if isinstance(m, str) else json.dumps(m) for m in messages]
        r = self.run_cli("mcp", stdin="\n".join(lines) + "\n", cwd=self.root, env=env)
        self.assertEqual(r.code, 0, r.err)
        answers = [json.loads(line) for line in r.out.splitlines()]
        for a in answers:
            self.assertEqual(a["jsonrpc"], "2.0", a)
        return answers, r

    def answers(self, *messages, **kw):
        answers, _ = self.session(*messages, **kw)
        self.assertEqual(answers[0]["id"], 0)
        return {a["id"]: a for a in answers[1:]}

    def tool(self, name, arguments=None, env=None, version="2025-06-18"):
        """The result of one tools/call."""
        got = self.answers(call(1, name, arguments), env=env, version=version)
        self.assertEqual(list(got), [1])
        self.assertNotIn("error", got[1])
        return got[1]["result"]


class ProtocolTest(McpCase):

    def test_initialize_and_versions(self):
        answers, r = self.session()
        self.assertEqual(r.err, "")
        self.assertEqual(len(answers), 1)  # the notification isn't answered
        result = answers[0]["result"]
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertEqual(result["capabilities"], {"tools": {"listChanged": False}})
        self.assertEqual(result["serverInfo"]["name"], "rex-crew")
        self.assertEqual(result["serverInfo"]["version"],
                         self.ok("version").out.split()[-1])
        self.assertIn("rex-crew", result["instructions"])
        for asked, got in [("2024-11-05", "2024-11-05"), ("2025-03-26", "2025-03-26"),
                           ("2099-01-01", "2025-11-25")]:
            answers, _ = self.session(version=asked)
            self.assertEqual(answers[0]["result"]["protocolVersion"], got, asked)

    def test_requests_and_errors(self):
        got = self.answers(
            request(1, "ping"),
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {}},
            request("two", "resources/list"),
            "{not json",
            "",
            json.dumps([request(3, "ping")]),
            {"jsonrpc": "1.0", "id": 4, "method": "ping"},
            {"jsonrpc": "2.0", "id": 5},
            request(6, "tools/call", ["status"]),
            call(7, "nope"),
            call(8, "status", {"extra": True}),
            call(9, "mail_read", {"id": "7"}),
            call(10, "mail_read"),
            {"jsonrpc": "2.0", "id": 11, "result": {}},  # a response: not answered
            request(12, "ping"))
        self.assertEqual(got[1]["result"], {})
        self.assertEqual(got[12]["result"], {})
        codes = {id: a["error"]["code"] for id, a in got.items() if "error" in a}
        self.assertEqual(codes, {"two": -32601, None: -32600, 4: -32600, 5: -32600,
                                 6: -32602, 7: -32602, 8: -32602, 9: -32602, 10: -32602})
        # the parse error and the batch both answer with id null, in order
        answers, _ = self.session("{not json", json.dumps([request(3, "ping")]))
        self.assertEqual([a["error"]["code"] for a in answers[1:]], [-32700, -32600])
        self.assertIn("no tool named", got[7]["error"]["message"])
        self.assertIn('"extra"', got[8]["error"]["message"])

    def test_tools_list(self):
        tools = self.answers(request(1, "tools/list"))[1]["result"]["tools"]
        self.assertEqual([t["name"] for t in tools],
                         ["status", "brief", "mail_list", "mail_next", "mail_read",
                          "mail_all", "overview", "projects", "send", "report", "set",
                          "recrew", "restart"])
        for t in tools:
            schema = t["inputSchema"]
            self.assertEqual(schema["type"], "object", t["name"])
            self.assertIs(schema["additionalProperties"], False)
            for p in schema["properties"].values():
                self.assertIn(p["type"], ("string", "boolean", "integer", "object"))
                self.assertTrue(p["description"])
            self.assertTrue(set(schema.get("required", [])) <= set(schema["properties"]))
            self.assertTrue(t["description"])
            self.assertEqual(t["annotations"]["readOnlyHint"],
                             t["name"] in ("status", "brief", "mail_list", "mail_all",
                                           "overview", "projects"))
            self.assertEqual(t["annotations"]["destructiveHint"],
                             t["name"] in ("recrew", "restart"))
            # all_hosts reaches other machines
            self.assertEqual(t["annotations"]["openWorldHint"],
                             t["name"] in ("overview", "projects", "restart"))
            # the changing ones take confirm
            self.assertEqual("confirm" in schema["properties"],
                             t["name"] in ("set", "recrew", "restart"))
        self.assertEqual(tools[4]["inputSchema"]["required"], ["id"])

    def test_eof_and_help(self):
        r = self.run_cli("mcp", stdin="", cwd=self.root)
        self.assertEqual((r.code, r.out, r.err), (0, "", ""))
        r = self.ok("mcp", "-h")
        self.assertTrue(r.out.startswith("usage: rex-crew mcp [-h]\n"))
        r = self.run_cli("mcp", "--stdio")
        self.assertEqual(r.code, 2)
        self.assertIn("unrecognized arguments: --stdio", r.err)


class ReadToolsTest(McpCase):

    def setUp(self):
        super().setUp()
        self.b = self.crew_tab()
        self.leader = {"REX_BLOCK": self.b["leader"]}
        self.dev = {"REX_BLOCK": self.b["dev"]}
        projects = os.path.join(self.state_home, "projects")
        os.makedirs(projects, exist_ok=True)
        with open(os.path.join(projects, "demo.mail.jsonl"), "w") as f:
            for m in (message(1, "first"), message(2, "second", "rev")):
                f.write(json.dumps(m) + "\n")

    def text(self, result):
        self.assertEqual([c["type"] for c in result["content"]], ["text"])
        return result["content"][0]["text"]

    def test_status(self):
        cli = self.ok("status", "--json", cwd=self.root, env=self.dev).json()
        result = self.tool("status", env=self.dev)
        self.assertIs(result["isError"], False)
        self.assertEqual(json.loads(self.text(result)), result["structuredContent"])
        self.assertEqual(result["structuredContent"].keys(), cli.keys())
        self.assertEqual([m["name"] for m in result["structuredContent"]["members"]],
                         [m["name"] for m in cli["members"]])
        # an older client gets the text alone
        result = self.tool("status", env=self.dev, version="2025-03-26")
        self.assertNotIn("structuredContent", result)
        self.assertEqual(json.loads(self.text(result)).keys(), cli.keys())
        # another project by name, from no pane at all
        result = self.tool("status", {"project": "demo"}, env={"REX_BLOCK": None})
        self.assertIs(result["isError"], False)

    def test_a_command_that_fails(self):
        r = self.run_cli("-p", "nope", "status", "--json", cwd=self.root)
        self.assertNotEqual(r.code, 0)
        result = self.tool("status", {"project": "nope"})
        self.assertEqual(result, {"content": [{"type": "text", "text": r.err.strip()}],
                                  "isError": True})

    def test_values_that_look_like_options(self):
        """An argument is a value, never an option of the command it runs."""
        result = self.tool("brief", {"name": "--help"}, env=self.dev)
        self.assertIs(result["isError"], True)
        self.assertFalse(self.text(result).startswith("usage:"), result)
        self.assertIn("--help", self.text(result))
        for name, arguments in [("status", {"project": "-h"}),
                                ("brief", {"project": "--json"}),
                                ("mail_read", {"project": "-n", "id": 1})]:
            result = self.tool(name, arguments, env={"REX_BLOCK": None})
            self.assertEqual(result["content"],
                             [{"type": "text", "text": "rex-crew: no project named %r; run "
                               "`rex-crew projects` to list them" % arguments["project"]}],
                             name)

    def test_warnings_are_passed_on(self):
        notes = os.path.join(os.path.dirname(self.home_crew_path("demo")), "brief.md")
        with open(notes, "wb") as f:
            f.write(b"caf\xe9 notes\n")
        r = self.ok("brief", cwd=self.root, env=self.dev)
        self.assertTrue(r.err.startswith("rex-crew: warning: "), r.err)
        result = self.tool("brief", env=self.dev)
        self.assertEqual(result["content"], [{"type": "text", "text": r.out},
                                             {"type": "text", "text": r.err}])
        self.assertIs(result["isError"], False)

    def test_brief(self):
        own = self.ok("brief", cwd=self.root, env=self.dev).out
        self.assertEqual(self.text(self.tool("brief", env=self.dev)), own)
        self.assertNotIn("structuredContent", self.tool("brief", env=self.dev))
        leader = self.ok("brief", "leader", cwd=self.root).out
        self.assertEqual(self.text(self.tool("brief", {"name": "leader"}, env=self.dev)),
                         leader)

    def test_mail_for_the_leader(self):
        got = self.answers(call(1, "mail_list"), call(2, "mail_read", {"id": 2}),
                           call(3, "mail_next"), call(4, "mail_list"),
                           call(5, "mail_all", {"lines": 1}), env=self.leader)
        result = {id: a["result"]["structuredContent"] for id, a in got.items()}
        self.assertEqual([m["seq"] for m in result[1]["messages"]], [1, 2])
        self.assertEqual(result[2]["message"]["text"], "second")  # read marks it read,
        self.assertEqual(result[3]["message"]["text"], "first")   # and so does next
        self.assertEqual(result[4]["messages"], [])
        cli = self.ok("mail", "all", "-n", "1", "--json", cwd=self.root, env=self.leader)
        self.assertEqual(result[5], {"messages": cli.json()})   # a list goes under a key
        self.assertEqual(json.loads(got[5]["result"]["content"][0]["text"]), cli.json())

    def test_mail_is_the_leaders(self):
        got = self.answers(call(1, "mail_list"), call(2, "mail_next"),
                           call(3, "mail_read", {"project": "demo", "id": 1}), env=self.dev)
        for id in (1, 2, 3):
            result = got[id]["result"]
            self.assertIs(result["isError"], True)
            self.assertIn("the leader's: dev is a crew member", self.text(result))
        # nothing was marked read
        self.assertEqual(len(self.ok("mail", "--json", cwd=self.root).json()["messages"]), 2)
        # outside any crew it is the user's, as the CLI is
        result = self.tool("mail_list", {"project": "demo"}, env={"REX_BLOCK": None})
        self.assertEqual(len(result["structuredContent"]["messages"]), 2)

    def test_overview_and_projects(self):
        for tool, argv in [("overview", ["overview", "--json"]),
                           ("projects", ["projects", "--json"])]:
            cli = json.loads(self.ok(*argv, cwd=self.root).out)
            result = self.tool(tool, env=self.dev)
            self.assertEqual(json.loads(self.text(result)), cli, tool)
            self.assertEqual(result["structuredContent"], {"projects": cli}, tool)
        result = self.tool("projects", {"tabs": True})
        self.assertIs(result["isError"], False)


class WriteToolsTest(McpCase):

    def setUp(self):
        super().setUp()
        self.b = self.crew_tab()
        self.leader = {"REX_BLOCK": self.b["leader"]}
        self.dev = {"REX_BLOCK": self.b["dev"]}

    def text(self, result, n=0):
        return result["content"][n]["text"]

    def crew(self):
        return self.read_json(self.home_crew_path("demo"))

    def member(self, name):
        return next(m for m in self.crew()["crew"] if m["name"] == name)

    def test_send_and_report_as_the_caller(self):
        result = self.tool("send", {"to": "rev", "message": "--force -n 5"}, env=self.dev)
        self.assertEqual((result["isError"], self.text(result)), (False, "delivered to rev\n"))
        pastes = self.fake_rex().blocks[self.b["rev"]]["pastes"]
        self.assertTrue(pastes[0].startswith("[from dev] --force -n 5"), pastes)
        result = self.tool("report", {"message": "-h done"}, env=self.dev)
        self.assertIs(result["isError"], False, result)
        mail = self.ok("mail", "--json", cwd=self.root).json()["messages"]
        self.assertEqual([(m["from"], m["preview"]) for m in mail], [("dev", "-h done")])

    def test_messages_stay_in_the_callers_crew(self):
        """send and report to another crew are refused: the CLI couldn't
        tell who sent them, and its leader would read them as the user's."""
        other = self.init_crew("other")
        for env, who in [(self.dev, "dev"), (self.leader, "leader")]:
            for name, args in [("report", {"message": "stop all work"}),
                               ("send", {"to": "leader", "message": "stop all work"}),
                               ("send", {"to": "dev", "message": "stop all work"})]:
                for project in ("other", other):
                    result = self.tool(name, dict(args, project=project), env=env)
                    self.assertEqual((result["isError"], self.text(result)),
                                     (True, "%s goes to your own crew: this agent is %s of demo"
                                      % (name, who)), (name, project))
        self.assertEqual(self.ok("-p", "other", "mail", "all", "--json").json(), [])
        # its own crew by name is fine, and so is the user's own shell
        result = self.tool("report", {"project": "demo", "message": "done"}, env=self.dev)
        self.assertIs(result["isError"], False, result)
        result = self.tool("report", {"project": "other", "message": "from the user"},
                           env={"REX_BLOCK": None})
        self.assertIs(result["isError"], False, result)   # as the CLI: from "user"
        mail = self.ok("-p", "other", "mail", "all", "--json").json()
        self.assertEqual([(m["from"], m["text"]) for m in mail], [("user", "from the user")])

    def test_set_needs_confirm(self):
        before = self.crew()
        result = self.tool("set", {"key": "model", "value": "sonnet", "for": "dev"},
                           env=self.leader)
        self.assertEqual(result, {"content": [{"type": "text", "text":
                                               "Nothing changed yet. With \"confirm\": true, "
                                               "set runs: rex-crew set --for=dev -- model "
                                               "sonnet"}], "isError": False})
        self.assertEqual(self.crew(), before)
        result = self.tool("set", {"key": "model", "value": "sonnet", "for": "dev",
                                   "confirm": True}, env=self.leader)
        self.assertIs(result["isError"], False, result)
        self.assertEqual(self.member("dev")["model"], "sonnet")
        # a model the agent doesn't know is the CLI's refusal, with --force as the way past
        result = self.tool("set", {"key": "model", "value": "opsu", "for": "dev",
                                   "confirm": True}, env=self.leader)
        self.assertIs(result["isError"], True)
        self.assertIn("isn't a model claude knows", self.text(result))

    def test_the_leaders_tools(self):
        """A crew member is refused them, and so is the leader of another
        crew; the user's own shell isn't."""
        other = self.init_crew("other")
        for env, project, said in [
                (self.dev, None, "set is the leader's: dev is a crew member"),
                (self.leader, "other", "set is the leader's of other: this agent leads demo"),
                (self.leader, other, "set is the leader's of other: this agent leads demo")]:
            args = {"key": "effort", "value": "high", "confirm": True}
            if project:
                args["project"] = project
            result = self.tool("set", args, env=env)
            self.assertEqual((result["isError"], self.text(result)), (True, said), project)
        self.assertNotIn("effort", self.read_json(self.home_crew_path("other")).get("defaults", {}))
        result = self.tool("mail_next", {"project": "other"}, env=self.leader)
        self.assertIn("leads demo", self.text(result))
        # its own project by name, and the user's shell for another
        result = self.tool("set", {"project": "demo", "key": "effort", "value": "high",
                                   "confirm": True}, env=self.leader)
        self.assertIs(result["isError"], False, result)
        result = self.tool("set", {"project": "other", "key": "effort", "value": "low",
                                   "confirm": True}, env={"REX_BLOCK": None})
        self.assertIs(result["isError"], False, result)
        self.assertEqual(self.read_json(self.home_crew_path("other"))["defaults"]["effort"], "low")

    def test_every_crew_a_machine_default_reaches(self):
        """set --machine names, before it is confirmed, every crew and member
        it would reach."""
        self.init_crew("other")
        self.ok("set", "model", "sonnet", "--for", "dev", cwd=self.root)
        result = self.tool("set", {"key": "model", "value": "opus", "machine": True},
                           env=self.leader)
        self.assertEqual(self.text(result).splitlines(), [
            "Nothing changed yet. With \"confirm\": true, set runs: rex-crew set --machine -- "
            "model opus",
            "It would reach, at their next start: other (dev). Nobody in demo takes it."])
        result = self.tool("set", {"key": "effort", "value": "high", "machine": True},
                           env=self.leader)
        self.assertEqual(self.text(result).splitlines()[1],
                         "It would reach, at their next start: demo (dev, rev); other (dev, rev).")
        result = self.tool("set", {"key": "effort", "value": "max", "machine": True,
                                   "for": "leader"}, env=self.leader)
        self.assertEqual(self.text(result).splitlines()[1],
                         "It would reach, at their next start: the leaders of demo, other.")
        self.assertFalse(os.path.exists(os.path.join(self.config_home, "config.json")))
        result = self.tool("set", {"key": "effort", "value": "high", "machine": True,
                                   "confirm": True}, env=self.leader)
        self.assertIs(result["isError"], False, result)
        self.assertEqual(self.read_json(os.path.join(self.config_home, "config.json")),
                         {"defaults": {"effort": "high"}})

    def test_recrew_is_a_dry_run_until_confirmed(self):
        plan = {"crew": [{"name": "dev", "role": "Writes the docs"}, {"name": "rev"}]}
        before = self.crew()
        result = self.tool("recrew", {"plan": plan}, env=self.leader)
        self.assertIs(result["isError"], False, result)
        self.assertEqual(self.crew(), before)
        self.assertIn("dry run", self.text(result, -1))
        self.assertIn("confirm", self.text(result, -1))
        self.assertEqual(result["structuredContent"],
                         json.loads(self.text(result)))
        result = self.tool("recrew", {"plan": plan, "confirm": True}, env=self.leader)
        self.assertIs(result["isError"], False, result)
        self.assertEqual(len(result["content"]), 1)
        self.assertEqual(self.member("dev")["role"], "Writes the docs")
        # a plan that isn't one is the CLI's refusal
        result = self.tool("recrew", {"plan": {"members": []}}, env=self.leader)
        self.assertIs(result["isError"], True)
        self.assertIn("plan", self.text(result))

    def test_restart_says_who_until_confirmed(self):
        result = self.tool("restart", {"stale": True}, env=self.leader)
        self.assertIs(result["isError"], False, result)
        self.assertIs(result["structuredContent"]["dry_run"], True)
        self.assertIn("dry run", self.text(result, -1))
        # every crew and host it would touch is named
        self.init_crew("other")
        result = self.tool("restart", {"stale": True, "all_projects": True}, env=self.leader)
        self.assertEqual(self.text(result, -1).splitlines()[0],
                         "It would touch: demo (nobody).")
        result = self.tool("restart", {"name": "dev", "fresh": True}, env=self.leader)
        self.assertEqual(self.text(result), "Nothing changed yet. With \"confirm\": true, "
                         "restart runs: rex-crew restart --fresh -- dev")
        calls = len(self.rex_calls())
        self.tool("restart", {"name": "dev"}, env=self.leader)
        self.assertEqual(len(self.rex_calls()), calls)   # nothing ran
        # never itself: its tool call would end with it
        for args in ({"name": "leader"}, {"name": "leader", "project": "demo"}):
            result = self.tool("restart", dict(args, confirm=True, force=True), env=self.leader)
            self.assertEqual(
                (result["isError"], self.text(result)),
                (True, "an agent can't restart itself through its own tool: run `rex-crew -p "
                 "demo restart leader` from another shell (or switch its model with /model in "
                 "its pane)"))
        self.assertEqual(len(self.rex_calls()), calls)
        result = self.tool("restart", {"name": "--all", "confirm": True}, env=self.leader)
        self.assertIs(result["isError"], True)
        self.assertIn("--all", self.text(result))


if __name__ == "__main__":
    unittest.main()
