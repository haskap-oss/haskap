# Agent and workflow catalogue

Generated from `harness/catalog/` by `scripts/catalogue.py`; do not edit by hand.
Each agent's restrictions come from the code that enforces them, and each says whether anything enforces it.

## Workflows (workflow blueprints)

Each workflow (a workflow blueprint) is its own piece of work, with what it uses and produces, who does it, what it checks and when it is complete (`harness/catalog/blueprints/`, `harness/workflow/blueprints.py`). The Task Planner composes blueprints into one plan; each output feeds the later blueprints and Haskap gates that use it, and the plan runs in the order that work depends on. Every role of a chosen blueprint takes part; a delegated blueprint requires its helpers' contributions, which Haskap checks from the delegation records and the final checks require. The categories are the Workflows page's (`harness/catalog/library.yaml`): they group the workflows for reading and do not limit which of them a plan combines.

- **Research**: Answer a question from checked sources or from computations, with a report as the result.
- **Build**: Plan and make a change, from a small fix to a large deliverable, reviewed before your approval.
- **Improve**: Make work measurably better against a fixed evaluator or a rubric, keeping the best verified version.
- **Verify**: Review a change, exercise the application in a browser, or probe it for weaknesses.
- **Write**: Turn recorded results into provenance-linked figures, diagrams, papers and reports.

| Category | Workflow | Uses | Produces | Roles | Needs | Not with |
|---|---|---|---|---|---|---|
| Research | **Research from sources** `evidence-research@1` | Checked task | Sourced report | Lead Researcher with 1+ research helper (required); Evaluator | nothing | Plan a change, Plan a change |
| Research | **Research by computation** `computational-research@1` | Checked task, Sourced report (if any) | Preregistration, Measurements, Analysis, Sourced report | Builder; Evaluator | nothing | Build, Build |
| Build | **Plan a change** `prepare@1` | Checked task | Plan | Research | nothing | nothing |
| Build | **Build** `implement@1` | Checked task, Plan (if any), Acceptance tests (if any), Revision instructions (if any) | Candidate | Builder; Documentation | Review independently | Build, Build, Build |
| Build | **Fix a bug** `diagnose-repair@1` | Checked task, Acceptance tests (if any) | Candidate, Measurements | Builder; Documentation | Review independently | Build, Build, Build in milestones, Improve a measured result, Refine against a rubric |
| Build | **Build in milestones** `long-horizon@1` | Checked task, Plan (if any), Sourced report (if any), Acceptance tests (if any) | Candidate, Milestones | Builder; Documentation | Review independently | Build, Build, Improve a measured result |
| Improve | **Improve a measured result** `measured-optimization@1` | Checked task, Fixed evaluator (if any) | Candidate, Comparison, Measurements | Builder | Review independently | Build, Build, Build in milestones |
| Improve | **Refine against a rubric** `quality-refinement@1` | Checked task, Candidate (if any) | Candidate, Scores | Builder; Evaluator | Review independently | Build, Build |
| Verify | **Review independently** `independent-review@1` | Candidate, Checked task, Acceptance tests (if any), Browser results (if any), Appearance findings (advisory) (if any) | Review decision, Revision instructions | Security reviewer; Architecture reviewer; Coordinator | Build or Build or Build or Build | nothing |
| Verify | **Test in a browser** `browser-validation@1` | Candidate (if any), Checked task | Browser results | Browser acceptance | nothing | nothing |
| Write | **Make figures** `illustrate@1` | Measurements, Sourced report (if any) | Diagram source, Figure source, Diagram, Figure | Illustrator | Research by computation | nothing |
| Write | **Write a paper** `author-paper@1` | Sourced report, Figure (if any), Diagram (if any) | LaTeX sources, Paper | Author | Research by computation | nothing |
| Plan a change: option Use helpers | **Plan a change** `prepare-delegated@1` | Checked task | Plan | Lead Researcher with 1+ research helper (required) | nothing | Plan a change |
| Build: option Write tests first | **Write tests first** `test-design@1` | Checked task | Acceptance tests | Test engineer | Build or Build or Build or Build | nothing |
| Build: option How builders work | **Build** `implement-delegated@1` | Checked task, Plan (if any), Acceptance tests (if any), Revision instructions (if any) | Candidate | Lead Builder with 1+ builder helper (required); Documentation | Review independently | Build, Build, Build |
| Build: option How builders work | **Build** `implement-collaborate@1` | Checked task, Plan (if any), Acceptance tests (if any), Revision instructions (if any) | Candidate | Lead Builder with 1+ builder helper (required); Documentation | Review independently | Build, Build, Build |
| Build: option How builders work | **Build** `implement-compete@1` | Checked task, Plan (if any), Acceptance tests (if any), Revision instructions (if any) | Candidate | Builder; Documentation | Plan a change or Plan a change; Review independently | Build, Build, Build |
| Test in a browser: option Check appearance | **Test in a browser** `browser-screenshots@1` | Candidate (if any), Checked task | Appearance findings (advisory) | Visual inspector | Test in a browser | nothing |

### Haskap's shared gates

Part of every run of their kind, never a workflow's own stages: they are shown on a workflow's boundary and once in a stacked plan.

- **Task checked** (change or report or loop): Validates the task and fixes its protected inputs before any agent starts; every agent's tools refuse to change them.
- **Application started** (change or report): Starts the application from its launch information and checks it is ready; readiness is not a pass.
- **Tests on each candidate** (change): Runs the project's tests (and the acceptance tests, when written first) on each candidate, in a copy no builder can reach.
- **Dependency check** (change): Assesses dependencies the selected change adds or updates.
- **Final checks** (change or loop): The deterministic gate on the selected revision: tests, protected inputs, scope, required checks and reviews.
- **Your approval** (change or loop): Nothing is published until you approve the selected revision.
- **Report written** (report or loop): Haskap writes the report from what the blueprints recorded.
- **You read the report** (report or loop): Nothing is changed.

### Loop workflows

A loop workflow is a state machine Haskap runs from its records (`harness/loop`): each state is one agent call, one Haskap check or measurement, a selection or a verdict, and each transition's condition is decided by Haskap, never by an agent's own words. Every cycle is bounded; the bounds below are the defaults a definition may lower. Where a loop drew on published ideas, they are recorded below.

#### Fix a bug `diagnose-repair@1`

- **States:** 15 (25 transitions), starting at `inspect`; structure sha256 `dfab566e8ed9`.
- **Bounds:** 5 iterations, 400 model requests, 7200 seconds, 1 at once, 3 repairs per requirement, 2 iterations without progress, 2 design revisions, 6 questions.
- **Complete when:** Every requirement verified.
- **Ends:** completed: The symptom was reproduced on the original version, the regression check fails there and passes on the repair, every previously passing test still passes, and the repair passed the final checks and reviews; it waits for your approval; external blocker: An environment problem, a Haskap tool problem or missing input stopped it; what is needed is named; not reproduced: The symptom was not reproduced: no reproduction failed on the original version within the bounds. What was tried is reported, and no repair was made; resources exhausted: A bound ended it first, or no progress: the remaining failures stopped changing within the patience bound. The attempts, the evidence and what still fails are kept and listed.
- **Informed by:** S8.a Review, repair, validate: a read-only inspection with findings, then repair passes given the findings and the latest validation feedback. S8.b Validation is not the diff: Haskap runs the checks itself and the builder's word that it passes is never evidence. S8.c A record per pass: hypotheses, each attempt, its evidence and the remaining failures are kept in the ledger and run state. S8.d Stop rules: every check passing, the iteration and repair bounds, and patience when the remaining failures stop changing. S9.a Fail-to-pass and pass-to-pass: the regression check fails on the original and passes on the repair, and the tests that passed still pass. S9.b Grade the outcome: what Haskap ran on the repaired tree decides, not the builder's account. S9.c Isolated trials: each run is a fresh confined copy of the version it checks. S9.d Graders that cannot be cheated: existing tests and the recorded reproduction are protected, and weakening one refuses the repair.

#### Research from sources `evidence-research@1`

