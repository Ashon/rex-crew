# Multi-agent crews: what the evidence says

Notes for shaping rex-crew's setup guidance (the crew-setup, crew-lead and
crew-recrew skills). Checked against the sources in December 2026; every
number below is from the linked page, with what it measured.

## Findings

**More agents is not better by default, and coding gains least.**
Kim et al., [Towards a Science of Scaling Agent Systems](https://arxiv.org/abs/2512.08296)
(Google Research, Google DeepMind, MIT; v3 April 2026;
[blog](https://research.google/blog/towards-a-science-of-scaling-agent-systems-when-and-why-agent-systems-work/))
compared one agent against four multi-agent architectures on six benchmarks
(260 configurations, three model families):

- On a decomposable task (Finance-Agent), a centralized setup (an orchestrator
  with workers) scored +80.8% over the single agent.
- On sequential planning (PlanCraft), "all multi-agent variants universally
  degrade performance on tasks requiring sequential constraint satisfaction
  (planning: −39% to −70%)".
- On SWE-bench Verified every multi-agent variant was slightly worse than
  the single agent (-2.1% to -14.9%). On Terminal-Bench, centralized was
  -19.2%.
- Where the single agent already scores above about 45%, more agents give
  negative returns: "coordination costs exceed diminishing improvement
  potential". Tool-heavy tasks pay more coordination overhead.
- Errors compound without a central check. Independent agents amplified
  errors 17.2x against the single agent; a centralized orchestrator kept that
  to 4.4x. Coordination overhead (extra turns and tokens) ran from 58%
  (independent) to 515% (hybrid).

Anthropic, [How we built our multi-agent research system](https://www.anthropic.com/engineering/multi-agent-research-system)
(June 2025):

- An Opus 4 lead with Sonnet 4 subagents beat single-agent Opus 4 by 90.2% on
  their internal research eval. That was breadth-first research, not coding.
- Cost: "agents typically use about 4× more tokens than chat interactions,
  and multi-agent systems use about 15× more tokens than chats." On
  BrowseComp, token use alone explained 80% of the variance in performance.
- Fit: "most coding tasks involve fewer truly parallelizable tasks than
  research", and domains where agents "share the same context or involve
  many dependencies between agents" are a poor fit.
- Delegation: each subagent needs "an objective, an output format, guidance
  on the tools and sources to use, and clear task boundaries". Vague tasks
  made agents duplicate each other's work. Early versions spawned "50
  subagents for simple queries", so they wrote the scale of effort into the
  prompts.

Cognition, [Don't Build Multi-Agents](https://cognition.com/blog/dont-build-multi-agents)
(June 2025) and [Multi-Agents: What's Actually Working](https://cognition.com/blog/multi-agents-working)
(April 2026):

- "Actions carry implicit decisions, and conflicting decisions carry bad
  results". Parallel writers that can't see each other's work make choices
  that don't fit together.
- "Multi-agent systems work best today when writes stay single-threaded and
  the additional agents contribute intelligence rather than actions."
- A review agent works best when it shares no context with the coder. On
  Devin-written PRs, their review agent catches about 2 bugs per PR on
  average, about 58% of them severe (vendor numbers, no controlled
  baseline). Parallel-writer swarms "still don't see meaningful adoption".
- Child agents don't report back reliably unless that is built in.

Cemri et al., [Why Do Multi-Agent LLM Systems Fail?](https://arxiv.org/abs/2503.13657)
(UC Berkeley; 2025): 1,600+ traces from seven multi-agent frameworks, with
failure rates of 41% to 86.7%.

- Per its Figure 1, about 44% of failures come from the system's design or
  the task specification, about 32% from misalignment between agents, and
  about 24% from verification. The commonest single modes:
  - step repetition (15.7%)
  - reasoning that doesn't match the actions taken (13.2%)
  - not knowing when to stop (12.4%)
  - disobeying the task specification (11.8%)
- "Improving agent role specifications alone yields a +9.4% success rate
  increase for ChatDev". A high-level check of the task objective gave +15.6%. But "the
  presence of a verifier is not a silver bullet".

Claude Code, [Best practices](https://code.claude.com/docs/en/best-practices):

- Give the agent "something it can run that comes back pass or fail", and ask
  for the command and its output as evidence.
- A second session is "the easiest independent reviewer you can get". But "a
  reviewer that's asked to find problems will always find *something*", so
  say what to skip (style, cases that can't happen).
- Subagents buy "parallelism or a fresh pair of eyes ... but not a smarter
  answer", and can be slower than doing the task in place.
- Parallel sessions: "give each its own checkout so the edits can't collide"
  (git worktrees).
- Use cheaper models (Haiku, Sonnet) for simple or routine jobs, and more
  effort where bugs are easy to miss.

Others:

- Shafin et al., [Evaluating Software Process Models for Multi-Agent
  Class-Level Code Generation](https://arxiv.org/abs/2511.09794) (Nov 2025):
  on ClassEval, a waterfall of role agents changed functional correctness by
  -37.8% (GPT-4o-mini), -39.8% (DeepSeek-Chat) and +9.5% (Claude 3.5 Haiku).
  "Multi-agent workflows reorganize, rather than consistently enhance, model
  performance."
- MetaGPT ([Hong et al.](https://arxiv.org/abs/2308.00352)): role agents with
  executable feedback improved results (+4.2% HumanEval, +5.4% MBPP from the
  feedback). Its software benchmark is small and self-made, and the full
  team cost more per run.
- RouteLLM ([Ong et al.](https://arxiv.org/abs/2406.18665)): routing easy
  requests to a weaker model cut cost "by over 2 times in certain cases"
  without losing quality (chat benchmarks, not agentic coding).

Where the sources disagree: the large gains (+90.2%, +80.8%) are on research
and decomposable analysis. The controlled coding results (SWE-bench,
Terminal-Bench, ClassEval) are flat to negative and depend on the model. For
code, treat parallel writers as unproven and a fresh-context reviewer as the
best-supported extra agent.

## What this means for a rex-crew crew

1. **Start small.** A leader, one implementer and one reviewer or tester
   cover most work. Add a member only for a stream of work that runs in
   parallel and doesn't depend on the others, with its own area (files, a
   directory, or a worktree with `--cwd`). Past three agent members (not
   counting the leader or plain shells), coordination usually costs more
   than it adds.
2. **One writer per change.** Don't split tightly coupled or sequential work
   across members. One implementer owns a change end to end, including its
   tests and fixes after review. Two members never edit the same files at
   once.
3. **A reviewer with fresh context, and a check it can run.** The reviewer
   reads the diff cold, runs the tests (and an E2E when there is one), and
   reports what it ran with the output. Tell it what to skip, or it finds
   something anyway.
4. **One checkpoint before work builds on work.** Results pass a check
   before the next task builds on them: the leader's, or a standing review
   loop the leader set up (implementer -> reviewer -> whoever commits).
   Members don't hand each other new work. That keeps one member's mistake
   from spreading.
5. **Tasks carry their own context.** A member hasn't seen the conversation.
   Each task says the goal, the files, the constraints, what not to touch,
   how to verify and when to stop. A long brief goes in a file
   (`rex-crew send NAME < task.md`). Reports are short and factual, with
   evidence.
6. **Tier effort and model by judgment needed.** High for review and hard
   implementation, medium for routine coding, low for mechanical work (docs,
   renames, chores). The leader mostly plans and routes. A crew costs many
   times a single session in tokens, so every member should earn its place.
7. **Shrink when the signs show.** A member idle across several requests in
   a row (a reviewer is idle between changes by design; count requests, not
   hours), members waiting on each other, redoing each other's work or
   editing the same files, or the leader spending more turns routing than the
   members spend working: merge or remove members with `rex-crew recrew`.
8. **Subagents for side work, not for the change.** The leader and members
   may hand bounded, independent side work to subagents (a survey of many
   files, research, a second review angle) and keep only the conclusion.
   They never write the files of a change someone owns, and never run the
   tests: those stay with the member under the one-writer rule.
