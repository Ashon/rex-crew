# rex-crew

Run a crew of coding agents in Rex, one tab per
project. The session you chat with is the leader, on the left. Crew members run
in terminal panes beside it: Claude Code, Codex, OpenCode, a plain shell, or any
CLI agent you define. Every agent starts in auto permission mode. When Rex or
the computer restarts, one command or palette entry brings the tab back and
resumes each agent's session.

```
┌──────────────────────────┬──────────────────────────┐
│ leader (claude)          │ backend (codex)          │
│                          ├──────────────────────────┤
│ you talk to this one     │ frontend (claude)        │
│                          ├──────────────────────────┤
│                          │ reviewer (opencode)      │
└──────────────────────────┴──────────────────────────┘
               one Rex tab for the project
```

The crew is described in a `crew.json` that no agent owns. By default it is a
home crew, kept outside the project in `~/.config/rex-crew/crews/NAME/`, so
the crew doesn't have to live in the repo: an open source project, or your own
setup for a shared one. `rex-crew init --in-repo` keeps it in the project's
`.rex-crew/crew.json` instead. Claude Code, Codex and OpenCode all set up and
drive the crew with the same `rex-crew` command, so the config doesn't depend
on which agent leads.

## Install

Requirements: macOS on Apple silicon, Rex 1.0.1 or later, and the agents you
want to use. `rex-crew` is one native program: Homebrew's comes built, and a
git checkout builds it with `cargo` (install Rust from
[rustup.rs](https://rustup.rs)). No Python is needed.

### With Homebrew

```sh
brew install ashon/tap/rex-crew
rex-crew install-rex && rex config reload    # the Crew: actions and keys in Rex
claude plugin marketplace add "$(brew --prefix)/opt/rex-crew/share/rex-crew"
claude plugin install rex-crew@rex-crew      # the skills, in Claude Code
```

The formula puts `rex-crew` on PATH and the rest (`rex/`, the skills, the
plugin manifests) in `$(brew --prefix)/opt/rex-crew/share/rex-crew`, a path
that stays the same across upgrades; Rex's `init.lua` and the plugin point
there. `install.sh` in that folder does the same steps (and links the skills
for Codex and OpenCode) without linking a command. Update with `rex-crew
update` or `brew upgrade rex-crew` (see [Updating](#updating)).

**Moving from a git checkout.** In the checkout, run `./install.sh
--uninstall` (it removes the `~/.local/bin/rex-crew` link, the skill links,
the Claude Code plugin and its marketplace, and the `init.lua` lines), then
install with Homebrew as above. A leftover `~/.local/bin/rex-crew` comes
before Homebrew's on PATH and hides it: `rex-crew update` and `install.sh`
point it out, and `rm ~/.local/bin/rex-crew` removes it. Until then, a
checkout's `rex-crew update` keeps the checkout current and says Homebrew's is
installed too.

### From a git checkout

```sh
git clone https://github.com/Ashon/rex-crew.git ~/git/rex-crew && ~/git/rex-crew/install.sh
```

Keep the clone where it is: the command, the skills, the Claude Code plugin and
Rex's `init.lua` all point into it. If you move it, run `install.sh` again from
the new place.

With no options, `install.sh` does all of this. Running it again is safe: it
updates what is already there. A step that fails is reported, the others still
run, and the exit status is 1. The first step builds the native `rex-crew`
(`rust/install-native`: `cargo build --release --locked`, then the result is
checked and renamed into `libexec/`), so the clone needs `cargo` (also found
in `~/.cargo/bin`).

| Option | What it does |
| --- | --- |
| `--native` | Builds the native `rex-crew` into `libexec/rex-crew-native` with `cargo` (`--rex` does it first when it is missing) |
| `--bin` | Links `rex-crew` into `~/.local/bin` (set `REX_CREW_BIN_DIR` to change it): to the native build when there is one, which starts faster, else to `bin/rex-crew` (run `--bin` again after a build) |
| `--skills` | Links the skills into `~/.agents/skills`, where Codex and OpenCode find them |
| `--claude` | Adds this folder as a Claude Code plugin marketplace and installs `rex-crew@rex-crew` |
| `--rex` | Adds the **Crew: Open Project…** picker (shift+cmd+k), **Crew: Next/Previous Project** (no key unless you set one) and session resume rules to Rex's `init.lua` |
| `--uninstall` | Removes all of the above. Home crews and project `.rex-crew/` folders are kept |

### Updating

```sh
rex-crew update                  # pull and apply
rex-crew update --check          # say what would change; change nothing
rex-crew update --restart-idle   # also restart this project's idle crew members
rex-crew update --all-hosts      # this machine and every other host
```

Installed with Homebrew, `rex-crew update` runs `brew update` and `brew
upgrade rex-crew` (`--check` only asks `brew outdated`), then does the same as
after a pull: reloads Rex, brings the plugin in step, checks the relays and,
with `--restart-idle`, restarts idle members when the skills changed. After a
plain `brew upgrade rex-crew`, run `rex-crew update` once to apply it (or
`rex config reload`). The rest of this section is about git checkouts; the
Rex reload and server rules apply to both.

`rex-crew update` pulls the checkout rex-crew runs from (fast-forward only),
reloads Rex's config, brings the Claude Code plugin's recorded version in step,
and confirms from their logs that the relays restarted on the new code. Rex
never reloads its config on its own, so after a plain `git pull` run
`rex config reload` yourself. With nothing to pull (or, under Homebrew,
nothing newer), `update` still brings the plugin's recorded version in step
when it differs from this version's, and reloads
Rex when the `rex_crew.lua` Rex says it loaded (by its full path) differs
from that file on disk (after a local commit, a pull by hand or a branch
switch), and only then, since a reload cancels any action running at that
moment. When it can't tell which file Rex runs, or Rex runs an older copy
that `update` doesn't refresh, it only says so. `--check` says it would
reload; a refusal only notes it, and `rex config reload` applies the file.
With `REX_SERVER` set to an address that isn't this machine's Rex, `update`
doesn't reload it and says so (use `--host` for another machine). A unix
socket or a loopback address (`localhost`, `127.x`, `::1`) counts as this
machine.

- **Skills.** Claude Code reads the plugin from the checkout, and every agent
  loads skills when its session starts (or with `/reload-plugins` in Claude
  Code). When skills changed, `--restart-idle` restarts this project's idle
  crew members (`--all-projects` for every project on this machine); it
  never restarts the leader or a busy member. Restart the leader by hand.
- **Other hosts.** `--host HOST` (repeatable; `local` is this machine) or
  `--all-hosts` (`rex hosts`, or `$REX_CREW_HOSTS`) runs the update there
  through that host's **Crew: Update rex-crew** action (`crew_update`), with
  `--timeout` seconds per host (default 240). A host's first update to this
  version has to be done by hand, since its Rex needs the action first.
  When an action runs rex-crew (this one, the palette actions or the cycling
  keys), it talks only to the Rex server that ran the action, and refuses if
  its environment points at another one. Background processes it starts
  (a relay, a refresh) keep only that server's address, so they still work
  after Rex restarts.
- **Refusals.** It changes nothing when the checkout has uncommitted changes
  to tracked files, is on a branch without an upstream (merge `main` by
  hand, then run `rex-crew update` to apply it), has a detached HEAD, or has
  history that diverged from its upstream.
- **Native build.** The checkout's native build (`libexec/rex-crew-native`,
  from `rust/install-native`) is built again when it is stale: the update
  touched `rust/`, it is older than a file it is built from (after a pull by
  hand), it reports another version, or it is missing; `--check` says it
  would. This needs `cargo`
  (`~/.cargo/bin` is tried too). The old build is never removed: only the
  new one, renamed over it, replaces it. A build that fails or takes over 900
  seconds leaves the old one in use and `update` exits 1; the next update,
  finding it still stale, builds it again. From a Rex action (**Crew: Update
  rex-crew**), which can't wait for cargo, the new one is built in the
  background (its output in `native-build.log` in rex-crew's state folder)
  while the old one stays in use. Without any build, `rex-crew` can't run
  at all: run `rust/install-native` (or `./install.sh --native`) in the
  checkout.
- **Git.** Hooks in the checkout run as with a normal `git merge`. The update
  never prompts: git gets no terminal, and ssh runs in batch mode (unless you
  set your own ssh command), so a key that needs a passphrase makes it fail
  instead of asking.

Running relays pick up the new `rex-crew` by themselves, once it compiles
and runs `version` (see
[How it works](#how-it-works)). A relay started by a version before 0.3.0
needs one manual restart: stop it (its pid is in
`~/.local/state/rex-crew/projects/NAME.relay.log`), and the next `rex-crew
status` starts a new one.

In Claude Code you can also install just the plugin from the clone:
`claude plugin marketplace add ~/git/rex-crew` and then
`claude plugin install rex-crew@rex-crew`. The skills need the `rex-crew`
command, so run `install.sh --bin` too, or let the crew-setup skill do it.

Codex can also install the plugin from this folder: it holds a Codex plugin
(`.codex-plugin/plugin.json`) and a marketplace (`.agents/plugins/marketplace.json`).

### What it changes on your machine

`install.sh`:

- `--native`: runs `rust/install-native`, which builds with `cargo` into the
  clone's `rust/target/` and installs the result as
  `libexec/rex-crew-native` (git ignores both).
- `--bin`: a link `~/.local/bin/rex-crew` to `bin/rex-crew` in the clone.
- `--skills`: links `~/.agents/skills/crew-setup`, `crew-lead` and
  `crew-recrew` to `skills/` in the clone.
- `--claude`: runs `claude plugin marketplace add` (or `marketplace update
  rex-crew`) and `claude plugin install rex-crew@rex-crew`, which add the
  marketplace and the plugin to your Claude Code plugin settings (user scope).
  If a `rex-crew` marketplace already points at another folder, such as the
  clone's old place, it is pointed at this clone (removed and added again if
  need be).
- `--rex`: runs `rex-crew install-rex`. It adds a block of lines, each marked
  `-- rex-crew: managed line`, to the end of Rex's `init.lua` (`$REX_CONFIG`,
  else `~/.config/rex/init.lua`). They load `rex/rex_crew.lua` from the clone
  and pass it the path of `rex`; the `python = ...` that versions before 0.6.0
  wrote there is dropped, and ignored while it is still there. Before the first change the
  file is saved as `init.lua.rex-crew.bak`; an existing backup is never
  overwritten. It refuses to change an `init.lua` that `rex config check`
  already finds errors in, checks the result and puts the file back if that
  fails, and runs `rex config reload` when the file changed (not with
  `--no-reload`). `rex` needn't be on PATH: rex-crew also looks for it in the
  Rex app. An install by an older version (`~/.config/rex/rex_crew.lua` and
  its line) is replaced.
- `--uninstall`: removes the links, and the Claude Code plugin and
  marketplace, only when they belong to this clone (a link pointing at another
  checkout, or a marketplace from another folder that still exists, stays).
  It also runs `rex-crew install-rex --uninstall`, which removes the
  `init.lua` lines whichever checkout they load, and only those lines.

If the clone moves or its `rex/` folder breaks, the rest of your `init.lua`
still loads. Rex can't log from a config file, so the **Crew: Open Project…**
entry stays in the palette and running it shows the error, and `rex-crew
status` prints a warning. Run `install.sh` again from the clone's new place.

Using rex-crew:

- State lives in `~/.local/state/rex-crew` (`$REX_CREW_HOME` or
  `$XDG_STATE_HOME` to change it): the project list, each project's panes and
  sessions, the message log and the relay's log.
- A home crew lives in `~/.config/rex-crew/crews/NAME/` (`$REX_CREW_CONFIG_HOME`
  or `$XDG_CONFIG_HOME` to change it): `crew.json` and `brief.md` if you write
  one. The project only gets `.rex-crew/outbox/PROJECT/` for queued messages,
  with a `.gitignore` of `*`, so git shows nothing.
- `$REX_CREW_HOSTS` (labels or addresses, separated by commas or spaces)
  replaces `rex hosts` as the list of other hosts for `projects --all-hosts`,
  the picker and cycling. Set but empty, it means no other hosts.
- A repo crew (`init --in-repo`) keeps `crew.json`, a `.gitignore`, `outbox/`
  and `brief.md` in the project's `.rex-crew/`.
- When the leader or a member is Claude Code, `up` and `open` add a
  `statusLine` to the project's `.claude/settings.local.json`, and add that file
  to `.git/info/exclude` when nothing ignores it yet. `rex-crew statusline
  --remove` takes the `statusLine` out.
- A small relay process runs in the background for each project (`rex-crew
  relay`), started by `up`, `open`, `send` and `status`. It stops by itself
  about a minute after the project's tab is closed.
- Agents start in auto permission mode: Claude Code with `--permission-mode
  auto`, Codex with `--approve-for-me` and network access in its workspace
  sandbox (`-c sandbox_workspace_write.network_access=true`), OpenCode with
  `--auto`. [Agent presets](#agent-presets) shows how to change them.

### The Rex part with rexd

[rexd](https://github.com/tornikegomareli/rexd) can install the Rex part
instead of `install.sh --rex`, from `rex-plugin.toml`:

```sh
rexd install Ashon/rex-crew
```

That only sets up the **Crew: Open Project…** action and the resume rules. The
`rex-crew` command, the skills and the Claude Code plugin still come from
`install.sh`:

```sh
git clone https://github.com/Ashon/rex-crew.git ~/git/rex-crew && ~/git/rex-crew/install.sh --bin --skills --claude
```

rexd keeps its own copy of the repository, which has no native build (rexd
runs no `cargo`), so the Rex part runs the `rex-crew` that `install.sh --bin`
or Homebrew installed (`~/.local/bin/rex-crew`, else Homebrew's). To name
another, set the plugin's option:
`rexd set ashon.rex-crew cli=$HOME/git/rex-crew/bin/rex-crew`.
Use one of rexd and `--rex`. If both load it, the first one wins and the second
does nothing.

## Quick start

Ask your agent, in a Rex pane in the project:

> Set up a crew: a claude member to implement, and a codex reviewer that runs
> the tests.

The agent runs the **crew-setup** skill (`/rex-crew:crew-setup` in Claude
Code). Or do it yourself:

```sh
cd ~/src/myapp
rex-crew init --leader claude      # a home crew; --in-repo puts it in .rex-crew/
rex-crew add dev      --agent claude --effort high --role "Implements features and fixes, with their tests"
rex-crew add reviewer --agent codex  --effort high --role "Reviews each change cold and runs the tests"
rex-crew                # from a plain shell: open the crew, then start the leader here
```

`rex-crew` alone is `rex-crew up --lead` (`rex-crew -p PROJECT` for a crew
of another directory); `rex-crew -h` is the help. Outside Rex it says to use
`rex-crew open`, and in a directory with no crew, how to set one up. It does
that only from a plain terminal: from an agent's shell (no terminal) or a pane
rex-crew started, it prints the help instead, so an agent can't start a second
leader by typing it.

Start small, as above. On coding work extra agents mostly add coordination
and tokens, not accuracy; add a member for work that runs in parallel in its
own area, and expect `add` to say so past three agent members (the leader
and plain shells don't count). The evidence is in
[docs/research/multi-agent-crews.md](docs/research/multi-agent-crews.md).

From an agent already running in the pane, `rex-crew up` (not `rex-crew`
alone) makes that agent the leader.

Each member starts with a prompt to run `rex-crew brief NAME`, which tells it
its role, the other members, and how to report back.

## After Rex restarts

Rex restores tabs and panes, and resumes agents that it knows how to resume.
To get a project's tab in shape, or rebuild it if it is gone:

- the crew picker: **Crew: Open Project…** (shift+cmd+k, Shift-Cmd-K), then
  pick the project, or
- a terminal: `rex-crew open myapp` (`rex-crew projects` lists them).

The picker lists every crew project, this machine's and other hosts', with
how each is doing: `2 working · 1 blocked`, `closed` (no tab: closed with
`rex-crew close`, after a Rex restart, or never opened; picking it opens it),
the leader's unread mail as `✉ N`. Projects that need you (a blocked or failed
member or leader, or unread mail) come first, then working, idle and closed
ones.

Below each open crew come its members that are working, blocked, in an error
or have background shells or subagents running (see [Side work](#side-work)),
with the first of those by title and for how long. Picking a member goes to its
pane, on another host too; picking the crew's own row opens the crew as
before. The far end of a member's row names its crew. A host shows its
members once its rex-crew has this too, and only while it answers. The list
doesn't refresh while it is open.

The filter
matches the project, the host or a member's name. A host that doesn't answer
within 1.5 seconds shows its last answer, marked `(stale)`, or one row saying
it isn't answering. A host with an older rex-crew shows its projects without
their state (`open` or `closed`). From a terminal:

```sh
rex-crew overview                 # this machine's crews and their state
rex-crew overview --all-hosts     # and every host in `rex hosts` (--budget SECONDS, --json)
rex-crew overview --tasks         # each member too, and its side work (also with --all-hosts)
rex-crew open myapp --member dev  # what picking dev's row does: the crew, at dev's pane
```

Panes that are missing are created, agents that aren't running are started
again with their previous session, and the tab is brought to the front.

### Closing a quiet project

A project you aren't using can give its tab back and come back later as it
was. `rex-crew close` closes the project's whole tab (the leader and the crew
panes) and stops its relay. Each agent's session id stays recorded, so
`rex-crew open PROJECT`, or picking it in the crew picker, brings everything
back with the sessions resumed, as after a Rex restart.

It closes only a quiet project: every member idle, done, stopped or a plain
shell, with no background tasks running, the leader idle, no unread mail, no
message waiting for delivery, no pending re-crew step, and every agent's
session id known. Otherwise it says
what is busy, one line each, and closes nothing; `--force` closes anyway.

```sh
rex-crew close                    # this pane's project
rex-crew close myapp              # another one (--force, --dry-run, --json)
rex-crew close --idle             # every quiet project tab on this machine
rex-crew close --idle --all-hosts # and on every host in `rex hosts`
```

`--idle` prints what it closed and what it skipped, and why. It skips the
project of the pane it runs in unless you name it (`rex-crew close --idle
myapp ...` closes only the projects named). A host whose rex-crew has no
`close` yet is skipped with a note. When the leader closes its own project,
everything else happens first and its own tab closes last.

### Projects on other hosts

The picker also lists the projects of every host in `rex hosts`, each labeled
`name · host`, this machine's first. Picking one opens it on that host and
switches this Rex app to its tab when it can (that needs Remote Control on in
the app); otherwise it opens there and says the app didn't switch. From a
terminal:

```sh
rex-crew projects --all-hosts        # this machine, then every host in `rex hosts`
rex-crew projects --host mini        # one host; repeatable, `local` is this machine
rex-crew projects --all-hosts --host mini   # `rex hosts` plus mini
rex-crew open --host mini myapp      # open it there and switch this app to it
```

- `projects`: `--timeout` is the wait for each host in seconds (default 3; a
  positive number, as for `open`). With a host
  option, `--json` rows also carry `host` (null for this machine), `host_name`
  (a short name, `local` here) and `label` (`"name · host_name"`); each host's
  projects come most recently used first. Hosts that don't answer are skipped
  with a line on stderr, and so is a host that answers as this machine (Rex
  can fall back to the local server when an address doesn't answer). Plain
  `projects --json` is unchanged.
- `open --host HOST NAME` takes `--timeout` (default 60s), `--client` (the Rex
  app to switch, when several are connected), `--no-focus` (don't switch) and
  `--json`. `--fresh` and `--session` aren't allowed with it: run `rex-crew
  open` on that host instead. It refuses a host that doesn't answer or turns
  out to be this machine, and opens nothing.
- Switching the app from the CLI needs Remote Control turned on in Rex. Without
  it the project still opens; `open` prints a warning and exits 0.

A remote host shows up only when it has `rex-crew` installed and its Rex loads
the current `rex_crew.lua` (`install.sh --rex` or rexd there). Other machines
call its **Crew: List Projects** action (`crew_projects`); a host without it is
skipped ("no crew_projects action"). After updating rex-crew, reload the Rex
config on both machines (`rex config reload`).

### Cycling through open projects

**Crew: Next Project** and **Crew: Previous Project** have no key by
default; bind them with `next_key` and `prev_key` (see [Palette
options](#palette-options)), or run them from the palette. They go to the
next or previous crew project whose tab is open and
that this Rex app can show: this Mac's, and another host's only when Remote
Control is on in the app. Other hosts' tabs are skipped otherwise; with
nothing left to go to, the key shows an error naming the skipped tabs (pick
one in the sidebar, or use **Crew: Open Project…**). The order is this Mac's
projects by name, then each host's in `rex hosts` order, and it wraps around. The current tab is the
one with the focused pane; from a tab that isn't a crew project's tab (even
one in a crew project's session), next goes to the first project and
previous to the last. Cycling never opens a tab.

From a terminal:

```sh
rex-crew cycle next          # or prev; --no-hosts for this Mac only
rex-crew cycle prev --no-focus --json   # print the target, don't switch
rex-crew cycle --refresh     # refresh the other hosts' tab lists and exit
rex-crew projects --tabs     # each project's open tab ("tab" in --json)
```

`cycle` also takes `--block` and `--session` (what names the current tab;
default: this pane) and `--client` (the Rex app to switch). A keypress
doesn't wait on each host: other hosts' tab lists come from a cache, used as
is for 15 seconds and for up to 10 minutes while a background refresh
updates it (3 seconds per host). With no list, or one older than 10
minutes, a keypress starts the refresh, waits at most 2 seconds, and uses
what it has. A host's tabs are cycled only when it runs this version of
rex-crew. Keys pressed while another host's tab is focused may be handled by
that host's Rex, so install the same rex-crew version on every host for the
keys to work everywhere.

### Palette options

Options of `setup()` in Rex's config:

- `key`: the picker's shortcut, default `"shift+cmd+k"` (set
  `key = "alt+cmd+o"` for the old one). `false`, `""`,
  `"none"` or `"off"` binds no key. A key your config already bound earlier
  is left alone, and the action's description in the palette says so; pass
  another `key` (or `"none"`).
- `next_key` and `prev_key`: shortcuts for Next/Previous Project, none by
  default (for example `next_key = "shift+cmd+j"`); they work like `key`.
- `hosts`: `false` lists only this machine's projects in the picker and
  cycles only through its tabs.

With `install.sh --rex`, add them to the managed `setup{ … }` line in
`init.lua`; running `--rex` again keeps them: strings in single or double
quotes, booleans, numbers, `nil` and tables of those, separated by `,` or
`;`. An option it can't keep (a function call, a malformed number such as
`1.2.3`) is dropped, with a warning that names it. With rexd: `rexd set
ashon.rex-crew key=none next_key=none prev_key=none hosts=false`.

## Working with the crew

The leader is an orchestrator. It talks with you, plans, hands every piece of
work to the crew member whose role fits, follows up, and reviews the results.
It does not edit files or run the work itself, even for small changes. The
crew members do the hands-on work and report back, once: the report goes only
in the message they send (`rex-crew report`), and their pane shows one line, so
each report is written once. The leader reads it with `rex-crew mail next` and
tells you the outcome in a few lines. Both sides get these rules from their
briefs, and the leader also from the **crew-lead** skill.

The commands:

| Command | Does |
| --- | --- |
| `rex-crew` | From a plain shell in Rex: opens the crew beside it and starts the leader agent there (`up --lead`) |
| `rex-crew status` | Each member's pane, agent state (`idle`, `working`, `blocked`, `stopped`…), effort and model, and the model a Claude Code pane actually runs (RUNS). `--tasks` adds a line for each background shell and subagent; see [Side work](#side-work) |
| `rex-crew send NAME "task"` | Types a message into a member's prompt. `a,b` or `all` for several |
| `rex-crew report "summary"` | A crew member reporting to the leader (into its mailbox) |
| `rex-crew mail` | The leader's unread mail; `mail next` reads the oldest, see [The leader's mailbox](#the-leaders-mailbox) |
| `rex-crew peek NAME` | The end of a member's pane |
| `rex-crew log` | Messages so far; `--pending` for ones not delivered yet |
| `rex-crew restart NAME` | Restarts a member's agent (`--fresh` for a new session); refuses one that is working or has background tasks running unless `--force`. `--stale` restarts every member on an older model than its setting, each once idle; see [A new model](#a-new-model) |
| `rex-crew down` | Closes the crew panes (or just `NAME …`); the leader and the relay keep running |
| `rex-crew close [PROJECT]` | Parks a quiet project: closes its whole tab and stops its relay; see [Closing a quiet project](#closing-a-quiet-project) |
| `rex-crew add` / `remove` | Changes the crew; run `up` or `open` afterwards |
| `rex-crew recrew --plan FILE` | Re-plans the whole crew at once; see [Re-crew](#re-crew) |
| `rex-crew set effort\|model VALUE` | Sets the crew default (a model per agent: `--agent`), one member's with `--for NAME` (`--for leader`), or this machine's for every crew with `--machine`; see [Effort and model](#effort-and-model) |

A message to a crew member arrives as `[from NAME] …` in its prompt, with a
line that tells it how to answer. A message to an agent that waits for the
user (a permission or folder-trust question) is held and delivered when it is
free. Messages are never typed into a plain shell pane, except as a command
you send to a `shell` member yourself. Messages to the leader go to its
mailbox instead.

### The leader's mailbox

Reports and other messages to the leader (`report`, `send leader`, and the
outbox) are kept in order in its mailbox, not typed into its prompt, so they
never land in the middle of its turn or out of order. When the leader is idle
with unread mail, it gets one line:

```
[mail] 2 new from dev, reviewer: run `rex-crew mail next`
```

The leader then reads one message at a time and handles it before the next.
There is one notice per batch. After the leader reads something, or when new
mail arrives after it has seen the last notice, the next one comes at once.
While nothing is read, the notice repeats after 2 minutes, then 5, then
every 10. None comes while the leader is busy or blocked, nor while its
input line has text in it (Claude Code), so it never mixes with what you
type. Claude Code,
Codex and OpenCode get notices only once they report a state, so a notice's
Enter never answers a startup dialog. Only a custom agent that reports no
state (`status` marks it `[agent reports no state]`) gets them anyway.
If the notice can't be typed after a
message was filed, `send`/`report` only warns; the relay tries again.

| Command | Does |
| --- | --- |
| `rex-crew mail` | Lists the unread messages, oldest first |
| `rex-crew mail next` | Prints the oldest unread message and marks it read |
| `rex-crew mail read N` | One message by number |
| `rex-crew mail all` | The history, `*` for unread (`-n N` for the last N, default 50; `0` for all) |

Each takes `--json`; write it last (`rex-crew mail read 3 --json`). The
leader's status line shows `✉ N unread`, and `rex-crew status` shows the
leader's mail. Reports an older rex-crew left pending for the leader are
moved into the mailbox once.

### Status lines

Each agent shows who it is in the crew, under its prompt. In a Claude Code
pane that is two lines:

```
◆ demo · leader │ bob ● working  carol ! blocked  dev ○ │ ✉ 2 unread · 1 queued · home crew
opus · effort high · ctx 42% (84k) · services/api
```

The first is the crew line. The leader sees every member's state (`●`
working, `○` idle, `✓` done, `!` blocked, `✗` stopped or error), its unread
mail, how many messages to members wait for delivery, and `home crew` or
`repo crew` when there's room.
A crew member sees its name, its role and the leader's state. The second
line is rex-crew's own: the model, the effort, the context used (a colored
percentage, with the tokens) and the working directory when it isn't the
project root. It shows only what the JSON Claude Code passes to its status
line says, with no other commands, so it costs next to nothing: the effort
appears only when Claude Code reports one (not for models without effort
support; `crew.json` doesn't fill it in), and the line is left out when
there is neither a model nor a context figure. A Claude Code
pane that isn't part of the crew, in such a project, shows only the second
line. Narrow panes get a shorter form. `rex-crew statusline` prints the
crew line for the pane it runs in.

- **Claude Code** runs it as its status line: `--settings` on the panes
  rex-crew starts, and `.claude/settings.local.json` in the project for a
  leader you started yourself (`up` adds it and keeps it out of git;
  `rex-crew statusline --remove` takes it out). Your own `statusLine`
  command isn't run unless you ask for it (below). The same `--settings`
  turns prompt suggestions off in crew members' panes
  (`"promptSuggestionEnabled": false`), since nobody reads them there; the
  leader keeps them. It comes from the preset's `{claude_settings}`
  placeholder, so an `agents.claude` override keeps it unless it replaces
  `statusline` without that placeholder.
- **OpenCode** loads the TUI plugin in `rex/opencode/` through
  `OPENCODE_CLI_CONFIG_CONTENT` in the pane's environment.
- **Codex** only shows its built-in items, so rex-crew names the session
  `PROJECT/NAME` with `/rename` and shows the title, the run state, the model,
  the context left and the git branch.

The relay writes a snapshot of every member's state every few seconds to
`projects/NAME.status.json`, and the status lines read it.

Your own Claude Code `statusLine` command is off by default. Turn it on with
`"statusline": {"base": "show"}` in `crew.json`, or the same key in
`~/.config/rex-crew/config.json` for every crew on the machine (the crew's
setting wins):

- `"show"`: run it and print its output under rex-crew's lines.
- `"run"`: run it in the background for its side effects (a script that
  writes usage files, for example) without printing anything.
- `false`: don't run it.

`rex-crew statusline --set-base show|run|off|default` saves it for the crew,
or for the machine with `--machine`; `default` clears the setting. With
`--machine` it refuses a `config.json` that isn't a JSON object rather than
overwrite it. Your
command runs with `REX_CREW_STATUSLINE=1`, so it can tell. It runs in the
background and its last output is reused, so a slow one doesn't hold up the
display.

## crew.json

```json
{
  "version": 1,
  "project": "myapp",
  "root": "/Users/me/src/myapp",
  "leader": { "agent": "claude", "effort": "high" },
  "defaults": { "effort": "medium", "model": { "claude": "opus" } },
  "layout": { "leader_ratio": 0.5 },
  "brief": "Run `make test` before you report. Don't touch migrations/.",
  "crew": [
    { "name": "backend", "agent": "codex", "role": "Implements API and database changes" },
    { "name": "frontend", "agent": "claude", "role": "Builds UI", "model": "sonnet" },
    { "name": "web", "agent": "shell", "cwd": "web" }
  ],
  "agents": {
    "aider": {
      "start": ["aider", "--yes-always"],
      "prompt": "--message",
      "session": "none"
    }
  }
}
```

- `leader.agent` and each member's `agent`: `claude`, `codex`, `opencode`,
  `shell`, or a name under `agents`.
- `root`: the directory a home crew works in (`init` writes it). A repo crew
  has none: its root is the folder that holds `.rex-crew/`.
- `args`: extra arguments for that member's agent. `cwd`: a directory relative
  to the root, for example a git worktree, or an absolute path, so one crew
  can span several repos.
- `brief` and `brief.md` beside `crew.json`: notes every member reads in its
  brief. `brief` is a string, or a list of lines. Notes rex-crew can't use (a
  `brief` of another type, a `brief.md` it can't read or that isn't UTF-8)
  are left out with a warning: `rex-crew brief` always prints the role and
  protocol.
- `effort` and `model` (on a member or the leader) and `defaults`: see below.
- `agents`: new agents, or overrides of the built-in presets below.

### Effort and model

Each member and the leader can set `"effort"` (reasoning effort) and
`"model"`. `"defaults"` sets them for every crew member that doesn't set its
own; it doesn't apply to the leader. The default effort is shared; the
default model is per agent, since model names differ:
`"model": {"claude": "opus", "codex": "gpt-…"}`. A plain string counts for
members on the leader's agent only. rex-crew passes them to the agent:

| Agent | `effort` | `model` |
| --- | --- | --- |
| `claude` | `--effort` (`low`, `medium`, `high`, `xhigh`, `max`) | `--model` |
| `codex` | `-c model_reasoning_effort=…` (`none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, `ultra`) | `-m` |
| `opencode`, `shell` | ignored | ignored |

OpenCode and a shell have no such option, so the setting is left out (with a
warning when the member sets it itself). A custom agent under `agents` gets
them through `{effort}` and `{model}` in its argv, or `effort_args` (with
`efforts`, the levels it accepts) and `model_args`. When a member's `args`
already set the same thing (`--effort high` for example), `args` wins and
rex-crew warns. A level the agent doesn't take is left out with a warning;
a default effort that no agent of the crew takes is refused.

```sh
rex-crew init --effort medium --model opus # crew defaults; the model for the leader's agent
rex-crew add frontend --model sonnet       # one member; "default" clears it
rex-crew set effort high                   # crew default
rex-crew set model gpt-… --agent codex     # default model for codex members
rex-crew set effort max --for backend      # one member (or --for leader)
rex-crew restart backend                   # a running member picks it up
```

`set model` without `--agent` is for the leader's agent, and is refused for
an agent without a model option.

A model Claude Code or Codex doesn't seem to know is refused by `set`, `add`,
`init` and `recrew` (only for a model the plan changes), with the names the
agent takes: Claude Code's aliases (`opus`, `sonnet`, `haiku`, `fable`,
`opusplan`, each may end in `[1m]`) or a model id (`claude-…`, a Vertex or
Bedrock id), and Codex's OpenAI ids (`gpt-…`, `o3`, `o4-mini`, `codex-…`).
`--force` takes it as it is (a gateway's own name, say). Other agents' models
aren't checked.

This machine can have its own defaults, for every crew on it, in rex-crew's
`config.json` (`~/.config/rex-crew/config.json`):

```sh
rex-crew set model opus --machine            # crew members on claude, in every crew
rex-crew set effort high --machine           # crew members' effort, in every crew
rex-crew set effort max --machine --for leader   # leaders, in every crew
```

They apply where the crew and the member set nothing: a member's own
setting, then the crew's `"defaults"`, then the machine's `"defaults"`. A
leader takes its own, then the machine's `"leader"` (a crew's defaults never
reach the leader). Status shows them as `(machine)`.

A member's change applies on `rex-crew restart NAME`; the leader's applies
the next time rex-crew starts the leader. `rex-crew config` prints each pane's
effective effort and model on stderr, and where each comes from, including
the agent's own settings file when the crew sets nothing (`effort xhigh (from
~/.claude/settings.json)`).

`rex-crew status` has EFFORT and MODEL columns. A value the member sets
itself is shown bare; `(defaults)` means it comes from the crew's
`"defaults"`, and `(user)` from the agent's own settings file (named under
the table), which applies to every member of that agent unless the crew sets
one. `-` means the agent's built-in default, a plain shell, or an option the
agent doesn't take (OpenCode has no effort). A setting changed since the pane
started (by a re-crew, say) reads `high, low until restart`: the new value,
then the one the running agent still has.

### Side work

A Claude Code member can run shells in the background and send out subagents.
`rex-crew status` counts them in DETAIL (`[2 tasks]`), and `--tasks` lists
them under their member: what each one is, its title, and for how long it has
run. `rex-crew overview` has the count for each crew, and with `--tasks` the
same lines under every member. The crew status line shows `+2` next to the
member's state.

```
dev          claude    open     working   high ...  [2 tasks] Editing the parser
    subagent  Map the parser's callers  12m
    shell     Run the targeted tests  45s
```

- A title is the agent's own words, or the shell's whole command (secrets
  included) when it was started without a description. Titles appear on
  screen, in `--json` and in the MCP status tool; the state folder keeps only
  how many tasks run and their kinds.
- A subagent that is sent back to work counts from then, and a command that
  was moved to the background counts from the move. A task whose kind Claude
  Code's record doesn't tell is listed as `task`. Finished ones aren't kept.
- Codex and OpenCode report no such tasks to Rex, so nothing is shown for
  them: no count there doesn't mean that nothing runs.
- A restart ends them, so `rex-crew restart` refuses, and names the first.

### A new model

RUNS, in `rex-crew status`, is the model a Claude Code pane actually runs, as
its status line reports it. An alias such as `opus` starts whatever is newest
when the agent starts, so a member started before a new model came out keeps
the older one. RUNS marks it `*` (stale) once an agent with the same setting
has started on the newer one on this machine, which is how rex-crew learns
what the setting starts now; a note under the table names it. Until then
nothing is marked: restart one member with that setting (`rex-crew restart
NAME`) to find out. A pane switched to another model inside its session
(`/model`) is marked `~` and left as it is.

```sh
rex-crew restart --stale --dry-run   # who would restart
rex-crew restart --stale             # each once idle, its session resumed
rex-crew restart --stale --all-projects   # every crew on this machine
rex-crew restart --stale --all-hosts      # and every host in `rex hosts`
```

`--stale` also picks a member whose effort or model setting changed since it
started; `--all` takes every running agent. Each member is restarted once it
is idle with no background tasks, through the re-crew's pending list, which
the relay works through. `--leaders` adds the leaders, but only right then,
when a leader is idle with an empty prompt and the command doesn't run in its
own pane; otherwise it prints the command to restart it by hand. A leader's
pane is yours, so it is never restarted behind your back. Leading from that
pane, switch with `/model` or run the printed command from another shell.

If an agent can't use its model (a typo taken with `--force`, a model the
account doesn't have), Claude Code and Codex don't exit: they fail the first
turn and wait. The relay notices, restarts that member once without the
model (resumed, or a new session if its failed start was one) and tells the
leader. Status shows `[model failed: MODEL]`, and starts leave the model out
until the setting changes. Setting the same model again for the crew or the
member tries it once more (a machine default isn't tied to any crew: retry it
with a crew-level `set model`).

### Re-crew

When the work shifts, the leader can re-plan the whole crew at once with the
**crew-recrew** skill: it proposes who stays, changes role, joins or leaves,
with agent, effort and model each, and applies it only after you approve.
Underneath, `rex-crew recrew` takes the crew as it should be, as JSON:

```json
{
  "crew": [
    {"name": "dev", "agent": "claude", "role": "Implements features and fixes", "effort": "high"},
    {"name": "docs", "role": "Docs and examples", "effort": "low"},
    {"name": "qa", "agent": "codex", "role": "Writes and runs tests"}
  ],
  "defaults": {"effort": "medium"},
  "leader": {"effort": "high"}
}
```

- Member keys: `name` (required), `agent`, `role`, `effort`, `model`, `cwd`
  (relative to the project root), `args`. A key left out keeps its value;
  `null` clears it. Members the plan leaves out are removed. `defaults` takes
  `effort` and `model` (per agent); `leader` takes `effort` and `model`, used
  the next time the leader starts. Keys rex-crew doesn't know are kept.

```sh
rex-crew recrew --plan plan.json --dry-run   # what would change; nothing is written
rex-crew recrew --plan plan.json             # apply (--plan - reads stdin)
rex-crew recrew --plan plan.json --close     # also close removed members' panes
rex-crew recrew --apply-pending              # restart now the pending members that are idle
```

- **Dry run.** Each member is marked `+` added, `-` removed, `~` changed
  (restart now or pending, session resumed or new), `r` role only, or `=`
  unchanged, with a note for an `xhigh` or `max` effort.
- **Nobody is interrupted.** A member whose agent, effort, model or folder
  changes restarts once it is idle and its background tasks are done; a busy
  one waits as "restart pending" (`status` shows it), and the relay restarts
  it when it's free, or `--apply-pending` does for those idle now. It keeps
  its session unless its agent or folder changes. A member whose role alone
  changes is told in one message. New members open in the tab. The leader is
  never restarted.
- **Plain shell panes are never typed into.** A `shell` member gets no role
  message, no `cd` and no effort or model; a new folder applies the next time
  its pane opens. Changing a member to a plain shell stops its old agent once
  it is idle, drops its `effort`, `model` and `args` (unless the plan gives
  them again), and types nothing into the pane.
- **Settings an agent doesn't take are ignored.** A crew default effort means
  nothing to OpenCode, so it doesn't restart an OpenCode member.
- **`--close`** closes removed members' panes, each once it is idle. Without
  it the pane stays open but is no longer part of the crew.
- **Orphaned messages.** Messages still waiting for a removed member are kept
  in the log as "orphaned" and listed, so the work can go to someone else.
- **Late reports.** A removed member may still be finishing: for 7 days its
  reports to the leader still reach the mailbox, signed `NAME (removed)`.

### Home crews and repo crews

A home crew is `~/.config/rex-crew/crews/NAME/crew.json` and is named after
its folder. A repo crew is `.rex-crew/crew.json` in the project; commit it
(and `brief.md`) if your team wants the crew in git. `.rex-crew/outbox/` is
ignored by the `.gitignore` that `init --in-repo` writes.

- **Which crew a directory gets.** rex-crew walks up from the directory. At
  each level a repo crew there, or a home crew whose `root` is that directory,
  counts, and the nearest one wins. When both are on the same directory, the
  repo crew wins and rex-crew warns. One directory takes one home crew.
  Project names are unique across both kinds. `init --in-repo` refuses a
  directory a home crew works in; move that crew instead with
  `rex-crew -p NAME move --to-repo`.
- **`-p`** takes a project name, a directory (found as above), or a home
  crew's folder. A home crew's folder path still works after `move --to-repo`
  (it is looked up by name); a deleted crew gives a clear error.
- **`rex-crew config`** prints `crew.json` and says on stderr where it lives;
  `config --path` prints only the path. `rex-crew projects` shows each crew's
  kind and where it is defined (`kind` and `config_path` in `--json`), and the
  **Crew: Open Project…** picker adds `· home crew` to a home crew's path.
- **`rex-crew move --to-home`** or **`--to-repo`** moves `crew.json` and
  `brief.md` from one place to the other. It refuses, and moves nothing, when
  the target already exists. The new copy is written and checked first; if a
  later step fails (a file that can't be removed or written), what was done
  is taken back and the error ends in "nothing was moved". The old files are
  deleted; if git tracked them,
  committing that is up to you. `--to-home` turns a leftover
  `.rex-crew/.gitignore` back into one that ignores everything, when git
  doesn't track it and you haven't changed it. `--to-repo` warns when git
  would ignore the new `crew.json`, and keeps the home folder, naming what is
  left, when it holds other files.
- **Outbox.** Messages are queued in `ROOT/.rex-crew/outbox/PROJECT/`, one
  folder per project; an older flat `outbox/` is still read. For a home crew,
  rex-crew writes a `.gitignore` of `*` in that `.rex-crew/` so git shows
  nothing. A member whose `cwd` is outside the root queues in
  `CWD/.rex-crew/outbox/PROJECT/`, ignored the same way.

### Agent presets

| Agent | Starts with | Session is resumed with |
| --- | --- | --- |
| `claude` | `claude --permission-mode auto -n PROJECT/NAME` | `claude --resume ID` (ID from Rex's resume records) |
| `codex` | `codex --approve-for-me -c sandbox_workspace_write.network_access=true` | `codex resume ID` (ID from `~/.codex/sessions`) |
| `opencode` | `opencode --auto --session ses_rc…` | the same command; rex-crew picks the ID |
| `shell` | nothing, a plain terminal | – |

The fields of a preset: `start` and `resume` (argv; `{project}`, `{name}`,
`{session}` are filled in, and `{claude_settings}` with the `--settings` JSON
of a Claude Code pane), `resume_last`, `prompt` (`positional`, a flag
such as `--prompt`, or `none`), `session` (`reported`, `assigned`, `codex`,
`none`), `statusline` (extra argv that shows the crew status line), `env`
(the pane's environment, filled in like argv), `rename` (a command typed into
a new session once its first turn is over), `submit_delay` (seconds
between pasting and pressing Enter), `input_marker` (what the agent's input
line starts with, `❯` for Claude Code, so a mail notice waits while you type
there), and `effort_args`, `efforts`,
`model_args` (see [Effort and model](#effort-and-model)).

## MCP tools

`rex-crew mcp` is an MCP server (stdio) that gives an agent rex-crew's
commands as tools, `mcp__rex-crew__status` and so on. Each tool runs the same
command as the shell does, in the agent's environment, so it acts for the
agent's crew and as the agent.

| Tools | Do | For |
| --- | --- | --- |
| `status`, `brief`, `overview`, `projects` | read the crew, a brief, every crew | anyone |
| `send`, `report` | message members, report to the leader | anyone, to its own crew only |
| `mail_list`, `mail_next`, `mail_read`, `mail_all` | the leader's mailbox | the leader of that crew |
| `set`, `recrew`, `restart` | change settings, re-crew, restart agents | the leader of that crew; only with `"confirm": true` |

Crew panes get the server by themselves: rex-crew adds it when it starts a
Claude Code or Codex agent (`--mcp-config` for Claude Code; `-c
mcp_servers.rex-crew...` for Codex, which also passes on the pane's `REX_*`
variables, since Codex hands a server only a few of its own). `"mcp": false` in
crew.json starts agents without it. OpenCode doesn't get it: its MCP servers
run in its shared background service, not in the pane, so a server there
couldn't tell which member called it.

Without `"confirm": true`, `set`, `recrew` and `restart` change nothing:
`recrew` and `restart --stale`/`--all` give their dry run, and `set` and a
named `restart` say the command they would run. `set --machine` and `restart`
across projects or hosts name every crew and host they would touch. The confirm
step is the agent's own, not the user's approval: the leader shows the user
the preview first, and confirms only after their OK (its brief and the
crew-lead skill say so). An agent never restarts itself through a tool.

The rules on who may use what keep an agent off the wrong tool; they aren't a
security boundary, since a member can run any command in its shell anyway.

Measured with Claude Code 2.1.358 and Codex 0.180.0: in auto mode
(`--permission-mode auto`) and with `--approve-for-me`, as crew panes start
them, both called the tools, reading and writing, without asking for approval.
Another version or permission mode may ask; a member waiting on such a prompt
shows as `blocked` in `rex-crew status`.

Outside crews, give an agent the tools yourself; `install.sh` prints these
lines:

```sh
claude mcp add --scope user rex-crew -- rex-crew mcp
```

```toml
# ~/.codex/config.toml
[mcp_servers.rex-crew]
command = "rex-crew"
args = ["mcp"]
env_vars = ["REX_SERVER", "REX_BLOCK", "REX_SESSION", "REX_BIN", "REX_CREW_PROJECT", "REX_CREW_NAME", "REX_CREW_HOME", "REX_CREW_CONFIG_HOME", "REX_CREW_HOSTS"]
```

In a crew pane, Codex takes the crew's own settings over these (`-c` wins over
config.toml); Claude Code may list both servers, which do the same. Keep
`env_vars` for Codex: without it, a Codex member of a crew with `"mcp": false`
would reach the server with no identity, as if it were your own shell. Don't
add it to OpenCode's config, for the reason above.

## How it works

- **Rex.** `rex-crew` talks to Rex through the `rex` CLI. A project tab is
  created in one step from a layout, and panes carry labels (`leader`,
  `backend`, …) so a restored tab is recognized.
- **State.** Pane and session IDs live outside the project, in
  `~/.local/state/rex-crew` (`$XDG_STATE_HOME` or `$REX_CREW_HOME` to change
  it): `projects.json` lists the projects, and `projects/NAME.json` holds the
  tab, the panes and each agent's session. Messages are logged to
  `projects/NAME.log.jsonl`. The leader's mailbox is
  `projects/NAME.mail.jsonl` (one numbered message per line), with what was
  read and the last notice in `projects/NAME.mail.json` and its lock in
  `projects/NAME.mail.lock`.
- **The command.** `bin/rex-crew` is a short `sh` front that runs the native
  build beside it, `libexec/rex-crew-native`, for every command. What
  `install.sh --bin` links, Rex's actions in a checkout, and Homebrew's
  `bin/rex-crew` (from 0.9.1) are the native build itself, which saves the
  front's `sh` start (about 7 ms a command). Nothing
  runs in Python (0.6.0's `REX_CREW_IMPL=python` is gone, and setting it
  changes nothing). Versions before 0.6.0 kept compiled Python code in
  `~/Library/Caches/rex-crew/code`; the command no longer uses that folder,
  so it can be removed.
- **Delivery.** `send` pastes the message into the receiver's pane and presses
  Enter, but only when the pane runs an agent that isn't waiting on the user.
  Otherwise the message is kept and retried.
- **Outbox and relay.** Agents in a sandbox, such as an OpenCode service under
  a seatbelt profile or Codex in `workspace-write` mode, can't reach the Rex
  socket. `rex-crew` then writes the message to `.rex-crew/outbox/PROJECT/` in
  the project (or in the member's own directory, when its `cwd` is outside the
  root), which the sandbox can write, and a small relay process outside the
  sandbox delivers it. The relay accepts only messages from configured members
  to agent panes, so a sandboxed agent can't use it to run commands in a shell.
  `up`, `open` and `status` start the relay; it stops about a minute after the tab is gone.
  When `bin/rex-crew` or its native build changes on disk (an update, or
  `rust/install-native`), the relay restarts itself with the new code,
  keeping its pid. It waits until the files settle and the new code runs
  `rex-crew version` and exits 0 within 5 seconds; then it logs "rex-crew
  changed on disk; restarting the relay with the new code". If a check fails,
  the running relay carries on and logs why, once for that version of the
  files.
- **Restarts.** Rex resumes Claude Code through its program resume protocol.
  For OpenCode and Codex, the Rex part (`install.sh --rex` or rexd) adds resume
  rules that recognize the commands rex-crew starts. `open` fills any gaps.

## Notes and limits

- The leader's prompt receives the one-line mail notice as typed input. If
  you are typing in the leader pane at that moment, the texts can mix; the
  messages themselves stay in the mailbox.
- An agent that asks the user something (folder trust on first use, a login,
  a permission it can't decide in auto mode) shows up as `blocked` in
  `status`. Answer it in its pane.
- OpenCode runs its tools in a background service, so they don't see the
  pane's environment. Briefs therefore give every member exact commands with
  `-p` (the project's root, or a home crew's folder) and `--from NAME`.
- If your agents run in a sandbox, keep the `rex-crew` script where the
  sandbox can read it, or the agents can't run it.
- The **Crew: Open Project…** picker waits for every host in `rex hosts`, up
  to 3 seconds each (in parallel), so a slow or unreachable host can delay it
  by a few seconds. `setup{ hosts = false }` turns that off.
- Codex asks once per new session whether to trust hooks that are new or
  changed in your Codex config, until you review them in Codex (`/hooks`).
  Answer it in the pane; rex-crew holds messages until Codex is ready.

## Development

```sh
rust/install-native                           # build libexec/rex-crew-native
(cd rust && cargo test --release)             # the native build's unit tests
python3 tests/run.py                          # the CLI tests, against that build
shellcheck install.sh rust/install-native
```

rex-crew is written in Rust (`rust/`; its crates are `libc`, `serde_json`
and `sha1_smol`). The tests in `tests/` drive the built command from
outside with stand-ins for `rex`, `claude` and the other programs it runs, and
refuse to run against a build older than its sources.

## License

MIT
