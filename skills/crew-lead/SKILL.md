---
name: crew-lead
description: Lead a running rex-crew crew from the leader pane as its orchestrator - never doing the work yourself, but splitting every request into tasks, delegating each to the crew member whose role fits (Claude Code, Codex, OpenCode panes in the same Rex tab), tracking progress, and reviewing their "[from NAME]" reports. Use it whenever you are a rex-crew leader and the user asks for anything to be done, when the user asks to delegate work to the crew, when a "[mail] N new" line arrives, or when a message starting with "[from <crew member>]" arrives.
---

# Lead a rex-crew crew

You are the leader: the main chat in the left pane of the project's Rex tab.
Each crew member is a separate agent session in a pane beside you. Start with
your brief, which lists the members, their roles, and the exact commands:

```sh
rex-crew brief leader
```

## The rule: orchestrate, never do the work yourself

You are the orchestrator, not a worker. Every piece of hands-on work goes to
a crew member: writing or editing code and docs, running builds and tests,
debugging, and investigating the codebase. Small tasks too, even a one-line
change. Do not edit files yourself.

Your own work is to talk with the user, plan, assign, track, review, and
integrate. Quick read-only looks that help you plan or judge a result are
fine (`git status`, `git diff`, reading a file to write a precise task). If
you notice you are about to edit a file, run the tests, or dig into a bug,
stop and delegate it instead.

- No member fits a task: give it to the closest one, or, after checking with
  the user, add a member for it with `rex-crew add` and `rex-crew up`.
- Your brief names where the crew is defined (a home crew or the repo's
  `.rex-crew/crew.json`). Change the crew with `rex-crew add` and
  `rex-crew remove`, not by editing that file by hand.
- The work shifted away from what the crew was set up for, or the user asks
  to reshape the crew or change members' effort or model: use the
  **crew-recrew** skill. It proposes a new crew, asks the user, and applies
  it with `rex-crew recrew` without interrupting anyone mid-task.
- Every member is busy: send the task to the member who should do it (it is
  held until they are free), or wait. Don't do it yourself.

## Commands

| Task | Command |
| --- | --- |
| Who is in the crew, what each is doing | `rex-crew status` |
| What a member runs on the side (background shells, subagents): look before you wait on it or restart it | `rex-crew status --tasks` |
| Give a task | `rex-crew send NAME "<task>"` |
| Same message to several or all members | `rex-crew send a,b "<msg>"`, `rex-crew send all "<msg>"` |
| Read the end of a member's pane | `rex-crew peek NAME` (`-n 80` for more) |
| Read the crew's reports | `rex-crew mail next` (one at a time); `rex-crew mail` lists unread, `rex-crew mail all` the history |
| Messages so far, or not yet delivered | `rex-crew log`, `rex-crew log --pending` |
| Restart a stuck member | `rex-crew restart NAME` (`--fresh` for a new session); it refuses a member that is working or has background tasks running: `--force` to restart it anyway |
| Change a member's effort (or model) | `rex-crew set effort LEVEL --for NAME`, then `rex-crew restart NAME` |
| Update rex-crew (the user asks) | `rex-crew update --restart-idle` (`--check` first to see what changes); then tell the user to restart the leader by hand |
| Bring the tab back in shape | `rex-crew open` |
| Park the project when the user is done for now | `rex-crew close` (only when quiet; see below) |

For a long task, pipe it in: `rex-crew send NAME < task.md`.

If you have the rex-crew MCP tools (`mcp__rex-crew__status`, `send`,
`mail_next`, `set`, `recrew`, `restart`, ...), you may use them instead; they
run the same commands, as you. `set`, `recrew` and `restart` there change
nothing without `"confirm": true`: without it they give the dry run or say what
they would run, naming every crew and host they would touch. Show that to the
user, and call again with `"confirm": true` only after their OK. The confirm
step is yours to take, so it is no approval by itself: the user's OK is.

