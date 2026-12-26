---
name: crew-setup
description: Set up, start, or restore a rex-crew agent crew for the current project in Rex. This pane becomes the leader, and crew members (Claude Code, Codex, OpenCode, or another CLI agent) open as panes beside it in the same Rex tab, in auto permission mode. Use it when the user asks to set up a crew or team of agents, add, remove, or change crew members, or bring the crew back after Rex restarted.
---

# Set up a rex-crew crew

rex-crew runs one Rex tab per project: you, the leader, in the left pane and
the crew in panes on the right. The crew is defined in a `crew.json` that no
agent owns, so Claude Code, Codex and OpenCode can all read and change it with
the same `rex-crew` command.

## 1. Check the environment

```sh
rex-crew version && echo "REX_BLOCK=$REX_BLOCK"
```

- If `rex-crew` is missing, run the installer that ships with this skill:
  `<this skill's directory>/../../install.sh --bin`, then try again.
- `REX_BLOCK` must be set: you must be running in a Rex pane. If it is empty,
  you are outside Rex or your tools run outside your pane (OpenCode runs them
  in a background service). Then don't run `up`: tell the user to run
  `rex-crew` (the same as `rex-crew up --lead`) in a terminal of the project,
  or `rex-crew open` to open a new tab with a fresh leader.

## 2. Define the crew

Look for an existing config first:

```sh
rex-crew config 2>/dev/null || echo "no crew yet"
```

If there is none, agree on the crew with the user unless their request already
says it. For each member decide a short name (a-z, 0-9, `-`, `_`), the agent,
a one-line role, and an effort. Then, from the project root:

```sh
rex-crew init --leader claude          # use your own agent: claude, codex or opencode
rex-crew add dev      --agent claude --effort high   --role "Implements features and fixes, with their tests"
rex-crew add reviewer --agent codex  --effort high   --role "Reviews each change cold: reads the diff, runs the tests, reports what it ran"
```

