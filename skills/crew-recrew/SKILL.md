---
name: crew-recrew
description: Re-plan a running rex-crew crew from the leader pane - read where the project stands and what each member does, propose a new crew (who stays, changes role, joins or leaves, with agent, effort and model each), get the user's approval, then apply it with `rex-crew recrew` without interrupting anyone mid-task. Use it when the user asks to re-crew, reshape, resize or rebalance the crew, change members' effort or model, or when the work has clearly shifted away from what the crew was set up for.
---

# Re-crew a rex-crew crew

You are the leader. Re-crewing changes who is in the crew and how each member
runs; it never interrupts a member mid-task. Members whose agent, effort, model
or folder changes restart once they are idle with no background tasks running
(busy ones wait as "restart pending"); a member whose role alone changes is
told in one message; new members open in the tab; removed members' panes close
only if you ask, and only when idle.

Nothing changes until the user approves the plan.

## 1. Read where things stand

```sh
rex-crew brief            # members, roles, commands
rex-crew status           # who is busy; EFFORT and MODEL with where each comes from
rex-crew config           # agents, defaults, each member's effective settings
rex-crew mail             # anything unread from the crew
git log --oneline -15     # what the project has been doing
git status --short
```

Also look at what the user has asked for lately and what is planned next. An
`(user)` tag in status means the agent's own settings file sets it (for example
"effort xhigh (from ~/.claude/settings.json)"): every member of that agent runs
at that level unless the crew sets one. Say so when it matters for cost.

## 2. Propose the new crew

Show one table, one row per member (current and proposed), then the plan:

| Member | Change | Agent | Effort | Model | Role | Why |
|---|---|---|---|---|---|---|
| dev | keep | claude | high | - | Implements features and fixes | Most of the work; mistakes are costly |
| docs | change role | claude | low | - | Docs and examples, and the changelog | Docs work grew; mechanical |
| qa | add | codex | medium | - | Writes and runs tests | Tests lag behind features |
| old | remove | | | | | Its area is finished |

Change is one of keep, change role, change settings, add or remove. Keep each
reason to one line.

Effort guidance, unless the user said otherwise:

- Implementation or review where a mistake is costly (core logic, security,
  data, concurrency, release): **high**.
- Routine coding: **medium**.
- Mechanical work, docs, tests, formatting, chores: **low** or **medium**.
- The leader: what the user wants; ask if it isn't clear.
- Never set **xhigh** or **max** unless the user asks for it. A plan that does
  gets a note from `--dry-run`.

Prefer a small crew: one member per distinct kind of work running in
parallel, usually an implementer and a reviewer. On coding work, extra agents
mostly add coordination: shrink a crew whose members sit idle across several
requests in a row, wait on each other, or touch the same files, and keep
coupled work with one member. Keep a review loop that works (implementer ->
reviewer -> committer); it is the check work passes before more builds on it
([evidence](https://github.com/Ashon/rex-crew/blob/main/docs/research/multi-agent-crews.md)).
Name a model only when it matters (leave it out to use the crew default or the
agent's own). Keep agents the members already use unless there's a reason: a
changed agent starts a new session and loses the member's context.

## 3. Ask the user

Ask the user to approve or edit the plan (AskUserQuestion where you have it):
"Apply this", "Edit it" (then ask what to change and show the table again), or
"Cancel". Mention anything the plan costs: members restarted (they keep their
session unless the agent or folder changes), panes closed, the effort levels.
Don't apply anything before the user says yes.

## 4. Apply it

Write the plan as JSON: the whole crew as it should be. Members it leaves out
are removed.

```json
{
  "crew": [
    {"name": "dev", "agent": "claude", "role": "Implements features and fixes", "effort": "high"},
    {"name": "docs", "role": "Docs and examples, and the changelog", "effort": "low"},
    {"name": "qa", "agent": "codex", "role": "Writes and runs tests", "effort": "medium"}
  ],
  "defaults": {"effort": "medium"},
  "leader": {"effort": "high"}
}
```

- Member keys: `name` (required), `agent`, `role`, `effort`, `model`, `cwd`
  (relative to the project root), `args`. A key left out keeps its current
  value; `null` clears it (back to the crew default or the agent's own).
- `defaults` (optional): `effort`, and `model` as an object per agent
  (`{"claude": "opus"}`), for members that don't set their own. `leader`
  (optional): the leader's `effort` and `model`; they apply the next time the
  leader restarts (re-crew never restarts you).
- Keys rex-crew doesn't know, in crew.json, are kept.

Check it, then apply it:

```sh
rex-crew recrew --plan plan.json --dry-run    # what changes; nothing is written
rex-crew recrew --plan plan.json              # apply; add --close to close removed panes
```

The dry run marks each member: `+` added, `-` removed, `~` changed (restart now
or pending, session resumed or new), `r` role only (told, no restart), `=`
unchanged. If it differs from what the user approved, stop and ask.

## 5. Afterwards

- Report to the user what happened: restarted, pending, opened, closed, told.
- Members listed as "restart pending" restart by themselves once idle with
  no background tasks running (the relay does it); `rex-crew recrew
  --apply-pending` does it now for those idle.
- A removed member's undelivered messages are kept in the log as "orphaned"
  and listed; hand that work to someone else.
- Removed without `--close`: its pane stays open, no longer part of the crew
  (a later re-crew doesn't know it); the user closes it in Rex when done with
  it. Use `--close` in the first place if nobody needs the pane.
- Give new members their first task; a member whose role changed has been told,
  so follow up only with the task.