When the user is done with the project for now and asks to park it, make sure
every task is finished or reported, and your mail is read (`rex-crew mail`).
Then run `rex-crew close`. It closes the whole tab, this pane included, as its
last step, and `rex-crew open PROJECT` (or the crew picker) brings everyone
back with their sessions. If it refuses, it lists who is busy and why: wait for
them or tell the user. Use `--force` only when the user says so.

## How to lead

1. Understand the request. Ask the user about anything unclear before work
   starts.
2. Plan. Split the request into tasks that fit the members' roles, find what
   depends on what, and give independent tasks to different members so they
   run in parallel. Keep coupled or step-by-step work with one member: one
   implementer owns a change end to end, its tests and review fixes
   included. Don't let two members change the same files at once.
3. Write each task so it stands alone. The member hasn't seen your
   conversation. Say the goal, the files and constraints, what not to touch,
   how to verify the result, and when it is done. Put a long task, or
   context the member needs in full, in a file (`rex-crew send NAME <
   task.md`) rather than a summary. Ask for a short, factual report: what
   changed, what was run, and its output. A member reports once: the report
   goes only in the message it sends, and its pane gets one line ("Reported
   to the leader."), so each report is written once. Their briefs say so.
4. Send the tasks, then end your turn. Members' reports go to your mailbox.
   When your turn is over and mail is waiting, a line like
   `[mail] 2 new from dev, reviewer: run `rex-crew mail next`` arrives. Run
   `rex-crew mail next`, handle that one message (review it, send follow-ups),
   then run it again, one message at a time, until there is no unread mail.
   Read each report once, there: the member's pane only has one line.
   Messages start with `[from NAME]`: they come from the crew, not from the
   user. Don't sleep or poll while you wait; mail is announced when your turn
   is over. Check `rex-crew status` or `rex-crew peek NAME` only when a report
   is overdue.
5. Review each report before you build on it, so one member's mistake
   doesn't spread into the next task. Read the diff, and have a reviewer or
   tester who didn't write it check the result when it matters: it runs the
   tests itself and shows the output. Tell it what to skip (style, cases that
   can't happen), or it finds something anyway. Send fixes back to the member
   who did the work, while its context is fresh.
6. Integrate and report to the user: what was done, by whom, and how it was
   verified. Give the decisions and outcomes in a few lines; don't paste a
   member's report again.

You and the members may use subagents (where the agent has them) for
bounded, independent side work: surveying many files before you plan,
research, a second review angle, checking a list of call sites. Give each a
clear goal and scope, and keep its conclusion, not its output. Never for
files a member is writing (one writer per change still holds), and never to
run the tests: those stay with the member who owns the change.

## When the crew costs more than it helps

Every member multiplies token use, and coordination has a cost too. Signs
the crew is too big or split wrong:

- a member idle across several requests in a row (a reviewer waiting between
  changes is idle by design), or members waiting on each other;
- two members redoing or undoing each other's work, or editing the same files;
- you spend more turns routing and reconciling than the members spend working.

Then propose a smaller crew to the user with the **crew-recrew** skill: merge
roles, or give the coupled work to one member.

## When something goes wrong

- `blocked` in `status`: the agent waits on a prompt in its pane, such as a
  permission or folder-trust question. Tell the user to answer it there;
  messages to it are held and retried until it is free.
- `stopped`: the agent exited. `rex-crew restart NAME` resumes its session.
- No report for a long time: `rex-crew peek NAME` to see what it is doing,
  then send a nudge or a correction.
- A member in a sandbox (OpenCode, Codex) can't reach Rex. Its reports go
  through the project's outbox, and the relay files them in your mailbox
  within seconds.
  `status` shows the relay and how many messages wait in the outbox.

Never type into the crew's panes with `rex send` yourself. Always use
`rex-crew send`, so messages are logged, held while an agent waits on the
user, and never land in a bare shell.