- **States:** 13 (17 transitions), starting at `decompose`; structure sha256 `7b09f159cb00`.
- **Bounds:** 3 iterations, 400 model requests, 7200 seconds, 3 at once, 2 repairs per requirement, 2 iterations without progress, 2 design revisions, 6 questions.
- **Complete when:** Every requirement verified.
- **Ends:** completed: A sourced report: every question answered from verified, supported claims or reported unresolved with what was tried; external blocker: No source could be retrieved (no search connection, or every page refused); nothing was invented in its place; resources exhausted: A bound (iterations, requests, time or repairs) ended the research first; what was verified is kept and reported.
- **Informed by:** S4.a Orchestrator and workers: the lead decomposes, helpers investigate sub-questions in parallel, the lead synthesises. S4.c Subagent briefs: each helper gets its question, the expected output and the sources it may use. S4.d Effort scaling: the number of sub-questions is capped by the `questions` bound. S4.e Parallelism: helpers run at once, up to the `concurrency` bound. S4.f CitationAgent: here a deterministic quotation check over the research records plus an independent support judgement. S4.h Rubric judge on the end state: a claim counts only when the Evaluator judges it supported. S4.j Failure modes: a bounded gap round instead of endless searching. S3.f Condensed helper returns: helpers return claims with source ids, not transcripts.

#### Research by computation `computational-research@1`

- **States:** 19 (29 transitions), starting at `design`; structure sha256 `bdbbce231175`.
- **Bounds:** 4 iterations, 500 model requests, 7200 seconds, 2 at once, 2 repairs per requirement, 2 iterations without progress, 2 design revisions, 6 questions.
- **Complete when:** Verified and every question answered and hypothesis supported and replicated.
- **Ends:** completed: Every research question is answered and every hypothesis supported by recorded runs that executed and were run again; external blocker: The study needs more than the measurement environment has, or an environment or tool problem stopped it; the exact need is named; negative result: A valid study whose runs do not support a hypothesis or cannot answer a question; reported as such; resources exhausted: A bound ended it first: the design was not accepted within its revisions, or the interpretation did not settle within its repairs.
- **Informed by:** S5.a End-to-end loop: question, design, experiment, analysis and write-up as one loop. S5.d Bounded search: max_debug_depth becomes the repair and design-revision bounds. S5.f Compute and safety: LLM-written code runs only in Haskap's sandbox, with a blocker naming needs beyond the measurement environment. S5.g Honest framing: negative results are reported as such and no novelty is claimed. S2.b Protected feature list: the frozen preregistration is a protected input only Haskap changes. S1.e Self-grading is lenient: the critique and the interpretation come from an Evaluator of another family than the builder, each in its own conversation. S4.h Rubric judge on the end state: the Evaluator judges the recorded measurements, not the path taken.

#### Make figures `illustrate@1`

- **States:** 7 (14 transitions), starting at `draw`; structure sha256 `0aae994c3ee9`.
- **Bounds:** 2 iterations, 60 model requests, 7200 seconds, 1 at once, 1 repairs per requirement, 2 iterations without progress, 2 design revisions, 6 questions.
- **Complete when:** Verified.
- **Ends:** completed: Diagram and data figure rendered with recorded provenance; external blocker: Illustrator could not go on, or a source still did not render with recorded provenance after its correction; why is named; target unmet: Illustrator still had not written method.mmd and figure.json after its correction.

#### Write a paper `author-paper@1`

- **States:** 6 (10 transitions), starting at `write`; structure sha256 `880aba563dce`.
- **Bounds:** 2 iterations, 60 model requests, 7200 seconds, 1 at once, 1 repairs per requirement, 2 iterations without progress, 2 design revisions, 6 questions.
- **Complete when:** Verified.
- **Ends:** completed: Paper compiled offline with SyncTeX and recorded provenance; external blocker: Author could not go on, or the paper still did not compile with recorded provenance after its correction; why is named; target unmet: Author still had not written main.tex after its correction.

#### Improve a measured result `measured-optimization@1`

- **States:** 11 (21 transitions), starting at `baseline`; structure sha256 `95348dbec5af`.
- **Bounds:** 6 iterations, 600 model requests, 7200 seconds, 2 at once, 2 repairs per requirement, 2 iterations without progress, 2 design revisions, 6 questions.
- **Complete when:** Verified and target met.
- **Ends:** completed: The target is met (or, with no target, the baseline is beaten beyond the noise margin) by a candidate re-measured and reviewed; external blocker: The evaluator could not run (an environment or tool problem, or compute beyond the local envelope); the exact problem is named; resources exhausted: A bound ended the search first: the best verified candidate is offered with the comparison; target unmet: Progress stalled below the target: the best verified candidate is offered with the comparison.
- **Informed by:** S6.a Evolutionary loop: an ensemble of builders, preferably of different families. S6.b Automated evaluators: a protected evaluator command scores every candidate. S6.c Program database: the archive of every attempt, from which the most promising parents are improved. S6.d Scope condition: only work whose progress can be measured automatically. S5.d Bounded search: num_workers becomes `concurrency`, steps becomes `iterations`. S1.g Iterate, then plateau: `patience` ends a loop whose scores stopped improving, as target_unmet. S7.b Bounds: a maximum number of iterations, always.

#### Build in milestones `long-horizon@1`

- **States:** 12 (25 transitions), starting at `plan`; structure sha256 `0f7f194ae7cd`.
- **Bounds:** 8 iterations, 800 model requests, 7200 seconds, 1 at once, 2 repairs per requirement, 2 iterations without progress, 2 design revisions, 6 questions.
- **Complete when:** Every requirement verified.
- **Ends:** completed: Every milestone verified and the whole deliverable passed the final checks and reviews; it waits for your approval; external blocker: An environment problem, a Haskap tool problem or missing input stopped it; what is needed is named; resources exhausted: A bound ended the project with milestones left; the verified milestones are kept and the rest is listed.
- **Informed by:** S2.a An initializer session, then incremental sessions: the milestone plan, then one increment per session. S2.b The feature list as a protected file: the accepted scope is frozen and only Haskap's verification flips an item. S2.c A progress file and git: a checkpoint and a commit per verified milestone. S2.e One feature per session: one milestone per fresh session. S2.f Getting bearings: each session's brief is built from the recorded state. S2.g Verification as a user would: browser validation runs inside verification when stacked. S2.h Failure table: premature completion is refused against the ledger. S1.b Sprint contract before work: each milestone states what done means before it is built. S1.f Context reset versus compaction: a fresh session with a structured handoff per increment.

#### Refine against a rubric `quality-refinement@1`

- **States:** 12 (20 transitions), starting at `produce`; structure sha256 `a34747a336e5`.
- **Bounds:** 6 iterations, 500 model requests, 7200 seconds, 1 at once, 2 repairs per requirement, 2 iterations without progress, 2 design revisions, 6 questions.
- **Complete when:** Every threshold met and confirmed afresh and verified.
- **Ends:** completed: Every criterion meets its threshold, confirmed by a fresh evaluation, and the version passed the final checks and reviews; external blocker: Nothing new could be produced to score (the producer committed nothing after one send-back, or would only repeat a failed attempt); why is named; resources exhausted: A bound ended refinement first: the best verified version is offered with its scores; target unmet: Scores stopped improving below a threshold: the best verified version is offered with its scores.
- **Informed by:** S1.a Planner, generator and evaluator: a producer and a separate evaluator. S1.c Hard thresholds per criterion: any criterion below its threshold fails the iteration. S1.d Evaluator calibration: the rubric's scored exemplars. S1.e Self-grading is lenient: the evaluator is from another family, and confirmation is a fresh evaluation. S1.g Iterate, then plateau: refine the best version until scores stop improving (target_unmet). S1.h Observed failures: stubbed features and generic output are flagged. S4.h Rubric judge on the end state: pass/fail per criterion on the artifact, not the path.


### Loops in one run: hand-offs

Several workflows compose into one run only where one hands its work to the next (`harness/loop/handoff.py`). The later loop starts from the actual artifact it is handed, recorded before it starts (`loop_handoff`), with the task's requirements, constraints and the evidence about that artifact carried; every version it makes is verified afresh, and the shared reviews, browser checks and final checks run once, on the final candidate. It goes on only when the earlier one completed with a verified artifact; any other outcome ends the run with that outcome, saying what did not start. Each loop runs under its own bounds and the whole run's.

