# Multi-agent crews: what the evidence says

Notes for shaping rex-crew's setup guidance (the crew-setup, crew-lead and
crew-recrew skills). Checked against the sources in December 2026; every
number below is from the linked page, with what it measured. Where only an
abstract was read, the text says so.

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
  -19.2% and independent agents +1.7%.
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

**A review in a fresh session beats a second look in the same one.**
Song, [Cross-Context Review](https://arxiv.org/abs/2603.12123) (v2; one
author, one model, Claude Opus 4.6) planted 150 errors in 30 Korean code
files, documents and scripts, and scored each kind of review by F1:

- A fresh session that saw only the artifact scored 28.6%. A second review in
  the session that wrote it scored 21.7% (p=0.004 over three runs).
- A single self-review scored 27.1%, and a fresh reviewer that also got the
  original prompt 23.8%. Neither differs significantly from the fresh session
  (p=0.26 and p=0.057). v1 claimed both did; v2 withdraws that, after leaving
  out one self-review run whose records couldn't be verified. With that run in,
  both would be significant (p=0.043).
- So "if a second review is wanted, a fresh session is the better place for
  it". That a fresh reviewer beats one self-review "is not established by
  these data". The fresh reviews were also in English and the same-session
  ones in Korean, so context isn't the only difference.

Qiu and Gill, [Adversarial Review](https://arxiv.org/abs/2608.18167) (v1; one
model, Claude Sonnet 4.5; no significance tests) had a critic check the
reviewer's findings before the author edits:

- On 105 LiveCodeBench tasks, author, reviewer and critic (3 agents) passed
  87%, and a five-agent review setup 82%. One reviewer alone passed 77%, the
  same as no review, and two independent reviewers 75%.
- On SWE-bench Verified it passed 75.2%, against 72.6% for the five agents and
  71.6% for one agent, at about 4.5x the single agent's tokens.
- On SWE-PRBench (review comments matched to human ones) it first scored
  lowest, F1 0.457 against 0.495 for one reviewer: the two agreed without
  evidence. Settling disagreements by citing code raised it to 0.533.
- The loop can also widen a change: in one case a speculative "what if" from
  the reviewer became an edit that failed the tests.

**A test file isn't evidence by itself.**
Banik et al., [All Smoke, No Alarm](https://arxiv.org/abs/2606.18168) (June
2026) sorted 86,156 test-file patches from 33,596 agent-written pull requests
by the assertions they add:

- 80.2% had weak or no explicit checks: no assertion, or only existence,
  boolean, mock-call or snapshot checks. For newly created test files, 18%
  (Codex) to 67% (Claude Code) had strong ones.
- This is pattern matching on added lines, so an edit to a file that already
  has assertions can count as weak. "Strong" means a value, error, content or
  type check is there, "not that it checks the right property". Codex wrote
  65% of the pull requests.
- It didn't run the tests, or study whether they fail without the change.

**Instruction files: followed, but with mixed results.**

- Gloaguen et al., [Evaluating AGENTS.md](https://arxiv.org/abs/2602.11988)
  (v3; four agent and model pairs, Python issues): files written by an LLM
  didn't change the success rate significantly (-0.5% and -2% on two
  benchmarks) and raised cost by 20% and 23%. Files written by developers
  gave +2.4% (p=0.21, not significant) at up to 19% more cost. Agents
  followed the instructions; repository overviews didn't help them find the
  right files sooner.
- Lulla et al., [On the Impact of AGENTS.md Files](https://arxiv.org/abs/2601.20404)
  (v2; Codex, 124 small pull requests in 10 repositories): with the file,
  median run time fell 28.6% (mean 20.3%) and median output tokens 16.6%.
  Median total tokens didn't fall (+1.3%). Correctness wasn't evaluated.

**One run's cost says little.**
Bai et al., [How Do AI Agents Spend Your Money?](https://arxiv.org/abs/2604.22750)
(v4; twelve models on SWE-bench Verified, four runs per task): on the same task
the most expensive run used about twice the tokens of the cheapest (median
2.03x), and the most expensive runs were no more accurate than mid-priced ones.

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

- Fu et al., [Do More Agents Help?](https://arxiv.org/abs/2606.05670) (v2;
  GPT-4.1, ten benchmarks, none of them repository work): five of six
  multi-agent workflows scored below the single agent overall (-1.71 to -8.76
  points), and one above (+3.05, at 1.27x the tokens). On short coding
  problems more agents mostly helped: all six beat the single agent on MBPP
  (+3.7 to +7.6 points) and four of six on HumanEval (-23.9 to +9.7).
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
and decomposable analysis. The controlled coding results depend on the task
and the model: mostly flat to negative on repository work (SWE-bench,
Terminal-Bench) and mixed on short problems (mostly gains on MBPP and
HumanEval, mostly losses on ClassEval). The gains on SWE-bench above are small
(+3.6 and +1.0 points, no significance tests) and come from review loops
around a single writer. For code, treat parallel writers as unproven. If a
change gets a second review, give it to a fresh context. The evidence doesn't
show that this beats one self-review, and a lone reviewer added nothing on
LiveCodeBench. In the one study that tried it, making the reviewers cite code
helped.

**The gap: standing teams.** We found no controlled study of what rex-crew
runs, a team whose members keep their roles and sessions for days or weeks.
The studies above measure single tasks. The nearest we found in a short search:

- [TheBotCompany](https://arxiv.org/abs/2603.25928) (v2) keeps three permanent
  managers who hire and retire workers. On five hard benchmark problems it
  scored 70.0 against 59.3 for Claude Code on the same model. It took 19
  hours to 9 days per problem and about 1.65x the output tokens per attempt.
  That is the authors' own system on five problems; its four long project runs
  had no baseline.
- [Agent Team Work Zone](https://arxiv.org/abs/2607.22917) (v2), files that let
  a Claude Code team survive restarts, makes "no benchmarking or user-study
  claims".
- [A ten-month case study](https://arxiv.org/abs/2605.26870) (v2, abstract
  only) of one researcher's persistent agent counts activity, not quality or
  time saved.

So the advice below on standing members (when to add, keep or drop one) rests
on single-task results and our own use, not on a study of such teams.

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
   reports what it ran with the output. Each finding points at code or a
   failing run. Tell it what to skip, or it finds something anyway.
   For a behavior change or a fix, the author names a test that fails without
   the change and passes with it, and has run it both ways, or says why that
   isn't practical. The reviewer checks that. A test file alone doesn't show
   this: most test patches in the study above had weak checks or none. The
   study didn't test this practice; it is our answer to that finding.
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