Size and shape the crew by what works for coding agents (sources:
[multi-agent-crews.md](https://github.com/Ashon/rex-crew/blob/main/docs/research/multi-agent-crews.md)):

- **Start small.** Leader, one implementer and one reviewer or tester. Every
  agent multiplies token use, and on coding tasks extra agents mostly add
  coordination, not accuracy.
- **Add a member only for parallel, independent work** with its own area:
  a service, a directory, or a git worktree (`--cwd`). Past three agent
  members (not counting you or plain shells), coordination usually costs
  more than it adds; `add` says so.
- **One writer per change.** Don't split tightly coupled or step-by-step work
  across members. One implementer owns a change end to end, tests and
  review fixes included.
- **Give a second review to a fresh context,** not to the session that wrote
  the change. The reviewer runs the checks itself (tests, an E2E) and shows
  the output.
- **Effort by judgment needed:** high for review and hard implementation,
  medium for routine coding, low for mechanical work (docs, renames,
  chores).

- Agents: `claude`, `codex`, `opencode`, `shell` (a plain terminal for servers
  or logs), or a custom one defined under `"agents"` in crew.json.
- Effort and model: `--effort medium` and `--model sonnet` on `add` (or on
  `init` for the crew default), or later `rex-crew set effort|model VALUE`
  (`--for NAME` or `--for leader`; without it, the crew default for every
  member). Use these rather than `--arg=--effort`, which overrides them.
  The default model is per agent (the leader's agent unless named), so for a
  mixed crew add `rex-crew set model NAME --agent codex`.
- Other extra agent flags: `--arg=--verbose` (repeatable).
- A member can work in a subdirectory or worktree: `--cwd services/api`, or
  an absolute path in another repo.
- `init` makes a home crew by default: `~/.config/rex-crew/crews/NAME/`, outside
  the repo. With `--in-repo` it goes in the project's `.rex-crew/crew.json`
  instead. `rex-crew config --path` shows where `crew.json` lives for either
  kind; `brief.md` sits beside it.
- Project-wide notes for every member go in `"brief"` in crew.json or in
  `brief.md`.
- Keep the crew out of git (a home crew, the default), or put it in the repo
  for the team with `--in-repo` and commit `.rex-crew/crew.json`.
  `rex-crew move --to-repo` / `--to-home` switches an existing crew.

Every agent starts in auto permission mode: Claude Code with
`--permission-mode auto`, Codex with `--approve-for-me`, OpenCode with `--auto`.
Claude Code crew members also start with prompt suggestions off; the leader
keeps them. Change a preset under `"agents"` in crew.json if the user wants otherwise.

## 3. Bring the crew up

```sh
rex-crew up
```

Run `up` itself: `rex-crew` alone is `up --lead`, for a user's plain
terminal, and from your shell it only prints the help. This pane becomes the
leader. Missing crew panes open beside it, each agent
starts with a first prompt that makes it read its brief, and a background
relay starts to deliver messages. Running `up` again only adds what is missing.

Wait about 20 seconds, then check:

```sh
rex-crew status
```

- `blocked` with "trust this folder" or a similar prompt means the agent waits
  for the user in its pane. Ask the user to answer it there. You can't.
- `stopped` means the agent exited. `rex-crew restart NAME` starts it again.
- A Codex member that stays `running` without a state usually shows a startup
  question in its pane (folder trust, hooks, an update). Ask the user to
  answer it there.

Every pane now shows a crew status line under its prompt: here, each member's
state; in a member's pane, its name, role and the leader's state. Claude Code
panes add a second line with the model, effort, context used and directory,
as Claude Code reports them.
In this pane it appears within a few seconds (`up` adds it to the project's
`.claude/settings.local.json`). The user's own `statusLine` command isn't run
there by default; `rex-crew statusline --set-base show` (or `--machine`)
brings it back.

## 4. Tell the user

Say which members are up and what each one does. Tell them how to get back
here after Rex or the computer restarts:

- the crew picker: **Crew: Open Project…** or shift+cmd+k (after
  `rex-crew install-rex`), which lists every crew with its state, or
- a terminal: `rex-crew open PROJECT`

Both open this project's tab, or rebuild it, and resume each agent's session.
**Crew: Next/Previous Project** (no key unless `next_key`/`prev_key` are set)
cycle through crew tabs that are already open: this Mac's, and other hosts' only when
Remote Control is on in the Rex app (otherwise they are skipped, and with
nothing to go to the key says which, so pick one in the sidebar or use
**Crew: Open Project…**).
The picker also lists projects on the other hosts in `rex hosts`, labeled by
host. From a terminal, `rex-crew projects --all-hosts` lists them and
`rex-crew open --host HOST PROJECT` opens one there and switches the Rex app
to it (that needs Remote Control on in Rex). Picking another host's project
in the picker does the same, and says so when the app can't switch.

Then read your own brief with `rex-crew brief leader` and lead the crew as the
crew-lead skill describes. From now on you are the orchestrator: you delegate
every piece of work to the crew and don't do it yourself.

When you plan the crew, cover the roles the work will need (for example
implementation and review), because the leader won't fill the gaps by doing
the work itself. Cover them with as few members as the work allows.

## Changing the crew later

To change a running crew's members or settings, prefer the **crew-recrew**
skill (`rex-crew recrew`): it plans the whole change, asks the user, and
restarts members only once they are idle. For a single quick change:

- Add or change a member: `rex-crew add NAME ...`, then `rex-crew up`.
- Remove one: `rex-crew remove NAME --close`.
- Change effort or model: `rex-crew set effort LEVEL --for NAME` (or `model`),
  then `rex-crew restart NAME` once it's idle (`--force` cuts it off).
- Close every crew pane but keep yours: `rex-crew down`. The relay keeps
  running and stops by itself about a minute after the tab is closed.
- Start a member over in a new session: `rex-crew restart NAME --fresh`.
- Update rex-crew itself: `rex-crew update` (`--restart-idle` also restarts
  idle crew members so they load new skills).