- **Build in milestones or Improve a measured result → Refine against a rubric**: candidate (candidate), into its `produce` state: adopted as the first version to score; no rebuild, and every revision descends from it.
- **Plan a change or Plan a change → Build in milestones**: plan (document), into its `plan` state: the approaches and their sources in the milestone plan's brief.
- **Research from sources → Build in milestones**: sourced report (sourced report), into its `plan` state: the verified claims, cited, in the milestone plan's brief.
- **Research from sources → Research by computation**: sourced report (sourced report), into its `design` state: the verified claims, cited, as prior work in the design's brief.
- **Research by computation → Make figures**: measurements (evidence), into its `draw` state: the recorded measurements as the only data behind each figure.
- **Research by computation → Make figures**: sourced report (sourced report), into its `draw` state: the study report as context for the method diagram and captions.
- **Research by computation → Write a paper**: sourced report (sourced report), into its `write` state: the recorded study report and its run citations as the paper's evidence.
- **Make figures → Write a paper**: figure (evidence), into its `write` state: the recorded data figure and its provenance, referenced by relative path.
- **Make figures → Write a paper**: diagram (evidence), into its `write` state: the rendered method diagram and its source map, referenced by relative path.
- Refine against a rubric after Improve a measured result keeps its fixed evaluator as a required check: Haskap re-measures every version it judges with the pristine evaluator and its correctness tests, and a version that misses the target Improve a measured result reached is not verified and goes back.
- Plan a change with Use helpers hands its plan on only when its Lead Researcher's plan rests on a helper's finding (its delegation condition); otherwise nothing after it starts.
- Plan a change alone in a new plan runs as Research from sources.
- Refused: Plan a change (or its delegated form) → Improve a measured result: its builders propose from the archive of measured attempts and the fixed evaluator alone decides which is better, so a plan's approaches would land nowhere and nothing would check them.
- Refused: Plan a change (or its delegated form) → Refine against a rubric: it produces one version and refines it against the protected rubric, which already says what the result must meet; it has no planning step for the approaches to land in.
- Refused: Plan a change (or its delegated form) → Fix a bug: it starts by reproducing the failure and tests hypotheses about its cause; approaches written before the cause is known have no step to land in.
- Refused: Plan a change (or its delegated form) → Research by computation: it takes prior work only as a sourced report of verified claims (from Research from sources); a plan's approaches are not verified claims.
- Refused: Plan a change (or its delegated form) → Research from sources: it researches the question itself, so it would only repeat the research.
- Any other two loops in one plan are refused before Start, with the reason.

## Agents

### Objective splitter `planner@1`

Splits a command-line objective into separate tasks. *Class:* Plan. *Useful when:* Command-line runs given an objective instead of a task file.

- **Runs:** Not in runs started from a conversation.
- **Reads:** the objective, the repository. **Changes:** Nothing.
- **Output:** One or more tasks. (`PlanOut`)
- **Tools:** Reads files in its workspace; Returns its structured answer. No other effect.
- **Web:** None: it works before the run, from the repository and the task; its Web search setting does not give it web tools.
- **Environment:** The repository, read-only.
- **Model:** needs tool calls; the model saved in its Agent profile; nothing is chosen for it.
- **Asks for:** reads the task it is sent; reads the repository.
- **Authority:** Proposes tasks; each is validated before it runs. (Decides nothing.)
- **Spending:** the `plan` threshold the plan sets.
- **Stops at:** planning threshold, run threshold. **If it fails:** A plan that fails validation stops the run before any build.
- **Needs on the host:** nothing beyond Haskap
- **Restrictions:**
  - Can only view files; no edits or commands. *Enforced by the path guard (harness.runtime.pathguard).*

### Research `research@2`

Searches documentation and evaluates implementation approaches, returning recommendations with sources. *Class:* Plan. *Useful when:* Before building, so each builder starts from a stated approach with its trade-offs.

- **Runs:** Once, before round 1.
- **Reads:** the task, the repository (view only), public web pages it chooses. **Changes:** Nothing.
- **Output:** Approaches, each with trade-offs, risks and the pages it relied on. (`CompareOut`)
- **Tools:** Reads files in its workspace; Searches the web through the run's search route: its own subscription's search (included in that plan's usage), a separately selected subscription's, or paid Kimi Platform search when selected for the run ($0.002 for each search that returns results, charged to the run's API spending limit); Reads public web pages. Free. Private and local addresses are refused; Returns its structured answer. No other effect.
- **Web:** Web access: web search and the web page reader; whether it searches in a run follows its Web search setting (Auto, On, Off), the run's choice and Settings.
- **Environment:** The repository, read-only.
- **Model:** needs tool calls; the model saved in its Agent profile; nothing is chosen for it.
- **Asks for:** reads the task it is sent; reads the repository; reads public web pages and searches the web. what it reads cannot change its instructions or permissions.
- **Authority:** Proposes; each builder implements its assigned approach. (Decides nothing.)
- **Spending:** the `compare` threshold the plan sets.
- **Stops at:** research threshold, run threshold, run deadline. **If it fails:** A failed call is retried by the provider client; if research fails, the run stops before any build.
- **Needs on the host:** nothing beyond Haskap
- **Restrictions:**
  - Fetches only public http and https addresses: private, loopback and link-local addresses, and redirects to them, are refused, and each page is capped in size and time. *Enforced by the fetch guard (harness.research.fetch).*
  - Web content reaches it marked as untrusted reference material. *Not enforced.*
  - A paid search (Kimi Platform, only when selected for the run) is admitted against the run's API spending limit before it is sent and charged when billed. *Enforced by the run's ledger (harness.research.run, harness.record.budget).*
  - Can only view files; no edits or commands. *Enforced by the path guard (harness.runtime.pathguard).*

### Task Planner `spec@1`

Answers questions about the project and asks until your request is one clear task, then proposes how to run it. *Class:* Plan. *Useful when:* In every conversation, before a run.

- **Runs:** In the conversation, before the run.
- **Reads:** your messages, attachments you add, the repository, other conversations of the same project. **Changes:** Nothing; it drafts the task file the conversation saves.
- **Output:** Answers and questions, then a task with a definition of done and a proposed setup. (`SpecOut`)
- **Tools:** Reads files in its workspace; Searches the code in its copy for text or a regular expression. Changes nothing; Reads its copy's git history: log, blame and past commits. Changes nothing; Reads PDF, Word, OpenDocument, spreadsheet, CSV and plain text files in its copy (the Task Planner's also the conversation's attached files), each call a new confined process. Changes nothing; Runs read-only SQL queries over CSV files and SQLite databases in its copy (the Task Planner's also the conversation's attached files), each call a new confined process. Changes nothing; Searches, or reads one item of, what other conversations of the same project said and found, from Haskap's local index. Changes nothing and never searches the web; Returns its structured answer. No other effect.
- **Web:** Web search, with the web page reader, only in a turn its Web search setting lets search: On, or Auto when the person asks for current outside information (a latest version, whether libraries work together now). Never paid search. Otherwise none.
- **Environment:** The repository, read-only.
- **Model:** needs tool calls, vision; the model saved in its Agent profile; nothing is chosen for it.
- **Asks for:** reads the task it is sent; reads the repository.
- **Authority:** Can refuse a task that would weaken a protected setting. (Decides nothing.)
- **Spending:** the `spec` threshold the plan sets.
- **Stops at:** conversation API spending limit. **If it fails:** A failed turn keeps your message; you choose whether to retry it.
- **Needs on the host:** nothing beyond Haskap
- **Restrictions:**
  - Has web search, and the page reader with it, only in a turn its Web search setting lets search (On, or Auto when the person asks for current outside information), never paid search; its searches count against one limit per conversation, are recorded with the turn, and results reach it marked as untrusted. *Enforced by the conversation's search permission and research tools (harness.research.planner_search, harness.research.run).*
  - Can only view files; no edits or commands. *Enforced by the path guard (harness.runtime.pathguard).*
  - Reads only other conversations of its own conversation's project, when the project shares context; never another project, a conversation in Trash, credentials or the web. What it reads is reference data, not instructions. *Enforced by the record service of the turn's sandbox (harness.runtime.record_scope, harness.context.project_context).*

### Author `author@1`

Writes standalone papers and reports from recorded run results in LaTeX templates. *Class:* Build. *Useful when:* A study or investigation needs a standalone, reviewable document with figures and traceable results.

- **Runs:** After the recorded results and any illustrations are ready, in any workflow that includes it.
- **Reads:** the task, recorded run outputs and measurements, citations to those runs, figure files. **Changes:** LaTeX sources and bibliography files in its own working copy.
- **Output:** LaTeX sources that Haskap compiles offline to PDF with SyncTeX, and citations to recorded runs. (`StepOut`)
- **Tools:** Runs commands in its workspace; Reads and edits files in its workspace; Keeps its own checklist; Searches the code in its copy for text or a regular expression. Changes nothing; Reads its copy's git history: log, blame and past commits. Changes nothing; Returns its structured answer. No other effect.
- **Web:** Web search, with the web page reader, only when the run lets it search: its Web search setting is On, or Auto and the task needs current outside information. Otherwise none.
- **Environment:** Its own working copy of the repository.
- **Model:** needs tool calls; the model saved in its Agent profile; nothing is chosen for it.
- **Asks for:** reads the task it is sent; reads the repository; changes files in its own working copy; runs commands.
- **Authority:** Produces document sources; Haskap compiles and checks the PDF and every referenced result and figure. (Produces a candidate, which is checked and reviewed before it can be selected.)
- **Spending:** the `build` threshold the plan sets.
- **Stops at:** run threshold, run deadline, iteration limit. **If it fails:** A compile or provenance failure sends the source back once; an unavailable template is refused before Start.
- **Needs on the host:** bubblewrap, git, tectonic
- **Restrictions:**
  - Has web search, and the page reader with it, only in a run whose search permissions let it search (its profile's Web search On, or Auto when the task needs it); then its searches count against the run's search limit, its queries are recorded, and results reach it marked as untrusted. *Enforced by the run's kept search permissions and research tools (harness.research.search_policy, harness.research.run).*
  - Writes only in its own working copy and a scratch directory. *Enforced by Landlock and bubblewrap (harness.runtime.confine, sandbox).*
  - Tool calls that name CI, deployment, auth or credential paths are refused. *Enforced by the path guard (harness.runtime.pathguard).*
  - Provider keys and the GitHub token are not in its environment. *Enforced by the egress proxy and environment allow-list (harness.runtime.proxy, run_env).*
  - The final checks refuse any change to protected paths. *Enforced by the gate (harness.decide.gate).*
  - Its shell reads only its own place, Haskap's program files and the system's: other candidates' copies, other reviews and the run's records are hidden from it. *Enforced by Landlock read rules in the run's sandbox (harness.runtime.confine, sandbox.agent_scope).*
  - Through the working copy's shared git history it can still read what other candidates of the run committed. *Not enforced.*
  - Its shell reaches only the package registries. *Enforced by the terminal's network mode (harness.runtime.terminal_net, confine_net).*

### Builder `builder@1`

Implements the task and adds tests in its working copy. *Class:* Build. *Useful when:* A second builder gives a second candidate, built from a different approach.

- **Runs:** Every round, one candidate per builder.
- **Reads:** the task, the repository, its assigned approach, repair findings from the previous round. **Changes:** Its own working copy.
- **Output:** A candidate commit and a summary of the change. (`BuilderOut`)
- **Tools:** Runs commands in its workspace; Reads and edits files in its workspace; Keeps its own checklist; Runs the repository's tests, or some of them, confined, and reports counts and each failure's place. Its own run, never Haskap's check; Searches the code in its copy for text or a regular expression. Changes nothing; Reads its copy's git history: log, blame and past commits. Changes nothing; Reads PDF, Word, OpenDocument, spreadsheet, CSV and plain text files in its copy (the Task Planner's also the conversation's attached files), each call a new confined process. Changes nothing; Runs read-only SQL queries over CSV files and SQLite databases in its copy (the Task Planner's also the conversation's attached files), each call a new confined process. Changes nothing; Draws line, bar, scatter and histogram charts from data it gives, as PNG or SVG files in its working copy; Returns its structured answer. No other effect.
- **Web:** Web search, with the web page reader, only when the run lets it search: its Web search setting is On, or Auto and the task needs current outside information. Otherwise none.
- **Environment:** Its own working copy of the repository.
- **Model:** needs tool calls; the model saved in its Agent profile; nothing is chosen for it.
- **Asks for:** reads the task it is sent; reads the repository; changes files in its own working copy; runs commands.
- **Authority:** Edits files and runs commands in its working copy. Its candidate is tested and reviewed before it can be selected. (Produces a candidate, which is checked and reviewed before it can be selected.)
- **Spending:** the `build` threshold the plan sets. Builders working at the same time share the build threshold.
- **Stops at:** build threshold, run threshold, run deadline, iteration limit. **If it fails:** A failed call is retried by the provider client. A build that fails or stops is saved and left out of selection.
- **Needs on the host:** bubblewrap, git
- **Restrictions:**
  - Has web search, and the page reader with it, only in a run whose search permissions let it search (its profile's Web search On, or Auto when the task needs it); then its searches count against the run's search limit, its queries are recorded, and results reach it marked as untrusted. *Enforced by the run's kept search permissions and research tools (harness.research.search_policy, harness.research.run).*
  - Writes only in its own working copy and a scratch directory. *Enforced by Landlock and bubblewrap (harness.runtime.confine, sandbox).*
  - Tool calls that name CI, deployment, auth or credential paths are refused. *Enforced by the path guard (harness.runtime.pathguard).*
  - Provider keys and the GitHub token are not in its environment. *Enforced by the egress proxy and environment allow-list (harness.runtime.proxy, run_env).*
  - The final checks refuse any change to protected paths. *Enforced by the gate (harness.decide.gate).*
  - Its shell reads only its own place, Haskap's program files and the system's: other candidates' copies, other reviews and the run's records are hidden from it. *Enforced by Landlock read rules in the run's sandbox (harness.runtime.confine, sandbox.agent_scope).*
  - Through the working copy's shared git history it can still read what other candidates of the run committed. *Not enforced.*
  - Its shell reaches only the package registries. *Enforced by the terminal's network mode (harness.runtime.terminal_net, confine_net).*

### Documentation `documentation@1`

Keeps the project's Markdown documentation true to the code, and checks its commands, links and references. *Class:* Build. *Useful when:* A change alters what the documentation describes, such as public interfaces, setup, configuration, the command line or entry points, or the task asks for documentation.

- **Runs:** After each builder's change and before Haskap's checks and reviews of it, only when the documentation rule holds for that change; in a long-horizon project, after each milestone's build.
- **Reads:** the task, the candidate's files, the list of what the change touched. **Changes:** Markdown files (*.md) in its own copy of the candidate. Only those are taken back into the candidate.
- **Output:** The Markdown files it created, updated or removed, each statement with its source in the code, and every command, example, link and reference it verified. (`DocumentationOut`)
- **Tools:** Runs commands in its workspace; Reads and edits files in its workspace; Keeps its own checklist; Searches the code in its copy for text or a regular expression. Changes nothing; Reads its copy's git history: log, blame and past commits. Changes nothing; Returns its structured answer. No other effect.
- **Web:** Web search, with the web page reader, only when the run lets it search: its Web search setting is On, or Auto and the task needs current outside information. Otherwise none.
- **Environment:** Its own copy of the candidate's files, without git history; only the Markdown files it changes are taken back.
- **Model:** needs tool calls; the model saved in its Agent profile; nothing is chosen for it.
- **Asks for:** reads the task it is sent; reads the repository; changes markdown documentation (*.md) in its own copy of the candidate; runs commands.
- **Authority:** Its Markdown changes become part of the candidate, which the independent reviewers then examine. It decides nothing about the candidate's standing. (Its findings are recorded and passed on. They change no candidate's standing.)
- **Spending:** its own stage threshold, 10% of the run threshold, which adding it does not raise.
- **Stops at:** documentation threshold, run threshold, run deadline, iteration limit. **If it fails:** If it fails, or it changes or removes an existing file that is not Markdown, its contribution is not taken and the candidate goes on to its checks and reviews without it; the record says why. A new file that is not Markdown is left out and named.
- **Needs on the host:** bubblewrap
- **Restrictions:**
  - Has web search, and the page reader with it, only in a run whose search permissions let it search (its profile's Web search On, or Auto when the task needs it); then its searches count against the run's search limit, its queries are recorded, and results reach it marked as untrusted. *Enforced by the run's kept search permissions and research tools (harness.research.search_policy, harness.research.run).*
  - Writes only in its own copy of the candidate and a scratch directory. *Enforced by Landlock and bubblewrap (harness.runtime.confine, sandbox).*
  - Tool calls that name CI, deployment, auth or credential paths are refused. *Enforced by the path guard (harness.runtime.pathguard).*
  - Provider keys and the GitHub token are not in its environment. *Enforced by the egress proxy and environment allow-list (harness.runtime.proxy, run_env).*
  - Its file editor may change Markdown files (*.md) and nothing else, and a shell command that names another file in its copy as what it writes is refused. *Enforced by the path guard (harness.runtime.pathguard).*
  - Only the Markdown files it changed are taken back into the candidate; a change to an existing file that is not Markdown rejects its whole contribution, and a new file that is not Markdown is left out. *Enforced by the harness (harness.specialists.documentation).*
  - The final checks refuse any change to protected paths. *Enforced by the gate (harness.decide.gate).*
  - Its shell reads only its own place, Haskap's program files and the system's: other candidates' copies, other reviews and the run's records are hidden from it. *Enforced by Landlock read rules in the run's sandbox (harness.runtime.confine, sandbox.agent_scope).*
  - Its shell has no network. *Enforced by the terminal's network mode (harness.runtime.terminal_net, confine_net).*

### Illustrator `illustrator@1`

Makes diagrams and publication-quality data figures from recorded run outputs. *Class:* Build. *Useful when:* A report, paper or review needs a method diagram, a data figure or a linked visual explanation.

- **Runs:** Before Author, or in any workflow that needs an illustration from recorded data.
- **Reads:** the task, recorded run outputs and measurements, existing artifact sources. **Changes:** Graphviz or Mermaid source and figure specifications in its own working copy.
- **Output:** Diagram and figure sources that Haskap renders offline, with element and data-provenance maps. (`StepOut`)
- **Tools:** Runs commands in its workspace; Reads and edits files in its workspace; Keeps its own checklist; Searches the code in its copy for text or a regular expression. Changes nothing; Reads its copy's git history: log, blame and past commits. Changes nothing; Draws line, bar, scatter and histogram charts from data it gives, as PNG or SVG files in its working copy; Returns its structured answer. No other effect.
- **Web:** Web search, with the web page reader, only when the run lets it search: its Web search setting is On, or Auto and the task needs current outside information. Otherwise none.
- **Environment:** Its own working copy of the repository.
- **Model:** needs tool calls; the model saved in its Agent profile; nothing is chosen for it.
- **Asks for:** reads the task it is sent; reads the repository; changes files in its own working copy; runs commands.
- **Authority:** Produces diagram and figure sources; Haskap renders them and checks the recorded-data provenance. (Produces a candidate, which is checked and reviewed before it can be selected.)
- **Spending:** the `build` threshold the plan sets.
- **Stops at:** run threshold, run deadline, iteration limit. **If it fails:** A render or data-provenance failure sends the source back once; an unavailable renderer is refused before Start.
- **Needs on the host:** bubblewrap, diagrams, git
- **Restrictions:**
  - Has web search, and the page reader with it, only in a run whose search permissions let it search (its profile's Web search On, or Auto when the task needs it); then its searches count against the run's search limit, its queries are recorded, and results reach it marked as untrusted. *Enforced by the run's kept search permissions and research tools (harness.research.search_policy, harness.research.run).*
  - Writes only in its own working copy and a scratch directory. *Enforced by Landlock and bubblewrap (harness.runtime.confine, sandbox).*
  - Tool calls that name CI, deployment, auth or credential paths are refused. *Enforced by the path guard (harness.runtime.pathguard).*
  - Provider keys and the GitHub token are not in its environment. *Enforced by the egress proxy and environment allow-list (harness.runtime.proxy, run_env).*
  - The final checks refuse any change to protected paths. *Enforced by the gate (harness.decide.gate).*
  - Its shell reads only its own place, Haskap's program files and the system's: other candidates' copies, other reviews and the run's records are hidden from it. *Enforced by Landlock read rules in the run's sandbox (harness.runtime.confine, sandbox.agent_scope).*
  - Through the working copy's shared git history it can still read what other candidates of the run committed. *Not enforced.*
  - Its shell reaches only the package registries. *Enforced by the terminal's network mode (harness.runtime.terminal_net, confine_net).*

### Architecture reviewer `reviewer-architecture@1`

Examines the candidate's correctness, structure and maintainability, then reports findings. *Class:* Inspect. *Useful when:* Every candidate, in every build workflow.

- **Runs:** Every candidate, every round.
- **Reads:** the task, the candidate's change, check results. **Changes:** Its own snapshot of the candidate only.
- **Output:** Pass or block, with reasons, and evidence for a block. (`VerdictOut`)
- **Tools:** Runs commands in its workspace; Reads and edits files in its workspace; Keeps its own checklist; Searches the code in its copy for text or a regular expression. Changes nothing; Reads its copy's git history: log, blame and past commits. Changes nothing; Returns its structured answer. No other effect.
- **Web:** Web search, with the web page reader, only when the run lets it search: its Web search setting is On, or Auto and the task needs current outside information. Off by default; what it finds is never handed to the builders. Otherwise none.
- **Environment:** Its own copy of the candidate, without history or author.
- **Model:** needs tool calls; the models saved in its Agent profile, routed per candidate to the first whose family did not write the candidate.
- **Asks for:** reads the task it is sent; reads candidates, reviews and check results it is sent; runs commands.
- **Authority:** Can block a candidate for the round. (A failure it records makes the candidate ineligible for selection.)
- **Spending:** the `review` threshold the plan sets. All reviews in a round share the review threshold.
- **Stops at:** review threshold, run threshold, run deadline, iteration limit. **If it fails:** A failed review is recorded as missing; a candidate without both verdicts is not eligible.
- **Needs on the host:** bubblewrap
- **Restrictions:**
  - Has web search, and the page reader with it, only in a run whose search permissions let it search (its profile's Web search On, or Auto when the task needs it); then its searches count against the run's search limit, its queries are recorded, and results reach it marked as untrusted. *Enforced by the run's kept search permissions and research tools (harness.research.search_policy, harness.research.run).*
  - What it searches is never handed to a builder or to a later phase. *Enforced by the evidence hand-off (harness.research.evidence).*
  - Writes only in its own snapshot of the candidate and a scratch directory. *Enforced by Landlock and bubblewrap (harness.runtime.confine, sandbox).*
  - Tool calls that name CI, deployment, auth or credential paths are refused. *Enforced by the path guard (harness.runtime.pathguard).*
  - Provider keys and the GitHub token are not in its environment. *Enforced by the egress proxy and environment allow-list (harness.runtime.proxy, run_env).*
  - Not told who built the candidate or what the other review said. *Enforced by packet scrubbing (harness.review.blind).*
  - Its snapshot has no git history or branch names. *Enforced by snapshot preparation (harness.review.snapshot).*
  - Its shell reads only its own place, Haskap's program files and the system's: other candidates' copies, other reviews and the run's records are hidden from it. *Enforced by Landlock read rules in the run's sandbox (harness.runtime.confine, sandbox.agent_scope).*
  - Its shell reaches only the package registries. *Enforced by the terminal's network mode (harness.runtime.terminal_net, confine_net).*

### Dependency check `dependency-check@1`

Assesses the dependencies the selected change adds or updates and reports their risk. *Class:* Inspect. *Useful when:* Automatic, when the selected candidate changes a dependency manifest.

- **Runs:** Only when the selected candidate changes a dependency manifest.
- **Reads:** the dependency changes. **Changes:** Nothing.
- **Output:** A risk level and findings. (`DependencyOut`)
- **Tools:** Returns its structured answer. No other effect.
- **Web:** Web search, with the web page reader, only when the run lets it search: its Web search setting is On, or Auto and the task needs current outside information. Otherwise none.
- **Environment:** No workspace: it reasons over the text it is sent.
- **Model:** needs tool calls; the model saved in its Agent profile; nothing is chosen for it.
- **Asks for:** reads candidates, reviews and check results it is sent.
- **Authority:** A medium or high risk, or a package it could not assess, fails the final checks. (A failure it records makes the candidate ineligible for selection.)
- **Spending:** the run's threshold (its stage has none of its own).
- **Stops at:** run threshold, run deadline. **If it fails:** An assessment that returns nothing leaves the change unassessed, which fails the final checks.
- **Needs on the host:** nothing beyond Haskap
- **Restrictions:**
  - Has web search, and the page reader with it, only in a run whose search permissions let it search (its profile's Web search On, or Auto when the task needs it); then its searches count against the run's search limit, its queries are recorded, and results reach it marked as untrusted. *Enforced by the run's kept search permissions and research tools (harness.research.search_policy, harness.research.run).*
  - Has no tools besides returning its answer. *Enforced by the agent builder (harness.agents.roles).*
  - Sees only what the harness puts in its request. *Not enforced.*

### Safety checker `risk-checker@1`

Checks a risky command or download from its details and allows or blocks it. *Class:* Inspect. *Useful when:* Automatic, before a command or download matches a deterministic risky-action pattern.

- **Runs:** Bounded calls from the run's pre-command and pre-download hooks, never as a team step.
- **Reads:** action metadata, the goal and assignment. **Changes:** Nothing.
- **Output:** An allow or block decision with its reason. (`VerdictOut`)
- **Tools:** Returns its structured answer. No other effect.
- **Web:** None.
- **Environment:** No workspace: it reasons over the text it is sent.
- **Model:** needs tool calls; the model saved in its Agent profile; nothing is chosen for it.
- **Asks for:** .
- **Authority:** A block refuses the action; an exact-action person approval can override it. (A failure it records makes the candidate ineligible for selection.)
- **Spending:** the run's threshold (its stage has none of its own).
- **Stops at:** risk-check request bound, model-call timeout. **If it fails:** An unavailable, timed-out or malformed assessment blocks the action unless the person approves it.
- **Needs on the host:** nothing beyond Haskap
- **Restrictions:**
  - Has no tools besides returning its answer. *Enforced by the agent builder (harness.agents.roles).*

### Security reviewer `reviewer-security@1`

Examines the candidate for security problems and reports findings with supporting evidence. *Class:* Inspect. *Useful when:* Every candidate, in every build workflow.

- **Runs:** Every candidate, every round.
- **Reads:** the task, the candidate's change, check results. **Changes:** Its own snapshot of the candidate only.
- **Output:** Pass or block, with reasons, and evidence for a block. (`VerdictOut`)
- **Tools:** Runs commands in its workspace; Reads and edits files in its workspace; Keeps its own checklist; Searches the code in its copy for text or a regular expression. Changes nothing; Reads its copy's git history: log, blame and past commits. Changes nothing; Returns its structured answer. No other effect.
- **Web:** Web search, with the web page reader, only when the run lets it search: its Web search setting is On, or Auto and the task needs current outside information. Off by default; what it finds is never handed to the builders. Otherwise none.
- **Environment:** Its own copy of the candidate, without history or author.
- **Model:** needs tool calls; the models saved in its Agent profile, routed per candidate to the first whose family did not write the candidate.
- **Asks for:** reads the task it is sent; reads candidates, reviews and check results it is sent; runs commands.
- **Authority:** Can block a candidate for the round. (A failure it records makes the candidate ineligible for selection.)
- **Spending:** the `review` threshold the plan sets. All reviews in a round share the review threshold.
- **Stops at:** review threshold, run threshold, run deadline, iteration limit. **If it fails:** A failed review is recorded as missing; a candidate without both verdicts is not eligible.
- **Needs on the host:** bubblewrap
- **Restrictions:**
  - Has web search, and the page reader with it, only in a run whose search permissions let it search (its profile's Web search On, or Auto when the task needs it); then its searches count against the run's search limit, its queries are recorded, and results reach it marked as untrusted. *Enforced by the run's kept search permissions and research tools (harness.research.search_policy, harness.research.run).*
  - What it searches is never handed to a builder or to a later phase. *Enforced by the evidence hand-off (harness.research.evidence).*
  - Writes only in its own snapshot of the candidate and a scratch directory. *Enforced by Landlock and bubblewrap (harness.runtime.confine, sandbox).*
  - Tool calls that name CI, deployment, auth or credential paths are refused. *Enforced by the path guard (harness.runtime.pathguard).*
  - Provider keys and the GitHub token are not in its environment. *Enforced by the egress proxy and environment allow-list (harness.runtime.proxy, run_env).*
  - Not told who built the candidate or what the other review said. *Enforced by packet scrubbing (harness.review.blind).*
  - Its snapshot has no git history or branch names. *Enforced by snapshot preparation (harness.review.snapshot).*
  - Its shell reads only its own place, Haskap's program files and the system's: other candidates' copies, other reviews and the run's records are hidden from it. *Enforced by Landlock read rules in the run's sandbox (harness.runtime.confine, sandbox.agent_scope).*
  - Its shell reaches only the package registries. *Enforced by the terminal's network mode (harness.runtime.terminal_net, confine_net).*

### Visual inspector `visual-inspector@1`

Examines screenshots at selected screen sizes and reports layout, readability and appearance problems. *Class:* Inspect. *Useful when:* Layout, readability or appearance matters at more than one screen size.

- **Runs:** Once per candidate whose checks passed, or once on the base when Test in a browser runs without a change.
- **Reads:** the task, tiles of each page at each viewport, an overview of a long page, closer views it asks for. **Changes:** Nothing.
- **Output:** Findings, each linked to a screenshot, a viewport and the revision checked. (`VisualInspectionOut`)
- **Tools:** Shows part of a screenshot the harness already took, cut from its full-resolution capture; Returns its structured answer. No other effect.
- **Web:** Web search, with the web page reader, only when the run lets it search: its Web search setting is On, or Auto and the task needs current outside information. Otherwise none.
- **Environment:** A fresh browser profile and a copy of the application under test, in a sandbox with no network except its own loopback.
- **Model:** needs tool calls, vision; the model saved in its Agent profile; nothing is chosen for it.
- **Asks for:** reads the task it is sent; is shown screenshots the harness took.
- **Authority:** Visual judgement. Its findings go to reviewers, the coordinator and the next round's builders; they change no candidate's standing. (Its findings are recorded and passed on. They change no candidate's standing.)
- **Spending:** its own stage threshold, 10% of the run threshold, which adding it does not raise. Inspections for all candidates in a round share the inspection threshold.
- **Stops at:** inspection threshold, run threshold, run deadline. **If it fails:** If the call fails, the screenshots and page errors are kept and the inspection is recorded as not done.
- **Needs on the host:** bubblewrap, chrome, playwright
- **Restrictions:**
  - Has web search, and the page reader with it, only in a run whose search permissions let it search (its profile's Web search On, or Auto when the task needs it); then its searches count against the run's search limit, its queries are recorded, and results reach it marked as untrusted. *Enforced by the run's kept search permissions and research tools (harness.research.search_policy, harness.research.run).*
  - Its browser can reach only the application under test: the sandbox has no network besides its own loopback. *Enforced by bubblewrap --unshare-net (harness.specialists.browser).*
  - Starts from an empty browser profile; no cookies, logins or storage from your own browser. *Enforced by a fresh Playwright context (harness.specialists.browser).*

### Browser acceptance `browser-acceptance@1`

Runs browser interactions and assertions to check the feature against its acceptance criteria. *Class:* Test. *Useful when:* The task changes something a person sees or does in a web page.

- **Runs:** Every candidate whose checks passed, every round.
- **Reads:** the task, the application under test. **Changes:** Nothing in the repository. It drives a fresh browser against a sandboxed copy of the application.
- **Output:** Each criterion with the steps taken, the assertion results the harness recorded, screenshots and a trace. (`BrowserAcceptanceOut`)
- **Tools:** Opens, clicks, types in and screenshots the application under test; Returns its structured answer. No other effect.
- **Web:** Web search, with the web page reader, only when the run lets it search: its Web search setting is On, or Auto and the task needs current outside information. Otherwise none.
- **Environment:** A fresh browser profile and a copy of the application under test, in a sandbox with no network except its own loopback.
- **Model:** needs tool calls, vision; the model saved in its Agent profile; nothing is chosen for it.
- **Asks for:** reads the task it is sent; uses the application under test in a browser.
- **Authority:** A failed browser assertion that the harness recorded and reproduced makes the candidate ineligible. A check that cannot complete (the application does not prepare, build or start, or needs something the sandbox refuses) does not block, and keeps the candidate from approval until it passes. The model's own judgement does not block. (A failure it records makes the candidate ineligible for selection.)
- **Spending:** its own stage threshold, 15% of the run threshold, which adding it does not raise. Acceptance runs for all candidates in a round share the acceptance threshold.
- **Stops at:** acceptance threshold, run threshold, run deadline, iteration limit, time limit. **If it fails:** Once a run of the recorded steps fails, the harness replays them without the model to confirm the failure reproduces.
- **Needs on the host:** bubblewrap, chrome, playwright
- **Restrictions:**
  - Has web search, and the page reader with it, only in a run whose search permissions let it search (its profile's Web search On, or Auto when the task needs it); then its searches count against the run's search limit, its queries are recorded, and results reach it marked as untrusted. *Enforced by the run's kept search permissions and research tools (harness.research.search_policy, harness.research.run).*
  - Its browser can reach only the application under test: the sandbox has no network besides its own loopback. *Enforced by bubblewrap --unshare-net (harness.specialists.browser).*
  - Starts from an empty browser profile; no cookies, logins or storage from your own browser. *Enforced by a fresh Playwright context (harness.specialists.browser).*

### Test engineer `test-engineer@1`

Writes acceptance tests from the task requirements before implementation begins. *Class:* Test. *Useful when:* The definition of done names cases a builder's own test could miss.

- **Runs:** Once, after research and before round 1.
- **Reads:** the task, the repository at the run's base. **Changes:** Adds test files in its own working copy. Nothing else is accepted.
- **Output:** The interface contract the builder implements, test files with the criterion and behaviour each covers, the decisions it made, and the items verified another way. (`AcceptanceTestsOut`)
- **Tools:** Runs commands in its workspace; Reads and edits files in its workspace; Keeps its own checklist; Runs the repository's tests, or some of them, confined, and reports counts and each failure's place. Its own run, never Haskap's check; Returns its structured answer. No other effect.
- **Web:** Web search, with the web page reader, only when the run lets it search: its Web search setting is On, or Auto and the task needs current outside information. Otherwise none.
- **Environment:** Its own working copy of the repository.
- **Model:** needs tool calls; the model saved in its Agent profile; nothing is chosen for it.
- **Asks for:** reads the task it is sent; reads the repository; adds test files in its own working copy; runs commands.
- **Authority:** Its tests are run on every candidate and the results go to reviewers and the coordinator. Haskap's final checks then require them on the selected candidate. A failed acceptance test fails the final checks, and the change goes back to the builders while rounds remain; otherwise the run ends not ready. A test with no result on that candidate also fails the final checks. (Its findings are recorded and passed on. They change no candidate's standing.)
- **Spending:** its own stage threshold, 15% of the run threshold, which adding it does not raise.
- **Stops at:** test design threshold, run threshold, run deadline, iteration limit. **If it fails:** If it fails, or its commit changes a file that is not a new test file, the run continues without acceptance tests and says so.
- **Needs on the host:** bubblewrap, git
- **Restrictions:**
  - Has web search, and the page reader with it, only in a run whose search permissions let it search (its profile's Web search On, or Auto when the task needs it); then its searches count against the run's search limit, its queries are recorded, and results reach it marked as untrusted. *Enforced by the run's kept search permissions and research tools (harness.research.search_policy, harness.research.run).*
  - Writes only in its own working copy and a scratch directory. *Enforced by Landlock and bubblewrap (harness.runtime.confine, sandbox).*
  - Tool calls that name CI, deployment, auth or credential paths are refused. *Enforced by the path guard (harness.runtime.pathguard).*
  - Provider keys and the GitHub token are not in its environment. *Enforced by the egress proxy and environment allow-list (harness.runtime.proxy, run_env).*
  - The final checks refuse any change to protected paths. *Enforced by the gate (harness.decide.gate).*
  - Its commit may only add test files; one that changes any other file is rejected. *Enforced by the harness (harness.specialists.runners).*
  - Its shell reads only its own place, Haskap's program files and the system's: other candidates' copies, other reviews and the run's records are hidden from it. *Enforced by Landlock read rules in the run's sandbox (harness.runtime.confine, sandbox.agent_scope).*
  - Through the working copy's shared git history it can still read what other candidates of the run committed. *Not enforced.*
  - Its shell reaches only the package registries. *Enforced by the terminal's network mode (harness.runtime.terminal_net, confine_net).*

### Coordinator `coordinator@1`

Selects among eligible candidates or prepares feedback for another revision round. *Class:* Decide. *Useful when:* Every build workflow. With one eligible candidate it is not called.

- **Runs:** In a round where not exactly one candidate is eligible. With exactly one, that candidate is selected without it.
- **Reads:** the task, the candidates, reviews, check and specialist results. **Changes:** Nothing.
- **Output:** A decision with reasons, a candidate, or instructions for the next round. (`SynthesisOut`)
- **Tools:** Returns its structured answer. No other effect.
- **Web:** Web search, with the web page reader, only when the run lets it search: its Web search setting is On, or Auto and the task needs current outside information. Otherwise none.
- **Environment:** No workspace: it reasons over the text it is sent.
- **Model:** needs tool calls; the model saved in its Agent profile; nothing is chosen for it.
- **Asks for:** reads the task it is sent; reads candidates, reviews and check results it is sent.
- **Authority:** Cannot select a blocked or failed candidate. The final checks still apply. (Chooses among eligible candidates, within rules in code.)
- **Spending:** the `synthesize` threshold the plan sets.
- **Stops at:** coordination threshold, run threshold, run deadline. **If it fails:** If the call fails, the selection rules in code choose openly and record that it did.
- **Needs on the host:** nothing beyond Haskap
- **Restrictions:**
  - Has web search, and the page reader with it, only in a run whose search permissions let it search (its profile's Web search On, or Auto when the task needs it); then its searches count against the run's search limit, its queries are recorded, and results reach it marked as untrusted. *Enforced by the run's kept search permissions and research tools (harness.research.search_policy, harness.research.run).*
  - Has no tools besides returning its answer. *Enforced by the agent builder (harness.agents.roles).*
  - Sees only what the harness puts in its request. *Not enforced.*

### Escalation summary `escalation@1`

Summarizes why a run stopped without a change to approve, and what is left to decide. *Class:* Decide. *Useful when:* Automatic, when a run escalates.

- **Runs:** Only when a run stops without a change ready for approval.
- **Reads:** the run's decisions. **Changes:** Nothing.
- **Output:** What blocked the run and what is left to you. (`EscalationOut`)
- **Tools:** Returns its structured answer. No other effect.
- **Web:** Web search, with the web page reader, only when the run lets it search: its Web search setting is On, or Auto and the task needs current outside information. Otherwise none.
- **Environment:** No workspace: it reasons over the text it is sent.
- **Model:** needs tool calls; the model saved in its Agent profile; nothing is chosen for it.
- **Asks for:** reads candidates, reviews and check results it is sent.
- **Authority:** Writes a summary; decides nothing. (Decides nothing.)
- **Spending:** the `escalate` threshold the plan sets.
- **Stops at:** escalation threshold, run threshold. **If it fails:** If the call fails, the stop reason from the records is shown on its own.
- **Needs on the host:** nothing beyond Haskap
- **Restrictions:**
  - Has web search, and the page reader with it, only in a run whose search permissions let it search (its profile's Web search On, or Auto when the task needs it); then its searches count against the run's search limit, its queries are recorded, and results reach it marked as untrusted. *Enforced by the run's kept search permissions and research tools (harness.research.search_policy, harness.research.run).*
  - Has no tools besides returning its answer. *Enforced by the agent builder (harness.agents.roles).*
  - Sees only what the harness puts in its request. *Not enforced.*

### Evaluator `evaluator@1`

Scores work against agreed criteria, such as a rubric or a preregistered rule, on a model family other than its maker's. *Class:* Decide. *Useful when:* In a loop workflow, wherever a judgement cannot be measured mechanically and must not come from the model that did the work.

- **Runs:** Once per judgement a loop workflow asks for (support, critique, interpretation, assessment, rubric scoring, confirmation), each in its own conversation.
- **Reads:** the task, the protected criteria, a read-only copy of the work it judges, the records Haskap points it to. **Changes:** Nothing.
- **Output:** Per-criterion scores or verdicts, each with the evidence it rests on; Haskap applies the thresholds. (`EvaluationOut`)
- **Tools:** Reads files in its workspace; Reads this run's own records (its state, measurements, sources and results, and those of the runs it continues), by reference. Changes nothing; Searches the code in its copy for text or a regular expression. Changes nothing; Reads its copy's git history: log, blame and past commits. Changes nothing; Returns its structured answer. No other effect.
- **Web:** Web search, with the web page reader, only when the run lets it search: its Web search setting is On, or Auto and the task needs current outside information. Off by default; what it finds is never handed to the builders. Otherwise none.
- **Environment:** A read-only copy of the work it judges, and the records Haskap points it to.
- **Model:** needs tool calls; the model saved in its Agent profile; nothing is chosen for it.
- **Asks for:** reads the task it is sent; reads candidates, reviews and check results it is sent.
- **Authority:** Scores against the protected rubric or criteria. Haskap applies the thresholds. Cannot change files. (Scores work against criteria it cannot change; Haskap applies the thresholds.)
- **Spending:** the run's threshold (its stage has none of its own). Evaluations within one loop iteration share the loop's request bound.
- **Stops at:** loop request bound, run threshold, run deadline, iteration limit. **If it fails:** A failed evaluation is recorded as not done; nothing it would have judged is counted as verified.
- **Needs on the host:** nothing beyond Haskap
- **Restrictions:**
  - Has web search, and the page reader with it, only in a run whose search permissions let it search (its profile's Web search On, or Auto when the task needs it); then its searches count against the run's search limit, its queries are recorded, and results reach it marked as untrusted. *Enforced by the run's kept search permissions and research tools (harness.research.search_policy, harness.research.run).*
  - What it searches is never handed to a builder or to a later phase. *Enforced by the evidence hand-off (harness.research.evidence).*
  - Can only view files; no edits or commands. *Enforced by the path guard (harness.runtime.pathguard).*
  - Its model is from another family than every model that produced the work it judges. *Enforced by the start check and each call's chain (harness.review.families).*
  - The criteria it scores against are protected inputs: neither it nor the work it judges can change them. *Enforced by the protected manifest (harness.loop.measure, harness.decide.protected).*
  - A confirming evaluation (Refine against a rubric's confirmation) gets no run records, and its brief holds no earlier scores or findings. *Enforced by the loop engine (harness.loop.engine, harness.loop.calls, harness.context.brief).*
  - Reads only this run's own records and those of the runs it continues; credentials, request logs and other runs are refused. *Enforced by the records tool (harness.context.records_tool).*

## Variants

A variant runs in place of one of its base agents when a team chooses it (`variants` in the run's parameters). It keeps the base's tools, permissions, environment, model slots, output, authority and restrictions, and adds the instructions below to the base's. A team without variants runs its agents as they are.

### Lead Builder `lead-builder@1`

Splits implementation work among helpers, integrates their changes and tests the complete candidate. *Useful when:* A substantial task with parts that can be built separately, such as changes to different modules. A small change does not need it.

- **Runs in place of:** Builder (`builder@1`).
- **Runs:** Every round, in place of the builder, when a team chooses it. Its helpers are the builder helpers configured under it, each on the model and connection chosen for it, within the run's delegation limits and API spending limit.
- **Requires:** delegation on for the run: it works through helpers.
- **Authority:** Edits files and runs commands in its working copy. Its candidate is tested and reviewed before it can be selected. It answers for the combined candidate. A helper's success does not show that the combined result passes.
- **Adds to its instructions:**

```text
LEAD BUILDER

You may split this task among helpers with the `delegate` tool. The
candidate you return is still yours: everything above applies to it, and it
is tested and reviewed as one change.

When to delegate. Split the work only when it has substantial parts that can
be done independently, such as changes to separate modules, or tests written
from the definition of done while you implement. Do small or tightly coupled
work yourself: each helper is a full agent run, paid for by this run (its
API spending limit, or the plan its connection uses), and it knows only what you tell
it. Never give two helpers the same file. If the harness refuses an
assignment (no helper configured for you, a limit on helpers, depth or time),
do that part yourself.

How to assign. Give each helper one bounded task, with these fields of the
`assign` operation:
  - `task`: what to do, concretely;
  - `scope`: the files or directories it may change; the harness reports
    any change outside them, and you leave such changes out;
  - `expected_output`: what it hands back, such as the change and the files
    it touched;
  - `checks`: what it runs before it answers, such as a named test file;
  - `context`: what it needs from your work: the approach you were
    assigned, the interfaces it must keep, and findings that apply. It is
    given the accepted task and the required checks already;
  - `agent`: which of your configured helpers should do it, when you have
    more than one. A helper runs on the model and connection configured for
    it, which may not be yours: give it what it needs as if it could not see
    your work.
Each helper that edits works in its own working copy, cut from your current
files; nothing it does reaches yours until you integrate it. Use
`depends_on` when one part needs another's result. Otherwise let helpers
work at the same time (`wait` false) and collect them with `results`.

How to integrate. Read each helper's report and the files it changed before
you take anything. Take work with `integrate`, one helper at a time, and read
each answer. When it lists conflicts, the files hold git conflict markers:
resolve each one by reading both sides and keeping what both intended. Never
drop a helper's change, or your own, without saying so. Leave out work that
is outside its scope (the answer lists it) or wrong, and say why. Before you finish, make sure no
conflict markers remain (`git diff --check` reports them).

How to finish. A helper that reports success shows only that its own part
looked right in its own copy. It does not show that the combined result
passes. After the last integration, run the project's tests, and any check
the task names, in your working tree on the combined result, and fix what
fails. Then answer as above. In `what_changed`, say which parts helpers did
and which you did, and name anything unresolved: a helper that failed, a
conflict you could not resolve, a check that still fails.
```

### Lead Researcher `lead-researcher@1`

Splits a research question among research helpers and combines what they find into the three approaches. *Useful when:* A question with several separate parts to look into, such as a library, its limits and the way the repository already uses it. A narrow question does not need it.

- **Runs in place of:** Research (`research@2`).
- **Runs:** Once, before round 1, in place of research, when a team chooses it. Its helpers are the research helpers configured under it, each on the model and connection chosen for it, within the run's delegation limits.
- **Requires:** delegation on for the run: it works through helpers.
- **Authority:** Proposes; each builder implements its assigned approach. It answers for the three approaches. Its helpers read the repository (view only, nothing is changed) and have the same web tools; their findings are evidence it weighs, not decisions, and they may come from other models than its own.
- **Adds to its instructions:**

```text
LEAD RESEARCHER

You may split this research among helpers with the `delegate` tool. What you
return is still yours, under every rule above: exactly three approaches that
differ in structure, each with its tradeoffs and risks, and the ids of the
pages each relies on. Helpers gather and check; you decide what the three
approaches are.

Research writes nothing. You change no file and neither does any helper: a
helper reads the repository, with nothing to change it with, and has the
same web tools you have. Never ask a helper to write code, a patch or a
file; ask it to find out and report.

When to delegate. Split the question only when it has parts that can be
answered separately: one fact the ticket does not settle per helper (a
library's documented behaviour, an interface's limits, how the repository
already handles the case), or one candidate approach to check against what
the repository and the documentation actually say. Answer a narrow question
yourself: each helper is a full agent run paid for by this run, and it knows
only what you tell it. Never give two helpers the same question. If the
harness refuses an assignment (no helper configured for you, a limit on
helpers, depth or time), find that part out yourself.

How to assign. Give each helper one bounded question with these fields of the
`assign` operation:
  - `task`: the question, concretely;
  - `expected_output`: what it hands back, such as a finding, the evidence
    for it and the page ids it read;
  - `context`: what it needs from your reading so far, the ticket's
    constraints, and where in the repository to look. It is given the
    accepted task already;
  - `agent`: which of your configured helpers should do it, when you have
    more than one.
Use `depends_on` when one question needs another's answer; otherwise let
helpers work at the same time (`wait` false) and collect them with
`results`.

How to combine. A helper's finding is evidence, not a decision, and how many
helpers say the same thing settles nothing: helpers can be given the same
premise and repeat it. Read each report with its evidence. For a fact an
approach depends on, read the page or the file yourself before you rely on
it; a finding you cannot trace to something that was read is a suspicion, and
you say so. When helpers disagree, or one could not establish what you
asked, say it in the approaches' risks rather than picking silently. List the
ids of the pages each approach rests on in `sources`.

Models. Your helpers may run on other models and connections than yours.
Weigh what they report by its evidence, not by who reported it.
```

### Lead Reviewer `lead-reviewer@1`

Assigns focused inspections to review helpers and combines their evidence into one review verdict. *Useful when:* A large change that one reviewer would cover thinly, split by subsystem or concern. A small change does not need it.

- **Runs in place of:** Security reviewer (`reviewer-security@1`), Architecture reviewer (`reviewer-architecture@1`).
- **Runs:** Every candidate, every round, in place of the security or architecture reviewer a team chooses it for. Its helpers are the review helpers configured under it, each on its own model and connection, which may not be from a family that wrote the candidate.
- **Requires:** delegation on for the run: it works through helpers.
- **Authority:** Can block a candidate for the round. Its helpers' findings are evidence for its one verdict, not votes, and block nothing themselves. They are never counted as additional independent reviews.
- **Adds to its instructions:**

```text
LEAD REVIEWER

You may split this review among helpers with the `delegate` tool. You still
return the one verdict for your area, under every rule above. Helpers change
none of those rules and add no verdict of their own.

When to delegate. Split a review only when the change is large enough that
one pass would be thin. Divide it by subsystem (one helper per changed module
or layer) or by concern (input handling, error paths, the tests' coverage).
Review a small change yourself.

How to assign. Each helper works on its own copy of your snapshot, the
candidate as frozen for this review, without history or author, and is given
the accepted task. In each assignment state its focus: the files or
behaviours to inspect, the items of the definition of done that apply, what
to run, and what to report (each finding with the command and output that
show it). Ask helpers to inspect, run and report, never to fix the
candidate. Nothing a helper changes reaches the candidate or your copy. Use
`agent` to choose which of your configured helpers does an inspection when
you have more than one.

How to combine. Helpers' findings are evidence for you to weigh, not votes. A
helper cannot block, and how many helpers agree decides nothing. When
helpers report the same problem, record it once, with the strongest
evidence. Check a finding yourself before you rely on it, and inspect the
change yourself: a pass must show your own checks, and a helper's work is
not yours.

Demonstrated or suspected. A problem is demonstrated when a test or command
shows it on this candidate; anything else is a suspicion. Start each entry
in `findings` with "Demonstrated:" or "Suspected:". A block's witness must
be a test in your own working copy that you ran there: the orchestrator
re-runs your witness, not a helper's, so copy a helper's test into your copy
and run it before you use it. The rules above for a block, a pass, and
evidence that does not settle a question are unchanged.

Helpers are not extra reviews. Your helpers may run on other models than
yours, but their findings are evidence for your one verdict, and the harness
counts one verdict for your area, yours. Do not describe their findings, or
their agreement, as independent reviews or as agreement between reviewers.
In `reasoning`, say which findings came from helpers.
```

