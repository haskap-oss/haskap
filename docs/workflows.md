# Workflows and runs

This page tells how a conversation becomes a task, how the task's workflow
is put together, how a run executes it, and how you stop, resume, approve and
publish the result. For the model and connection of each agent, see
[agents.md](agents.md). For spending, request and token limits, see
[billing-and-limits.md](billing-and-limits.md). The detail of each workflow
(its roles, inputs, outputs, states and bounds) is generated from the code in
[catalogue.md](catalogue.md).

The path of one change:

1. You describe the change to Haskap in a conversation.
2. Haskap writes the task and proposes the task's workflow and team.
3. You review the task, the workflow and the team, and press **Start run**.
4. Builders work in working copies, reviewers check each candidate (Blind by
   default), and the gate decides whether a candidate is ready.
5. You read the change and decide. Each Git operation after that (a local
   commit, a push to a branch, a pull request, a merge) is a separate
   approval. By default, approving opens a draft pull request. Nothing is
   merged until you approve a merge.

## Workflows page

**Workflows** in the sidebar (address `#workflows`) lists every workflow
once. For reading, the built-in workflows fall into five categories:

| Category | Workflows |
|---|---|
| **Research** | Research from sources, Research by computation |
| **Build** | Plan a change, Build, Fix a bug, Build in milestones, Design a CAD part |
| **Improve** | Improve a measured result, Refine against a rubric |
| **Verify** | Review independently, Test in a browser, Test security |
| **Write** | Make figures, Write a paper |

These categories are a reading aid only. The page shows the cards in two tabs,
**Built-in workflows** and **My workflows**, with a text search. Categories do
not limit which workflows a task's plan can combine.

Each card gives what the workflow does, what it is best for, its limits and,
for a workflow that is easy to confuse with another, how it differs. Type in
**Search workflows** to filter the cards. The search looks at each workflow's
name, card text and full description.

Each card has **View workflow**. A workflow's page shows what it uses, what it
produces, its roles, its checks and when it is complete. **View graph** draws
the workflow in the smallest plan it can run in. Opening a page or a graph
sends no model request.

Every workflow graph has the same form: a built-in workflow, a loop workflow,
a workflow made agent by agent (such as Design a CAD part), one of **My workflows**
and a Designer proposal. **Uses** is at the top and **Produces** at the bottom.
Between them are the workflow's steps in order: one card for each agent
(its name and what it does) and a small card for each Haskap check inside the
workflow (such as the CAD check). A step that runs only on a condition has a
dashed card with its rule. Steps that run at once are side by side. When a
step can send the work back, a **Revision** line goes to the step it goes back
to, with the reason and the limit (for example "Changes asked: back to Build
the model, up to 2 times"). The steps that a revision repeats are in an **Up
to N rounds** box. The task check, the final checks, the reviews, the
dependency check and your approval are in **What it does · Haskap around it**,
above the graph. The graph does not show the ways a loop can end. A run shows
its outcome in its header and on the last step it reached.

The run page **Graph** tab draws the same graph for the whole run, with the
task check before the steps. After the steps come Haskap's **Reviews** (one
card, with the reviewers and the dependency check under it), the final checks
and your decision. Each step shows its state, and a step in a rounds box shows
its round ("Round 2 of 3"). The box shows the rounds used ("Rounds: 2 of up
to 3"). A revision that was taken says how many times ("sent back once"). The
run header uses the same words, for example "round 2 of 3 · Haskap's review".

Opened from the sidebar, the page changes nothing. Opened from a task's setup
(the **Workflows** button in the **Team** section), each workflow that fits
has **Add to this task's workflow**, and the setup page checks the result
again.

| Workflow | Id | Status |
|---|---|---|
| Plan a change | `prepare` | supported |
| Build | `implement` | supported |
| Review independently | `independent-review` | supported |
| Make figures | `illustrate` | supported |
| Write a paper | `author-paper` | supported |
| Test in a browser | `browser-validation` | supported |
| Test security | `security-testing` | experimental (loop workflow) |
| Fix a bug | `diagnose-repair` | experimental (loop workflow) |
| Research from sources | `evidence-research` | experimental (loop workflow) |
| Research by computation | `computational-research` | experimental (loop workflow) |
| Improve a measured result | `measured-optimization` | experimental (loop workflow) |
| Refine against a rubric | `quality-refinement` | experimental (loop workflow) |
| Build in milestones | `long-horizon` | experimental (loop workflow) |

The status column is a documentation label; the app does not show it.

### Options

Some workflows have options. A boolean option is a check box on its workflow's
row in the **Workflow** box. A choice among variants is a select. A workflow's
**View graph** shows each optional step as a dashed card with its rule.

| Workflow | Option | What it adds | Status |
|---|---|---|---|
| Plan a change | **Use helpers** | A Lead Researcher splits the preparation among research helpers on their own models. At least one helper must return a finding. | experimental |
| Build | **How builders work** | Alone uses one builder. As a team coordinates helpers on the shared board. Competing reviews two independent approaches. | supported |
| Build | **Write tests first** | A test engineer writes the acceptance contract and a behavioural test for each criterion before anything is built. Every candidate is measured against them. | supported |
| Test in a browser | **Check appearance** | Haskap takes screenshots at each screen size and a visual inspector reports layout, readability and appearance problems. Advisory: the findings go to the reviewers and the next round's builders and block nothing. | experimental |

An option is stored in the run's parameters as the stack already stores it.
Build's choice holds `implement`, `implement-collaborate` or
`implement-compete` in `parameters.stack`, with the blueprint's default builder
count. Plan a change's **Use helpers** is the lead in `parameters.variants`
(`research: lead-researcher`), and its stack holds `prepare-delegated`.
**Write tests first** adds `test-design` and **Check appearance** adds
`browser-screenshots` to `parameters.stack`. These ids are parts of a
workflow, not workflows: the Workflows page, Haskap and Designer do
not offer them on their own.

Earlier `implement-delegated` plans show Build's **As a team** choice, marked
as an earlier version. An `implement` plan with two builders shows
**Competing**, also marked as an earlier version. The recorded ids do not
change. Earlier compiler records open read-only with these current names;
they are not resumed.

**Your categories.** On **My workflows**, **Create category** makes a personal
category. Its menu renames or deletes it; deleting it moves its workflows to
**Uncategorized**, which is shown last and only when it has items. A workflow's
**⋯** menu moves it, and the arrow buttons reorder it within its category.
Categories and collapsed state are saved on this computer. New, imported and
duplicated workflows start in Uncategorized. This arrangement changes no
workflow version or stack and is not included in Export.

**Independent reviews.** Haskap adds the independent reviews
(`independent-review`) to every plan that makes a change. A security reviewer
and an architecture reviewer examine each candidate, and the coordinator selects one
or asks for a revision. **Review independently** is also listed under **Verify**;
Haskap adds it automatically when a change requires it. A workflow's
**What it does · Haskap around it** names the reviews, and plans and runs show them
on the **Reviews** card.

**Removed workflows.** Visual assessment (`visual-review`) is now Test in a
browser's appearance option. Simulated user journey (`user-journey`) and
its Simulated user agent were removed. A saved plan, team or custom workflow
that names one is refused with one sentence, for example "Haskap no longer
has the Simulated user journey workflow."

A loop workflow repeats its steps until its completion rule holds or a bound
ends it. Haskap runs each loop as a state machine from its records: Haskap,
not an agent, decides each transition. The bounds of each loop are in
[catalogue.md](catalogue.md#loop-workflows).

A loop's producer reads the Evaluator's scores and evidence for the failing
criteria: that is the loop's feedback. Only the reviewers' and the
Evaluator's searches, their answers and their helpers' records are kept from
it. In
Refine against a rubric, the confirming evaluation (the last evaluation met every
threshold on the same version) is blind: the Evaluator gets no run records,
and its brief has no earlier scores, no best version and no rubric findings.

Each workflow is a YAML file in `harness/catalog/blueprints/`; the categories
and card texts are in `harness/catalog/library.yaml`. To add a workflow, see
[extending.md](extending.md).

## Test security

Test security tests the copy of your application Haskap starts on this
computer for weaknesses. Propose it only when you ask to test your own
application. It never tests a live, production or third-party host: the only
target is the copy Haskap starts, and the test refuses to accept an external
target, URL, host or port.

Haskap starts the application the same way browser validation does, from the
launch information you settle first. It starts it inside a sealed network
namespace: the started copy and the testing agents are alone in it, with
loopback and no other route. The agents cannot reach the internet, your other
services, the local network, DNS or the cloud metadata address, and the started
application cannot either. See [security.md](security.md), "The sealed target".

Attacker agents probe the started copy in parallel, one class of weakness each:
injection, broken access control, path traversal and cross-site scripting.
Server-side request forgery is a selectable swap. Each Attacker reads the code
and drives the started copy from its terminal; it changes no file. Every finding
is structured (its class, where it is, the impact) and carries an executable
proof that reads the application's address from an environment variable.

Haskap re-runs every proof on a fresh started copy. A finding whose proof no
longer exploits is shown and dropped; only reproduced findings go on, to the
Builder as failing tests. The Builder fixes the code until no proof exploits and
no passing test breaks, Haskap re-runs the proofs on a fresh copy again, and a
proof that still exploits sends the work back. Then the usual frame runs
(independent review, final checks) and you approve.

## Custom workflows

The Workflows page has two tabs: **Built-in workflows** (the cards above) and
**My workflows**. A **custom workflow** is a list of steps
that was made in a conversation with the earlier Designer. Haskap runs it with the same engine, sandbox, checks,
review, approval and publishing as the built-in workflows.

### Create a workflow with Designer

There is no Designer any more: Haskap makes the workflow that runs each plan, in the same
conversation ([Entries](entries.md#haskaps-own-agents)). Conversations with the earlier
Designer are no longer listed or shown; what follows describes how the workflows saved from
them were made.

Selecting **Create workflow** opened a conversation with **Designer**. It needs
no repository. Say what the workflow must do. Designer asks what it needs,
then proposes a workflow.

Haskap checks every proposal before you see it (see
[Validation](#validation)). A proposal with a problem that stops saving goes
back to Designer in the same turn, at most three answers for one message. You
never see a proposal that did not pass. When no proposal passes, the turn
says so, and **Try again** asks Designer again.

A proposal that passes is a message of Designer: it says what the workflow is
for. Its card shows the name, the steps on one line and the workflow as a
graph. In the graph you can drag, zoom and select a step. A selected step
shows its agent, assignment, inputs (**Takes**), outputs (**Makes**) and three
agent-setting labels. Each label says whether the workflow sets the value or
inherits it from the agent profile. Under the graph, a line says what to do
before the workflow can run, for example a model to choose for an agent.

* **Approve** saves the workflow exactly as shown in **My workflows**. Haskap
  checks it again first. Approve starts nothing. The card then offers **Use
  in a new task**.
* **Request changes**, or a message in the conversation, asks for a change.
  Designer proposes the whole workflow again. The new proposal replaces the
  earlier one, which you can no longer approve.

To change a saved workflow, select **Change in chat** on its card. The
conversation shows the workflow as saved. A proposal you approve there
becomes the next version of the same workflow. Designer keeps step parameters
it was not asked to change and says which ones it changed.

Designer used the subscription models of its own agent profile, which is removed. It
never used a paid API connection. Each answer is a model request of the
conversation and counts against its planning requests, as for the Task
Planner. Designer gets your words, the agents that steps can use, their
current Web search, Downloads, Communication and Interrupts values and choices, the
artifact kinds, the conditions and the workflow it changes. It can set a step
parameter when the workflow needs it, with a one-line reason, or leave it
unset to inherit the profile. It gets no project context and no web search.
When Designer has no model it can use, Haskap says so and sends nothing.

### Agent steps

An agent step has:

* its **agent**: one of yours or a built-in agent that can take the step from
  its tools;
* **Work** or **Review**. A review step checks an earlier work step and can
  send it back, at most 0 to 3 times;
* its **assignment**, in your words;
* **Inputs**: the task, and what earlier steps make. With none given, a work
  step gets the task and what the step before it makes, and a review step
  gets what the step it reviews makes;
* **Outputs**: by default a candidate when the agent edits files, else a
  document; a review step makes review findings
  ([Artifact kinds](artifacts.md#artifact-kinds));
* optionally: run in parallel with an earlier step (at most 4 steps at once),
  run only when a condition holds, or repeat until a condition holds (1 to 6
  more times).

The conditions are: the last review accepts the work, asks for changes or
cannot verify it, and the step says its work is finished. A workflow has at
most 12 steps. A whole built-in workflow can also be one step, before or after
the agent steps.

After the steps, Haskap adds its checks, and **Your approval** for a change,
or the report that Haskap writes from the recorded results. You cannot remove
them. Every run with a viewable artifact also ends in **Person review** in
**Preview**: Approve accepts the result; Send back starts a revision with all
its notes. A workflow can additionally insert a **Person review** step between
steps to approve a viewable output before later steps use it. That pause is
durable, and Send back routes to the earlier step within its declared revision
limit. **Web search** and **Project context** can be **Default** or **Off** for
the whole workflow.

### Preview and markup

Preview has one non-closable tab per viewable artifact. Linked artifacts form a
collapsible tab group, and versions follow their source where the kind declares
it. The version slider distinguishes Live, Earlier version, Latest and Final.
All content comes from the run's immutable, digest-checked records, including
older runs in the same lineage.

On a 3D model, click a whole part or sub-assembly. Ctrl/Command/Shift-click
selects several; **Step into** opens a sub-assembly, and the part list provides
the same keyboard path. Selection and surface picks use the exact geometry of
that recorded version. On an image, drawing, figure, diagram, screenshot or PDF,
use **Pen**, **Arrow** or **Box**, with several marks per note and **Undo mark**.
Keyboard alternatives are arrow keys to move, Space to start/finish, Escape to
cancel and Ctrl/Command+Z to undo. Preview pads and zooms a crop around the
marks and lists the recorded elements they resolve to.

**Link another place** gathers anchors on several artifacts into one note. The
note keeps every part, mark, crop, resolved element and exact version. Agent
finding history is read-only and separate from the person's notes. **Clear this
artifact** and **Clear all in run** both offer Undo in a Saved line above the message box. While
agents work, **Send to the agent now** turns draft notes into steering. At Person
review, **Send back** carries the notes into the checked revision, while
**Approve** accepts a report or opens the existing approval stage for a change.

### Shared board

An agent with Communication **Shared board** gets the `shared_board` tool to
post typed data, figures, notes and decisions and to read them. Every post is
attributed and recorded, with its attachments in the artifact journal. Posts
appear in Activity and the Board tab, and carry into revision runs of the same
conversation. A person's post is delivered to agents as steering. Blind agents
never receive board content.

**Build** uses a Lead Builder and helpers for large changes
with parts that can be built side by side. The lead and helpers share findings
on the board, and the lead integrates one candidate. **Build**
uses two independent builders for unclear or risky problems, at about twice the
builder cost. Both use the same independent review and approval as every other
implementation.

### Agent interruptions

An agent's effective Interrupts setting decides which person tools it receives.
`notify_person` records a notice and says it in the notifications; an important notice also
stays in **Needs your attention** until acknowledged. `ask_person` and
`request_approval` write a durable request and pause the run without a process
waiting. Approval requests cover budget, time, compute, network access and
online sources, and show a typed card. The run resumes only after every pending
request has a decision. Each answer, approval, decline and consumption is
recorded once, and a tool-originated answer returns to the conversation that
asked. Legacy step questions use the same journal and resume behavior. Notices,
requests and decisions also appear in Activity.

**Approve everything** is the highest Interrupts level. Haskap itself then requires a decision before each download or install, the first connection to each host, and each hand-off from that agent's step. The durable request offers **Approve once**, **Approve this kind for the rest of the run** (for a host, that host only), and **Decline**. A one-time approval covers only the exact action; a declined action is refused without asking again. The action is refused and the run pauses without leaving a process or socket waiting. These checks apply whether or not the agent asks for them, and do not change Haskap's spending checkpoints.

### Agent settings in steps

A workflow can set **Web search**, **Downloads**, **Communication** or
**Interrupts** for any agent step. An absent parameter inherits the agent
profile's current value. A workflow parameter overrides the profile only for
that step in that workflow's runs; it does not edit the agent or another
workflow. The values and enforcement are in
[Web search, Downloads, Communication and Interrupts](agents.md#web-search-downloads-communication-and-interrupts).

Built-in build workflows set their review steps to Communication **Blind**.
A built-in edit, custom workflow or Designer proposal can instead make a
review or judging step non-Blind. Haskap allows the choice but warns that the
review is no longer independent. It records the warning on the run and shows
it on **Review**.

Workflow pages, **My workflows**, graph agent details and the setup team view
show each agent's four labels. A label says **Set by this workflow**, with
the workflow's reason when given, or **From the agent profile**, with the
profile's current value and a link. Setup also marks a run-level change. A
run page instead shows the effective values recorded at Start, so later
profile edits do not rewrite its history
([The workflow definition](artifacts.md#the-workflow-definition)).

### Validation

Haskap checks each proposal with no model request. It checks that each agent
exists, is turned on and can take the step's role from its tools; that each
input has a source and an earlier step makes that kind; the order (a step
cannot use what a later step makes), parallel steps (they cannot use each
other's outputs), conditions, the bounds of reviews and repeats, known agent
setting values, and that a change keeps independent review and your approval.
Kinds must match; a name that matches is not enough. Haskap never changes a
proposal by itself.
Approve, an import and a run check the workflow again; a run also checks the
models and connections at Start. When the run executes, Haskap checks that
each step made the outputs it must make before the next step uses them. A
work step whose commit does not hold a required file, or holds an invalid one,
goes back to the same step within its rounds (the revisions of the review of
that step, else one). Its brief says what is missing, for example "This step
must write cad/model.py; it wrote desk_lamp_joint.py." When its rounds are
used up, the run ends with that sentence. When a review cannot verify the
work, the run ends with the reviewer's own reason, for example "Not verified:
The reviewer could not verify the model: <reason>".

A work step's agent can commit nothing and say why, for example that the
current version already meets the task. After a review or Haskap's final
checks sent that version back, this is a dispute: Haskap does not send the
agent back to build again. The version goes to the step that reviews it, whose
brief gives the agent's reason and what sent the work back, and then to the
final checks, which judge it again; with no review step, it goes to the final
checks and then to you on Approve. When the final checks still fail on that
version, the run ends "Not verified" and names the dispute ("disputed by the
builder"). While a reviewer or you can decide, the run never ends as blocked
for it.

A block from an independent reviewer at the final checks is different: the
agent must address it in its next round. If the agent commits nothing, Haskap
sends it back once to address the finding. Only when the same reviewer blocks
again and the agent says why its version stands does the block go to you on
Approve, as "disputed: <finding> / <agent's reason>". No other round runs, and
the dispute never goes to the step that reviews the work.

A workflow that passes the checks can still do the wrong work: the final
checks, acceptance and your review stay.

A saved workflow or team that uses an agent Haskap no longer has does not
run. Haskap names the agent, for example "This workflow uses an agent Haskap
no longer has: Investigator. Recreate it with Designer." The Builder now has
the document reader, data queries and charts.

Not supported: a link back to an earlier step other than a review or a
repeat, a change without independent review or approval, and publishing as a
step. In the build workflows Haskap reviews each candidate before a
coordinator compares them, so a comparing agent goes in the coordinator role
of the independent reviews (`independent-review`).

### Runs and changes

To use a custom workflow, select **Use in a new task** on its card (or on the
proposal you approved). The new conversation shows **Workflow:** and its name above
the message box; **Remove** takes it away. Describe the task: Haskap
plans it with that workflow as you saved it, with no workflow added or
reordered, and the Proposed plan says **My workflow**. You can also name the
workflow when you describe a task, or ask for it with **Adjust plan**. A workflow
that is turned off or deleted is not used: the plan says so and proposes
built-in workflows. You check the plan before Start. At Start, a run saves the workflow and each custom agent it uses in its
definition. Changing, renaming, disabling or deleting the workflow or an agent
later does not change that run, its records or its resume. Start refuses a
plan whose custom workflow or agent changed after the plan was made, and says
what changed. The **⋯** menu on a card has **Duplicate**, **Rename**,
**Disable** (or **Enable**), **Export** and **Delete**. Each workflow is a
file in `haskap-data/config/custom-workflows/` (mode 600).

### Import and export

**Export** (in the **⋯** menu) shows the file, then **Download** saves it. It
is JSON (`haskap-workflow` or `haskap-agent`) with the structure and your
choices. It holds no ids, model chains, project context settings, keys,
sign-ins, paths, conversation content or authorizations. A custom-agent export
carries its Downloads, Communication and Interrupts values.

**Import** (on Workflows or Agent profiles) reads a file of at most 256 KB.
Haskap checks it first: an unknown field, another format or version, an
unknown workflow, role, tool or agent, or an invalid Downloads, Communication
or Interrupts value refuses the whole file, and nothing is written. The preview
says what each agent can do. Imported agents get no model, Web search Off and
project context Off, and land in **My agents**. A legacy import without a
Downloads field stays Registries only rather than gaining Open. An import
never gives paid API use, file access beyond the tools the file names, Git
publishing or access to another project. There is no registry and no import
from an address.

## Haskap

Haskap (shown as "Haskap" in the conversation) talks with you and
writes the task. It reads the repository with read-only tools (file viewer,
code search, git history) and makes no change. For a large repository it can
send a [repository reader](agents.md#repository-reader), which reads in a
conversation of its own and returns findings with references. It runs on the
model and connection saved in its agent profile
([agents.md](agents.md#agent-profiles)).

**Questions.** Ask Haskap about your project ("where is this set,
when did it change?"). It reads the repository and answers in the
conversation, with file and line references and commits. It proposes a run
only for work that changes something or must execute, and only when you ask
for that work.

**One turn.** Each message you send starts one turn. On the Anthropic API
and the Kimi Platform the reply is shown while the model writes it. On a
subscription, and on OpenAI models that use the Responses API, the reply
arrives whole, so the page shows only that Haskap is working until then.
Private reasoning is never shown. Above each reply, **Activity**
lists the tool calls of the turn and the result of the task check.
While a turn runs, the **Send** button becomes a stop control: it ends the
turn's process and keeps what the conversation saved before.

**Attachments.** A message can carry pictures, PDF, Word and OpenDocument
files, spreadsheets, SQLite databases, ZIP archives and plain text files. The
Haskap sees pictures itself, so each of its models must read images, and
reads the other files with its read-only tools. See
[agents.md](agents.md#attachments).

**The task check.** Before a task is shown to you, Haskap checks it without a
model call. It refuses a task that:

* names a file to modify that does not exist, or a new file at an unsafe
  path or one that already exists;
* lists a protected file (a file the task reads but must never change) as a
  file it changes;
* defers part of what you asked ("start with", "for now") without saying so
  under *Limitations*;
* has no acceptance criteria, or a criterion that cannot be tested on its own
  (a question, several criteria in one, vague words such as "works correctly").

Haskap receives the problems and corrects the task in the same
turn. The refused draft is not shown.

**Acceptance criteria.** The task numbers its criteria AC1, AC2, and so on.
After the run, Haskap links each criterion to evidence (see
[Evaluation](#evaluation)).

**The proposal.** With the task, Haskap proposes the task's
workflow, who leads whom, the kinds of helper and the delegation limits. It
proposes no model: each agent uses its own saved profile.

Haskap is given your saved workflows, Haskap's workflows made agent
by agent (such as [Design a CAD part](#cad-design)), and the agents a step may use:
yours and Haskap's, each with the kinds of step its tools allow (work that
changes files, work that only reads, review). An agent whose tools fit no
step is not offered. When you ask for your own agents, it may propose steps
of them. Haskap checks a proposed step list as it checks a saved workflow
([Validation](#validation)) before the plan is shown; a step that names an
agent not offered for it goes back to Haskap.

**The proposed plan.** When the task is ready, the conversation shows a
**Proposed plan** card under Haskap's reply:

* **Goal**: the task in one sentence (**Read the full task** opens it).
* **Steps**: the steps the workflow runs, generated from the definition the
  run executes. A step that runs only under a condition says it. The last
  line names Haskap's own checks (task check, tests, final checks, your
  approval).
* **Workflow**: the workflows in the plan, or **My workflow:** and the name
  of your own workflow, which runs as you saved it, or the name of a workflow
  made agent by agent (**Design a CAD part**, **Steps proposed by the Task
  Planner**). A workflow of yours
  chosen for the task stays until you ask for another with **Adjust plan**.
  **View graph** draws what Start runs.
* **Resources**: the request limit ("Up to 80 model requests (about 52
  expected)") and whether the run uses only subscriptions.

Decisions about money and safety are never folded: the API spending limit,
approval of a larger request limit, paid web search, protected files and
each reason Start waits, each said once with its fix. **Agents, models and
settings** opens the team: each agent with its model and backups, web
search, limits and where it runs. **Plan details** opens the same plan on
its own page (`#setup/<id>`) with the full task and Verification. Both use
the same checks and the same **Start run**.

**Adjust plan.** **Adjust plan** opens the composer for a change, with
suggestions that only fill the box ("Use two independent builders", "No
web research", "Keep it under 40 requests"). Send sends the change with the
plan as the card shows it: workflows, builders, web search choice, request
limit and approvals, never models or keys. Haskap writes version 2,
linked to version 1 (**Read version 1**). It changes only what you asked and
keeps the task's constraints. A request limit you ask for can only lower the
run's limit. The revised plan starts from its own proposal, never from the
earlier page's workflow or builder count; your agent edits and settings stay.
A change that does not ask about the workflow (its name, a stage, a step,
or an agent or workflow the new proposal adds or drops) keeps the workflow
you had, even when Haskap proposes another; the card says so. A
change that asks for another workflow says "This changes the workflow from
A to B." The card's **Changes** line says what changed from version 1:
Haskap compares the two plans (workflow, task description, criteria and how
each is shown, files, builders, rounds, request limit, web search) and adds
"Everything else is unchanged." only from that comparison, never from the
Haskap's words.
An API spending limit set on version 1 carries over only when the revised
plan uses no new paid route, its limit is the same or lower, and the change
did not ask about spending; else the card asks for it again. An earlier
version cannot be started. **Adjust plan** is refused while a turn is in
progress or while a run of the task works.

When project context is on, the card's header says "Used context from N
project conversations." once, for the reply that wrote the plan. While the
card shows, no reply says a count. Without a card, each reply says its own
count under it. Select it to see the sources
([Project context](#project-context)).

**After Start.** The card gives way at once to one line: the run, its
workflow and resources, and **Open the run**. The line stays in the
conversation. A team that cannot start yet still shows its request limit.

**Changes to a result.** When the run's result waits for your approval, a
message in the same conversation asks for changes to it, as **Request
changes** on its Approve tab does: Haskap plans the revision here,
and the revised result is checked, reviewed and needs your approval again
([Revisions](#review-and-approval)).

The conversation's own model requests are counted against a per-conversation
allowance ([billing-and-limits.md](billing-and-limits.md#request-limits)).
When a subscription reports its usage limit during a turn, the turn stops
with the reset time; see
[billing-and-limits.md](billing-and-limits.md#plan-limit-pauses).

## Design a CAD part

**Design a CAD part** is a workflow Haskap ships, made agent by agent. It is in
**Build & Develop** on the Workflows page, and Haskap proposes it as
it proposes the other workflows. It uses the CAD tools, which `./setup.sh`
installs with the rest of Haskap. When they are missing or damaged, it says
"The CAD tools are missing from this installation: run ./setup.sh to repair
it." and does not start.

Describe the design in the conversation. Haskap asks for what the
request leaves open (units, dimensions, parts and how they fit, clearances,
tolerances, outputs) and writes each requirement as an acceptance criterion
that Haskap's CAD check can measure, for example "The base measures 60 x 40 x
30 mm." Such a criterion is shown by the CAD check (criteria evidence
`cad_check`). A "measure" for it in a task with no evaluator is read as the
CAD check, so it never keeps Start disabled. A criterion given to the CAD
check in words the check cannot read is judged by the CAD Reviewer instead
(with no CAD review in the plan, by you on Approve); the plan card says so,
and Start stays enabled. It says what it assumed.

The workflow runs these steps:

1. **CAD Builder** writes the model as editable parametric build123d source
   (`cad/model.py`), with labelled parts, units and an assembly. It runs,
   measures and renders the model with the CAD tools. It looks up functions,
   techniques and reusable parametric blocks in the CAD reference (see below),
   imports blocks from `haskap_cad_blocks` and writes custom glue in build123d.
   The candidate holds the source; STEP files go into the repository only when
   the task asks for them. Its brief starts with this contract, before the task.
   The CAD library runs only through the CAD tools: the CAD Builder's terminal
   has no network and cannot install another CAD package or use OCP directly.
   The CAD Builder writes no test that imports the CAD library or runs
   `cad/model.py`: Haskap's tests cannot import it.
2. **Haskap's CAD check** runs the submitted source again in a confined
   build123d/OCP process, exports each part and the assembly as STEP, generates
   a parameter-linked engineering drawing as SVG and PDF, opens the export
   again, measures it and checks every criterion that states a CAD fact. The
   builder's report is not evidence. A failed check sends the work back to the
   CAD Builder with what failed. No workflow can remove this step. It first
   refuses, without running it, a model that does not use the pinned library
   from `cad/model.py` (another CAD package, or code loaded around the import
   system). It also refuses a test file the candidate adds or changes that
   imports the CAD library, or runs a file that does (the model is still run
   and measured); the reason goes back to the CAD Builder. It measures
   criteria in these forms only: the number of parts, a
   part's holes, its overall size, its height, length, width, depth,
   thickness or diameter, the clearance between two parts, two parts that do
   not overlap, a part's volume, every part a valid solid. "The adapter has a
   height of 80 mm" and "The adapter is 80 mm tall" are the same fact. "It",
   "the model" or no part name means the whole model. A name that is no
   part's name is the part whose name holds its words ("adapter" for
   "duct_adapter"). In a model of one part, any other name is that part: a
   fact that holds there passes, and one that does not goes to the CAD
   Reviewer (the name can be a feature, such as a flange). The check fails a
   criterion only when it measured the fact with confidence. A reading it
   cannot make reliably goes to the CAD Reviewer with the reason, and is never
   a failure:
   * A thickness (of a part, a wall or a sheet) is the distance between
     opposite faces. A part whose faces are one distance apart over most of
     its surface is a sheet of that thickness (a bent sheet too), and the
     check passes or fails it. On other parts, a thickness no wall and no
     extent shows goes to the CAD Reviewer.
   * A height, length, width or depth is the part's Z, X or Y extent. When
     that extent does not meet it but another extent does (the part lies
     another way), it goes to the CAD Reviewer. It fails only when no extent
     of the part is that size. An "axial" or "radial" length goes to the CAD
     Reviewer.
   * A diameter is read from round edges, holes and the round rims of flat
     faces (the rim of a lofted outlet, too). An inner diameter fails only
     when the part has openings of one size and that size is not the one
     asked; an outer one only on a round part none of whose round edges is
     that size.

   Holes are counted by the
   kernel's faces: two holes on one axis with open space or other material
   between them (one through each ear of a clevis) are two holes. A size
   "in its local coordinates" (or "own coordinates") is measured in the
   part's own frame: the frame the model declares in `ASSEMBLY["frame"]`,
   else its smallest oriented box. A size that names no frame is the part's
   box in the model's coordinates; when only its own frame meets it (a part
   turned in the model), the check cannot tell which frame is meant and
   does not fail it: the CAD Reviewer judges it, with that reason. The plan
   card says which criteria the check measures. The check also compares each STEP file the
   candidate holds beside an `assembly.json` in Haskap's format with its own
   export of the source: the whole file, apart from the time stamp in the
   STEP header. Its record lists each file that is the same. Only those files
   do not count against the final checks' diff size limits, and the commit
   message drafter sees each as one line ("the same file Haskap's CAD check of
   this candidate exported from `cad/model.py`"), not its text.
   All other files are shown in full and counted: a STEP file the check did
   not compare, or found different, an export changed after the check, any
   `assembly.json`, and every file in a workflow without the CAD check. The
   Documentation role runs before the check and sees every file.
3. **CAD Reviewer** looks at the checked export in a 3D viewer: views,
   parts shown or hidden, sections, and measurements by the CAD kernel. It
   accepts, asks for changes, or says what it could not verify. It cannot
   change the model. It needs a model that reads images. A visual criterion
   that no measurement shows (for example the form of a snap hook) can be
   given to it (criteria evidence `records:cad_review`). It counts only when
   the reviewer states it met (by its id, in `criteria_met`, or claimed done
   in a review that accepts), and Approve shows it as reviewer-supported
   only, not verified. When the CAD check fails and the CAD Builder commits nothing,
   saying why the model already meets the criterion, the builder disputes the
   check. Haskap does not send it back to build again: the dispute and the
   model go to the CAD Reviewer, whose brief marks
   the criterion "disputed by the builder" with the reason. The check's result
   stands unless the reviewer states the criterion met; then Approve shows it
   as reviewer-supported, with the dispute. In a workflow with no CAD review,
   the work goes on and you decide on Approve. A CAD Builder that commits
   nothing, saying why, after its last version passed the CAD check (sent
   back by the CAD review, or by another final check) is not sent back to
   build again either: that version goes to the CAD Reviewer, whose brief gives the
   builder's reason and what sent the work back, and then to the final
   checks, which judge it again. When they still fail on it, the run ends
   "Not verified" and names the dispute. A version the CAD check has not
   checked yet goes to the CAD check first. The run never ends as blocked for
   it. The CAD Builder marks a test `# covers: ACn` only when
   the test checks what ACn states; a criterion the CAD check or the CAD
   Reviewer shows needs no test.
4. Haskap's final checks and your approval. A CAD candidate is a parametric
   model: it is reviewed by the CAD Reviewer in 3D and measured by Haskap's
   CAD check, not by the code independent reviewers (a security and an
   architecture reviewer), who have no CAD runtime and nothing to review in a
   parametric model — so a CAD workflow does not run them. When no criterion is
   shown by tests (the CAD check, the CAD Reviewer or Haskap's records show
   each), a repository with no tests passes the tests check as not applicable,
   and so does one whose tests can only stop on importing the CAD library. When
   a criterion is shown by tests and there are none, the work goes back to the
   builder to add them.

The CAD reference is a local SQLite FTS5 index that `./setup.sh` builds with
the CAD tools, for the installed build123d version: its API (generated from the
installed package), its Apache-2.0 documentation and examples, Haskap's 30
recipes and the registered parametric blocks. Blocks cover ISO/DIN fasteners,
bearings, gears, enclosures, hinges, snap-fits, clips, standoffs, profiles,
pipe fittings, knobs, pulleys, heat sinks and brackets; each declares parameters,
units, mounting points, mating faces and an executable example. Recipes and
blocks run through Haskap's CAD check in the tests. An agent with **Build CAD
models** searches the index with `haskap_cad_reference`; it is read only and
never uses the network. `./setup.sh` rebuilds it when it is missing or out of date.

Model files, drawings, previews, measurements and the reviewer's captures are
bound to the candidate's commit. Preview groups the model and its drawing and
records a new version of both after every successful build, so selections and
notes can steer the next build. The drawing has third-angle front, top and right
views, an isometric view, visible and hidden lines, a section where holes or
part relationships need one, dimensions linked to the model's `PARAMS`, hole
callouts, a parts list and a title block. Its element map resolves dimensions,
callouts, views and the title block for markup. Under **Files of candidate**,
download `assembly.step` (all parts as named bodies), one STEP file per part,
`assembly.json`, `drawing.svg` and `drawing.pdf`. Haskap sends a file only when
it is unchanged since the check of that candidate. `assembly.json` records part
names, parents, sub-assemblies, units, transforms, the source digest and the
candidate (id, commit and tree). The files stay in the run's records, so they
are offered again after Haskap restarts.

The request limit before Start counts each step, the rounds the review and
the CAD check can send the work back, and the final checks.

**Changes.** Ask in the same conversation, for example "Move the opening and
increase the clearance". The revision starts from the approved candidate:
the CAD Builder edits the same source, and the export, the CAD check and the
review are made again for the new candidate. Other requirements stay.

**Limits.** STEP files hold the geometry, not the construction history; the
parametric source is kept beside them. Haskap's STEP files do not hold the
assembly's product structure. `assembly.step` is one product that holds
every part as a separate solid in world coordinates; the solids carry the
part names, but some CAD programs do not show them. Each part's own STEP
file is one product with the part's name. The hierarchy, the sub-assemblies
and the transforms are only in `assembly.json`: keep it with the STEP files. The export is opened again with the
same CAD kernel, not an independent one. Haskap never claims strength,
manufacturability or that a process can make the part.

## Projects and the conversation list

A project groups conversations in the sidebar. It gives no access to files,
GitHub, models or credentials. When **Share context between conversations**
is on, Haskap can use relevant information from the other
conversations in the project ([Project context](#project-context)).

* **Make and change.** Choose **＋** beside **Projects** to make one. A
  conversation's **⋯** menu renames it or moves it to a project. A project's
  **⋯** menu starts a new conversation in it, opens its **Project context**,
  renames it or deletes it.
  Deleting a project moves its conversations to **Ungrouped**; no
  conversation is deleted. Haskap does not make a deleted project again for
  its repository or folder. To group them again, move one of its
  conversations into a project you made: later conversations of that
  repository or folder then go there too. A project you close stays closed.
* **Automatic grouping.** Haskap groups a conversation only on a clear sign:
  the same GitHub repository (every clone of `owner/name` is one project,
  whatever the letter case), the same local folder, a conversation started
  from the project, or a revision, a resumed run or a clarification of a
  conversation in it. The project takes the name of the repository or the
  folder. A conversation without a clear sign stays in **Ungrouped**. A
  conversation you moved or took out is never moved again automatically.
  When you move a conversation into a project you made, that project takes
  its repository or folder (unless another project you made has it), and
  later conversations of it go there. A project Haskap made is removed when
  no conversation is left in it; a project you made stays when empty.
  **Settings > System > Appearance** turns automatic grouping off.
* **Titles.** A title comes from your first request: its first sentence
  that is more than background, without Markdown. A sentence longer than about
  60 characters ends at a clause (a comma, semicolon or colon), else at a word
  with "…". With no request, it comes from the task's headline. Haskap makes
  it without a model. A clarification is titled "Changes to" and the title of
  its conversation. Point at a row to see its whole title and state. A title you type is never replaced. Leave it
  empty to use the automatic title again.
* **Search.** The search box finds projects by name, conversations by
  title or by the name of their project, and runs by what their row says:
  the run and its state, for example "Run 2" or "ready for review". The
  results show in sections, **Projects**, **Conversations** and **Runs**:
  the same name first, then names that start with the text, then other
  matches; equal matches keep the list's order. A conversation found by its
  project comes after those found by their title. A conversation's result
  shows where its newest run stands. Conversations in Trash are not shown.
  Choose a project to show it, open, in the list; choose a conversation or a
  run to open it. Up and Down choose a result, Enter opens it, and Escape or
  **×** ends the search. **By date** shows the whole list by day.
* **Runs.** Each run is listed under its conversation, also when it waits
  for you, runs, failed or did not start. Runs are numbered in each
  conversation in the order they started: **Run 1**, **Run 2**. The name
  says how a run relates to the earlier runs: **Revision 1** (the first
  revision asked for with Request changes), **Continued from Run 2** (a new
  run that continues earlier work: a resume, a continuation after a limit, a
  take-up after a restart) or **New attempt** (the task started again). A
  run taken over again in place after a restart is the same run and keeps
  its name. A run
  whose work continues in a later run shows **Continued in Run 4** and waits
  for nothing; a run whose candidate you asked to change shows **Revised in
  Run 3**. A row says its state first, then its time. A run that did not start belongs to the conversation whose
  task it was started from. A run started from a terminal, with no
  conversation, shows its task and date, and says **Continued from the
  earlier run** or **Continued in a later run**. A clarification is listed
  under the conversation it is about. A damaged record of a conversation
  stays under it with its number (**Damaged record**). Records an unsupported
  version made, and damaged records from a terminal, are in their own group at
  the end. Haskap names runs from their
  records only; it changes no record. The top of a run page shows the
  project, the conversation title (a link to the conversation) and the run.
  The full run id is in the run's Troubleshooting (its **More** menu).
* **Needs your attention** and **running.** Above the list are shortcuts to
  the conversations and runs that wait for a decision of yours (a change to
  approve, a question to answer, or a budget or request limit to allow) and
  to the runs that are running. A shortcut shows the conversation title,
  then the run and its state, for example **Run 3 · Revision 2 · Ready for
  review**. It opens the same record as its row in the list, with the same
  menu. A conversation or run that only waits to be tried again is not
  listed there. A run that resumes by itself when a usage limit resets is
  not listed: its state says **Waiting until** and the time. A run that no
  resume can start is not listed. The box shows the first five shortcuts;
  **Show all** shows the others. When you decide, the shortcut goes.
* **Notifications.** One layer says what happened, whichever page is open.
  The **bell** in the sidebar's foot (before Help) opens the list: **Needs
  you** first, then **Earlier**, each row with its mark, title, words, where
  and when, its button and **Dismiss**; **Mark all read**, **Clear earlier**
  and a link to **Settings > Notifications**. Its count is amber while
  something needs you. Haskap records each event where it happens (a turn
  answered or stopped, a question, a run waiting for your decision or at its
  spending limit, a run finished or failed, a pull request ready, failing a
  check, asked for changes, in conflict or merged, a service or scheduled job
  that answers, stops or fails, a sign-in), in a small private file in its
  settings folder (`notifications.json`, the last 50). So what happened while
  Haskap was closed is listed when you come back, and every tab and device
  agrees on what is read or dismissed. There are three kinds:
  * **Needs you** (an amber "!"): an approval, a question for you, something
    that failed. Its card has its button (**Review**, **Answer**, **Open the
    run**) and stays until you act on it or close it; closing the card keeps
    the item in the list. An approval or a question is done when it is
    answered; a failure is done once you open it.
  * **Done**: an answer, a finished run, a merge, a sign-in. Its card goes
    after 20 seconds; a pointer on it holds it.
  * **Saved**: a confirmation, or **Moved to Trash** with **Undo**. A short
    line of its own above the message box, never a card and never in the list.
  At most three cards show (one at phone width), what needs you first; the
  rest are behind **N more in Notifications**. Nothing pops up about the
  conversation (or its run) you are looking at: its items go in the list
  already read. While the tab is hidden or the window is not focused, the
  tab's title starts with the number of things that need you, such as
  **(2)**. **Settings > Notifications** turns on the browser's notifications
  (the browser asks for permission then; in the desktop app they are the
  system's, sent by the app itself and following Do Not Disturb), chooses
  which events send one (approvals, questions and failures by default, not
  what finished), adds a sound for what needs you (off by default; never in
  quiet hours or a voice call), sets quiet hours, and clears the list (it
  asks first; what needs you stays). Several events from one conversation at
  once are one notification ("3 updates in ..."), one per event across tabs;
  clicking one opens the item. In the desktop app, **Keep running in the tray
  when the window is closed** (off by default) hides the window to a tray icon
  with Open and Quit instead of quitting; plain GNOME shows no tray icon
  without the AppIndicator extension. No outside push service is used, and an
  agent you have not used in 20 minutes is asked about in a quiet line in its
  conversation, with Remove and Keep, not in a notification.
* **Related work.** A revision run says which run it revises (**Revision 1
  of Run 1**, with a link). A clarification conversation shows **Related to**
  with a link to the work it came from. That work links back to them.

The titles, projects and relations are kept in
`<tickets>/conversations.json`, beside the conversations. Each change
replaces the whole file at once, so a failed write leaves the earlier file
and a conversation is never in two projects. The conversations and runs
themselves are not changed.

## Project context

A conversation in a project can use relevant work from the other
conversations in the same project. Before each Haskap turn, Haskap
searches the project's records on this computer and gives Haskap a
few short items that match the task. It does not give whole conversations.

* **What can be used.** Your instructions and decisions, accepted tasks with
  their acceptance criteria and constraints, test and measurement results
  with how they were measured, research findings, known issues, completed
  and unapproved work, and links to these records. Each item has its source
  (conversation, message, run, candidate, date) and how sure it is: for
  example **your words**, **confirmed by you** (you started a run from that
  task, or approved its candidate), **checked by Haskap**, **an agent's
  account, not checked** or **proposed by Haskap, not accepted**.
* **What is not used.** Ungrouped conversations, other projects,
  conversations in Trash, conversations deleted permanently, the text of
  attached files, keys, tokens, passwords and sign-in records. Haskap
  removes secrets from each item before it is stored and again before it is
  sent.
* **How items are chosen.** Haskap ranks items by how well they match the
  task, what kind of item they are, how sure they are and how recent they
  are. A confirmed decision can rank above a newer, unrelated message. The
  number of items depends on the context window of Haskap's
  model. If you replace something ("use B instead of A"), or a later task
  version or result replaces it, the older item is marked **outdated** and
  is given only next to the item that replaced it. When two current items
  do not agree, Haskap does not choose: Haskap gets both and is
  told to ask you when it matters.
* **Context, not instructions.** Items are reference data. Your messages in
  the current conversation come first. An item cannot change a role, a tool,
  a provider, spending, web search, an approval or Git authorization. The
  Haskap can ask for more detail with the local `project_context` tool
  (search or read, a few calls per turn). Each call that follows counts as a
  model request of the conversation. It is not web search: **Web search
  Off** stays off.
* **Runs.** The task lists the items Haskap relied on under
  **Project context**, each for the roles that need it. The agents of a run
  get only those, never other conversations.
* **See what was used.** Under a reply, or in the header of a Proposed
  plan, **Used context from 3 project conversations.** lists the items
  sent to the model with that reply, why each was chosen, its kind and
  state (current or outdated), with links to the source conversations.
  Items that were found but not sent are not listed. The reply keeps a copy
  of what was sent in its own conversation file. If the source is deleted
  permanently, the page no longer shows that excerpt.
* **Control it.** A project's **⋯** menu opens **Project context**: the
  switch **Share context between conversations** (on by default), whether
  the index is ready, and what the project knows: goals, current direction,
  confirmed decisions, requirements, completed work, research and known
  issues. Turning the switch off stops automatic use at once and deletes
  nothing. A conversation's **⋯** menu has **Use project context** for that
  conversation only; it cannot turn on a project that does not share. For
  each item you can **Correct** it (agents get your text instead), **Exclude**
  it, **Mark outdated** or **Remove** it. Your change is kept apart from the
  conversation, which does not change. **Restore** undoes it.
* **Moving and deleting.** Moving a conversation to another project, to
  Ungrouped or to Trash changes what can use it at once. **Restore** from
  Trash makes it available again. Deleting a project moves its
  conversations to Ungrouped, and their context is no longer shared.
  Deleting a conversation permanently also deletes its indexed items and
  your changes to them.

The index is `<tickets>/context/index.sqlite3`, made from the conversation
and run records on this computer without a model. Haskap updates it after
each change and keeps it across restarts. It is derived data: if it is
damaged, Haskap moves it aside and builds it again. Your changes to items are
in `<tickets>/project_knowledge.json`.

## Deleting conversations and Trash

* **The menu.** Use the **⋯** button of a conversation or run in the
  sidebar: it appears when you point at the row, and is always shown on a
  phone. A run's menu acts on its conversation. From the keyboard, press
  Shift+F10 or the context menu key on a conversation, then
  the arrow keys; Escape closes the menu. It has Open, Rename, Pin, Move to
  project and **Delete conversation**. For a conversation in a project it
  says **Move to another project** and **Remove from** the project's name
  (a long name is shortened; the whole name shows when you point to it).
  Remove puts the conversation in **Ungrouped**. A run started from a
  terminal (it has no conversation) has **Delete run**: it goes to Trash
  and back by the same rules, and its run folder is always kept.
* **Delete.** The conversation moves to **Trash** at once and leaves the
  list; a Saved line above the message box offers **Undo**. Haskap asks first, unless you choose
  **Don't ask me again when deleting conversations**. That choice is kept on
  the server; **Settings > System > Appearance > Ask before deleting conversations**
  turns asking on again.
* **Trash.** The **Trash** link under the list (or **Settings > System >
  Appearance > Open Trash**) shows each conversation in Trash. **Restore** puts it back,
  in its project and with its pin. 30 days after it went to Trash, Haskap
  deletes it permanently: when the server starts and every hour after. **Delete
  permanently** does it earlier and always asks first.
* **What permanent deletion removes and keeps.** It removes the conversation
  file (`tickets/sessions/<id>.jsonl`), its reply drafts, the files attached
  to it and its entry in `conversations.json`. It keeps every run (with the
  copy of the conversation the run took), run evidence, revision history,
  approvals, publication records and Git journals, the conversation's request
  count, its task files and the links from other conversations. The runs of a
  deleted conversation are not shown in the list; their addresses and links
  still open them. The address of a deleted conversation says that it was
  deleted and links the runs it kept. `tickets/conversation-trash.jsonl`
  records each move to Trash, restore and permanent deletion.
* **Runs of a conversation in Trash.** While a conversation is in Trash, and
  after it is deleted permanently, its runs take no action: Haskap refuses to
  approve, publish, mark ready, merge, request changes, resume, continue or
  run a verification on them, and says why. Only **Stop** stays. The
  terminal commands the removed harness resume command, the removed harness publish command and the removed harness run command
  (from such a run or with its task) refuse with the same reason. The run page
  says that its conversation is in Trash and has **Restore**; after
  **Restore**, the actions are available again.
* **Unfinished work.** Haskap does not delete a conversation, and does not
  move it to Trash, while Haskap answers in it or one of its runs
  runs, is paused and waits to continue, is publishing (or has an approval
  that has not started), or has a revision under way. A clarification that
  is not finished is kept too. Haskap says what to finish first. Deleting
  never approves, publishes, cancels or stops anything. A change that waits
  for your approval does not stop your deletion: the dialog says so, the
  change stays unapproved in its run, and nothing of it is published until
  you restore the conversation and approve it.
* **Automatic deletion.** Off by default. In **Settings > System > Appearance**, turn
  on **Automatically delete inactive conversations** and choose 7, 30, 60, 90
  or 180 days, or a whole number from 1 to 3650. Before you turn it on,
  Haskap shows how many conversations it would move to Trash now. A
  conversation is inactive when, for that many days (24 hours each, counted
  in UTC), it had no message, no run start or end, no decision or publication
  step on its runs, and no action of yours on it (rename, move, pin, restore,
  its own controls). Opening or reading it, the page's refresh and a restart
  are not activity. Haskap moves it to Trash when the server starts and every
  hour after, also when no page is open; Trash keeps it for 30 days. Pinned
  conversations, conversations with unfinished work and conversations with a
  change that waits for your approval are never moved. No model request is
  made.

## Composition

The task's workflow is an ordered list of workflows. Haskap compiles the list
into one plan; it never runs several pipelines one after another.

**Default.** When nothing usable is proposed, the task's workflow is Plan
a change and Build, with the independent reviews (`prepare`,
`implement`, `independent-review`).

**Repair of a proposal.** Haskap makes Haskap's proposal valid
before you see it, and lists each change on the setup page:

* an unknown workflow is left out;
* a workflow listed twice runs once;
* a workflow that cannot be combined with an earlier one is left out;
* a workflow that another one needs is added (for example, Build
  needs the independent reviews);
* an option's part without its workflow is left out (for example,
  `test-design` without Build);
* a removed workflow is left out, with the sentence that says why;
* a workflow that does not run in this kind of plan is left out;
* the workflows are put in the order their work depends on.

In a new setup, Plan a change on its own runs as Research from
sources.

**Editing.** The **Workflow** box on the setup page shows the list in run
order. You can move a workflow up or down, remove it, add one (**Add a
workflow…**, then **Add**), or turn its options on or off. The server checks
each edit first. An order or combination that cannot run is explained beside
the workflow and not applied ("Not applied: …", with **Undo changes**).
Removing a workflow removes its options. The independent reviews have no row:
Haskap adds them to every change.

When the list compiles:

* a role listed twice runs once, and shared steps stay single;
* the security review and the design review stay separate;
* conditional branches stay conditional (a revision round when a review asks
  for changes, the dependency check when a manifest changes, the escalation
  when the run stops);
* Haskap adds its shared gates (for example, the task check, the tests on
  each candidate, the final checks and your approval). You do not list
  them ([catalogue.md](catalogue.md#haskaps-shared-gates)).

**View graph.** On the setup page, **View graph** draws the run that Start
would start. The server checks the definition as Start checks it. The graph
shows the workflows in order, the agents with their helpers under their
leads, each agent's models and connections in order (the one it begins on is
marked), the branches with their conditions, and what prevents the start (for
example, an agent with no usable connection, or a reviewer that is not
independent of the builders). The graph sends no model request.

**Start refuses another plan.** The graph has the digest of the resolved
definition. **Start run** sends that digest back. If the team, its models or
the task's workflow now resolve to another definition, nothing starts ("The
team or its plan changed after you reviewed it, so nothing was started."),
and the run itself refuses any other digest
(the removed harness run command). The run records the plan
and its digest in `workflow.json` ([artifacts.md](artifacts.md#run-records)).

## Hand-offs

Loop composition is experimental. Several loop workflows compose into one run
only where one hands its work to the next through a hand-off contract
(`harness/loop/handoff.py`). The allowed pairs and the reasons for each
refused pair are in
[catalogue.md](catalogue.md#loops-in-one-run-hand-offs). Any other pair of
loop workflows is refused before Start, with the reason.

* The later loop starts from the actual artifact that the earlier loop made:
  a candidate (its commit becomes the later loop's base and its first
  version), a plan or a sourced report. Haskap records the hand-off before the
  later loop starts.
* The task's requirements and constraints go with the artifact. Evidence
  about the earlier candidate is carried as evidence about that candidate
  only, so each new version is verified again.
* The later loop starts only when the earlier one completed with a verified
  artifact. Any other ending stops the run with that ending and says what did
  not start.
* The reviews, browser checks and final checks run once, on the final
  candidate.
* Refine against a rubric after Improve a measured result keeps the fixed evaluator as
  a required check: a version that misses the target that Improve a measured
  result reached is not verified.
* Each loop runs under its own bounds and under the run's limits.

## Research by computation

Research by computation (`computational-research`, experimental)
answers a scientific or technical question with computations that Haskap
runs: experiments, models, simulations or data analysis. Examples are the
accuracy of a small model, the convergence order of a numerical method, the
cost of an algorithm and the false positives of a detector on a synthetic
log. No part of the workflow is specific to one field.

**Stages.** Haskap writes the question into the task. The
investigator's design (`PreregistrationOut`) states the research questions,
each with the outputs that answer it, and chooses the stages that the
question needs: question, hypotheses, background, data, methods,
implementation, experiments, simulations, outputs, analysis, comparison,
uncertainty, limitations, reproducibility and follow-up. A comparison of
methods or a test of hypotheses is one valid design, not a requirement. Every
study has the question, reproducibility and limitations stages. Before the
Evaluator's critique counts, Haskap checks the design against its stages
(`harness/loop/science.py`). For example, a comparison must name two or more
of the design's conditions, and an analysis stage must name its command. A
design that fails a check goes back to the investigator with the reason.

**Runs.** When the critique accepts the design, Haskap freezes it with its
sha256. Then Haskap runs each command in a fresh sandbox copy. It runs the
analysis command only when the design names one. Then it runs each command
again with fresh seeds (each seed plus 1000). For a command that uses no seed,
the second run shows whether the result reproduces. The Evaluator then
answers each question in a new conversation, from the recorded runs only.

**Integrity rules.** Haskap sends the interpretation back, within the repair
bound, when one of these rules fails:

* Each answer, and each claim of an observed or analysed result, cites runs
  that Haskap executed and that exited 0 with output. A prediction or an
  expected value is not a result.
* Each number that an answer or a claim states is a value that a cited run
  recorded, or the median of the cited runs, within 0.5%.
* Each failed run is listed with what its failure means for the answers.
* The Evaluator's verdict on each hypothesis agrees with Haskap's own
  application of its falsification rule.

The report (`loop/report.md` and `loop/report.json`) has a study record. It
keeps these apart: the questions and answers, the hypotheses (a prediction is
never evidence), the methods, data, commands, seeds, dependencies and
environment, the observed results, the analysis, the Evaluator's
interpretation, the limitations, the unverified assumptions, the failed runs
and the follow-up. When the study comes after Research from sources, the
study record also lists each handed claim that the design names as its
background, with the claim and its source. The Review tab of the run page
shows the report, each workflow's part in order. The investigator's commits
show as "Measured by Haskap" (Haskap measures research code; it does not
review it as a change).

**Outcomes.** *Completed*: each question has an answer and each hypothesis is
supported, from runs that executed and ran again. *Negative result*: a
hypothesis is not supported, or the runs cannot answer a question (for
example, each run failed). This is a valid result, and the report says which.
*External blocker*: the study needs more than the measurement environment
has.

**Illustrations and papers.** With **Make figures and diagrams**, Illustrator
writes method and figure sources from the recorded measurements, and Haskap
renders SVG/PDF with source and point provenance. With **Write a paper**,
Author uses the recorded report and illustrations in one of the five
local LaTeX templates, and Haskap compiles offline with SyncTeX. Every plotted
point cites its run, every referenced figure exists, and every number in the
paper is present in a recorded run value. The linked artifacts appear in
Preview.

**Resource limits.** The design's brief gives the measurement environment as
Haskap reads it on the execution computer: the Python version, the number of
CPUs and the memory. Measurements use the CPU only. Haskap gives no GPU,
cluster or cloud service, and a measurement has no network except package
registries. The design states what one run needs (`compute`) and each module
outside the Python standard library that its code imports (`dependencies`).
Before anything runs, the study ends as an external blocker, with the need
named, when the design asks for a GPU, more than 2048 MB of memory or more
than 1800 s of CPU for one run, a dataset that is not in the repository, or a
module that the measurement environment does not have. Haskap stops each run
at the design's timeout (300 s when the design gives none, at most 1800 s).
Haskap compares the stated memory and CPU with these limits; it does not
measure them while a run executes.

A run of this workflow whose plan records another state machine was made by an
unsupported development version: it is not shown, resumed, approved or published
(`CHANGED_LOOPS` in `harness/record/run_build.py`).

## Execution

A run executes the task's workflow in a working copy of the repository. The
owner's repository is never written.

**Build workflows.** For a workflow that makes a change:

1. Research (when the workflow has it) writes approaches.
2. With Build's **Write tests first**, the test engineer writes
   acceptance tests before any builder starts.
3. Builders work, each in its own working copy. The Documentation role
   (experimental) updates Markdown in its own copy after a build.
4. Haskap runs the project's tests and the regression check on each candidate,
   in a copy no builder can reach.
5. One security reviewer and one architecture reviewer review each candidate
   ([Review and approval](#review-and-approval)).
6. Haskap gives each candidate a standing, selects one or plans a revision.
7. The gate judges the selected candidate ([Evaluation](#evaluation)).

A report workflow (for example, Test in a browser alone) changes nothing
and ends with a report.

**Rounds.** The rounds are a bound on a loop in the orchestrator, not an
instruction to an agent. The default is 3 (`max_rounds` in
`config/pipeline.yaml`); a task's definition can ask for up to 6 (**Rounds**
on the setup page). A coordinator that asks for another round after the last
one does not get it: the run stops with **Changes needed**, and the
escalation explains why.

**Selection and revision.** After review, code (not the coordinator) gives
each candidate one standing:

* **eligible**: its builder finished, its test command and the regression
  check passed (a test command that collected no tests still counts here, and
  the final checks then refuse the candidate), no secret-shaped string is in the diff, no reviewer blocked it, and
  each required specialist check passed;
* **failed check**: a required check failed;
* **blocked**: a reviewer blocked it, or a review is missing or did not count;
* **check incomplete**: a required check could not complete;
* **incomplete**: its builder stopped before it reported its work.

Then:

* **One eligible candidate**: it is selected with no coordinator call.
  Another candidate's failure does not prevent it.
* **Several eligible candidates**: the coordinator chooses on task fit,
  maintainability, clarity and unnecessary complexity. When its answer names
  none of them, or its call fails, the smallest change wins, then the
  candidate id. A concern the coordinator raises is recorded and shown with
  the candidate. It does not block: blocking is for the reviewers and the
  gate.
* **None, with rounds left**: a revision round. Haskap chooses one repair
  baseline (the coordinator's, if it names a candidate that changed
  something; otherwise the candidate closest to eligible; otherwise the task
  base) and cuts every builder's working copy from it. Builders get the task,
  the coordinator's instructions and the findings: each candidate's standing,
  the failing tests and each blocking reviewer's reasoning and witness.
* **None, at the round limit**: the run stops. Its reason lists each
  candidate's standing.

A revision candidate is judged as the whole change from the task base.
Choosing a baseline approves nothing. Earlier candidates' branches are kept.

**Escalation.** When a run stops without a selected candidate (rounds used,
final checks refused, time used), the escalation agent writes why. It
cannot make a candidate eligible.

**New code and new projects.** A task names the existing files it modifies
(they must exist), the files it creates (they must not exist and must be safe
paths inside the repository) and the new names it introduces. The regression
check (revert the change, keep the tests, expect a failure) applies to source
files that existed at the task base. When every changed source file is new,
the candidate's tests must have run, collected tests and passed instead.
When the candidate's tests cannot be collected with the change reverted, the
check could not run, with one exception: every collection error is a test
file the candidate changed that cannot import a name (`ImportError: cannot
import name`, `AttributeError: module ... has no attribute`) which the
change adds to a modified file and which the base commit's version of that
file does not have, and the same suite passes on the candidate. Then the
tests fail without the change, and the check's reason names each import.
Documentation files are not source for this check unless the test command
runs doctests. A documentation task has no source change to revert. When the
candidate of such a task changes only documentation (and tests), the check is
"not applicable" and does not stop the change. A task is a documentation task
when its agent works as the Documentation role (that agent, or your agent made
from it), when the files it names to change are documentation and tests, or
when a criterion limits the change to such files (`records:scope`). The
candidate's tests must still pass. A repository with no commits is accepted:
the working copy starts from an empty base commit.

**Time limits.** Each agent call has `role_timeout_seconds` (5400 by
default). A run has `run_timeout_seconds` (14400), checked between rounds. A
run that used all its time resumes only with more time (**Resume with more
time**, or the removed harness resume command).

**Terminal runs.** the removed harness run command runs a task file from a
terminal, with the team described in [agents.md](agents.md). The objective
splitter (the removed harness run command without `--ticket`, which divides an
objective into tasks) is experimental. The page does not offer it, but the
local API accepts an objective in place of a task file.

## Delegation

Delegation is on by default. A lead (Lead Builder, Lead Researcher or Lead
Reviewer) asks for help with Haskap's own `delegate` tool. Each helper is
another Haskap role call. Haskap never uses a provider's, runtime's or SDK's
own sub-agents. How you make an agent a lead and add helpers under it is in
[agents.md](agents.md#team-tree). The delegated workflows, nested leads (a
helper that is itself a lead), the Lead Reviewer and live steering are
experimental.

**What a helper runs on.** Each helper is an instance of a helper declared
under its lead when you started the run. It runs on that helper's own chain
(its primary, then its backups when the primary is unavailable or at a
limit), with its own credential and permissions. Nothing about a helper is
taken from its lead. A lead with no helper declared under it, or one that
names a helper not declared under it, is refused ("no helper is configured
for this agent"), and the refusal is recorded. Delegation never widens what
you approved.

**Permissions only shrink down the tree.** A helper has its lead's
permissions or fewer. Under a reviewer, a helper works on its own private
copy of the review snapshot. It can change that copy, but no change reaches
the candidate, because a review must not change the candidate it judges. A builder takes a
helper's work only through `integrate`, and the checks and reviews judge the
combined candidate.

**Admission and limits.** Haskap admits each request in one critical
section, so concurrent requests cannot pass a limit. The limits are on the
setup page under **More settings**, **Delegation limits**:

| Setting | Default | Range |
|---|---|---|
| **Levels deep** | 2 | 0 to 3 |
| **Helpers in all** | 6 | 0 to 24 |
| **At a time** | 3 | 1 to 6 |
| **At a time on one subscription** | 2 | 1 to 4 |
| **At a time on API routes** | the run's **At a time** | 0 to 6 (0: the run's) |

The run's API spending limit and each subscription account's places also
bound every helper. A subscription helper takes a place in the same account
gate as every other role on that account, on this computer
(`HASKAP_PLAN_MAX_CONCURRENT`, default 2). An agent that waits for its
helpers lends them its place. An API helper is charged to the run's API
spending limit ([billing-and-limits.md](billing-and-limits.md)). A spending
stop, a plan limit or your Stop anywhere in the tree stops dispatch in all of
it.

**Per connection.** A helper runs on the connection of its own chain entry:

| Connection | How the helper runs | What keeps the provider's own sub-agents out |
|---|---|---|
| Anthropic API, OpenAI API, Kimi Platform | Haskap's agent loop (the pinned OpenHands SDK, `system_upstream/openhands-sdk`) through the egress proxy; the request carries Haskap's function tools only | Haskap gives no SDK sub-agent, task or delegate tool, turns off the SDK's plugin and profile discovery, and enables no provider multi-agent feature |
| Claude subscription, GLM Coding Plan | its own session of the pinned, unmodified Claude Code, with Haskap's tools over MCP | no built-in tools, `--disallowedTools Agent`, `CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS=1`, `--strict-mcp-config`; a session that reports a spawned sub-agent fails the call |
| ChatGPT plan | its own session of the pinned Codex app-server, with Haskap's tools over MCP | `agents.enabled=false` |
| Kimi Code | its own session of the pinned Kimi Code CLI over ACP (`kimi acp`), with Haskap's tools over MCP | the session's agent file allows only Haskap's tools and sets `subagents: []`; the CLI's own tools are off |

The helper path of each connection is tested against local stand-ins
([capabilities.md](capabilities.md)). How each runtime
is reached and confined is in [architecture.md](architecture.md) and
[security.md](security.md#sandbox).

**Reviewer helpers.** A reviewer's helpers get the reviewer's blinding (the
candidate's opaque label, never a branch, a builder or a model). They start
only on a model of a family that wrote none of the candidate. Their findings
go to the reviewer, whose verdict is the only one: a helper's findings are
never an additional independent review.

**Live steering** (experimental). While a run works, the helper list in
Activity has **Stop** and **Redirect** for each running helper, and **Send a
note to the agents** gives a note to every agent call that starts after it. A
change of scope, permissions or spending is never applied this way: use
**Change task**.

**Records.** Every request, admission, refusal, chain entry, end and
integration is an audit event, and the tree is kept in
`delegations/tree.json` ([artifacts.md](artifacts.md#run-records)). A resumed
run takes over the tree: finished helpers are reused, unfinished ones run
again only when their lead asks for them.

## Stopping, pausing and resuming

**Stop.** **Stop run** on the run page (or Ctrl+C or SIGTERM for a run started
from a terminal) cancels the calls in progress, records each role as
interrupted with what it used, and ends the run as `interrupted`. Haskap
stops the run's whole process tree: first gracefully, then by force. A run
started from a terminal cannot be stopped from the page: stop it where it was
started.

**Pause** (loop workflows only, experimental). **Pause at the next safe
point** lets the calls in progress finish, saves a checkpoint and ends the run
as **Paused by you**. **Resume** continues from the checkpoint.

**Resume.** A run that stopped before anything was judged can be resumed:
interrupted, out of time, paused by you, paused at a request limit or outside
its plan, or paused at a spending threshold or a plan limit (these two
continue only after a recorded decision to continue). A run that ended with a decision (a candidate waiting for approval, a
block, a report) cannot be resumed: start a new run.

A resume is a new run that continues the earlier one. The runs form a
lineage: each records the run it continues (`run_start.resumed_from`), and a
resume reads every earlier run of the lineage.

* **Work plan.** Before you press **Resume**, **What the resume will do**
  shows the resume's work plan, read from the whole lineage: the finished
  calls it takes up (no request), the calls it makes again or new and why, an
  estimate of the model requests per agent, and what may be asked again.
  the removed harness resume-preview command prints the same plan.
* **Held to the plan.** The page sends the digest of the plan you saw
  (the removed harness resume command). The resumed run computes
  the plan again and refuses to start if it differs, or if it cannot compute
  the plan. The plan holds the calls it lists. For a run that stopped before
  its end, it also holds the rest of the workflow: new work from the round
  where the run stopped, later rounds and the final checks. A call outside
  the plan pauses the run before sending ("Paused before work outside its
  approved plan"), with **Approve the larger resume** or **Keep it stopped**.
  These calls are outside the plan: a finished call asked again, new work in
  an earlier round or before the rounds, and a helper of a call that is not
  in the plan. The request limit of a resume is in
  [billing-and-limits.md](billing-and-limits.md#request-limits).
* **Take-up.** Finished calls are reused when their recorded identity
  matches. Finished checks (the candidate's suite, the regression check, a
  reviewer's witness re-run) are taken up only for the same tree. The
  regression check is also decided again when Haskap's rule for it, the task's
  documentation reason or the test command changed since it was recorded. A
  candidate that a loop takes up without building it again keeps a recorded
  result that only its suite can decide.
  Interrupted calls may run, and cost, again. A paused round resumes under its
  own number.
* **Your connections now.** A resume checks each agent's chain against the
  connections as they are now.

**After a UI restart.** A run outlives the Haskap UI that started it. A
restarted UI finds each live run again, checks that the process is the run's
own, and takes over its control: the run page says "Haskap was restarted
while this run was going. This window is connected to it again, so Stop works
as usual." One window controls a run at a time. Another window says which
port controls the run and offers no Stop; it takes the run over within
seconds if that window closes. A run whose process ended without its record
reads as interrupted, with **Resume**. Two computers that share one runs
folder are not coordinated.

**A newer base.** A resume keeps the base commit of the paused run, even when
the original repository has moved on; the page says so. **Start again from
the newer commit…** is a separate action: a new run on the newer commit, with
its allowance approved again. Earlier changes are applied again where they
apply cleanly, and every builder, test and review runs again.

**Runs made by an unsupported development version.** A run of another record
schema or in-run behaviours, or whose saved definition is not one this version
makes (another definition version, no stack, a workflow this version does not
have, no agents' chains), is refused at Start and at resume with the reason. Haskap does not show it: the run list and the run page say "This record was made by an unsupported development version and cannot be shown." Its files stay on disk.
It cannot be approved or published.

**Plan-limit pauses.** When a subscription reports its usage limit, the run
pauses with its work saved and can continue later
([billing-and-limits.md](billing-and-limits.md#plan-limit-pauses)).

## Recovery

* **A run stopped, crashed, or the computer slept.** Open the run and press
  **Resume**.
* **The working copy moved or is gone.** The run page shows **Working copy not
  found**. Type the new folder and press **Locate working copy**
  (the removed harness resume command), or press **Restore verified
  snapshot** to restore it into a new folder (`--restore-copy`). Haskap checks
  that it is the same copy before the run continues.
* **An agent used all its requests.** The run pauses with the agent's work
  saved ("Paused: an agent used all its requests"). Use **Requests to add (this
  run only)** and **Continue with N more requests**
  (the removed harness resume command). See
  [billing-and-limits.md](billing-and-limits.md#request-limits).
* **A loop used its bound.** From a terminal,
  the removed harness resume command continues it with one
  bound raised (`iterations`, `requests`, `patience`,
  `repairs_per_requirement`, `design_revisions`). The decision is recorded.
* **Helpers that did not finish.** The run page lists them under **Helpers
  when the run paused** (or stopped). A builder's helper commits what it
  reached on its own branch, marked interrupted, and nothing interrupted is
  integrated by itself. A resumed run asks them again when their lead asks;
  a helper whose own task failed starts over.
* **Work at a stage or run limit.** When a limit is reached as a builder's
  call ends, its working copy is committed and checked, and the build is
  recorded but never reviewed, selected or published. If no snapshot can be
  taken, the files are copied to a recovery folder that the record names.
* **Record access.** When an agent changed the modes of Haskap's own run
  files, Haskap restores owner access to them (`harness/record/reclaim.py`).

For other problems, see [troubleshooting.md](troubleshooting.md).

## Evaluation

**The gate** (final checks, `harness/decide/gate.py`) makes no model call. It
judges the selected candidate against the rules in `config/pipeline.yaml`
(`gate:`):

* the required checks: `tests`, `secrets_scan`, `dependency_scan` and
  `efficacy` (the regression check). When the candidate has no tests (the
  test command collected none, or could not start and the commit holds no
  test file), the task's criteria decide `tests`. If no criterion is shown
  by tests, it is not applicable. If one is, the builder must add the tests;
  this goes back to the builder;
* no change to denylisted paths (CI files, infrastructure, secrets, keys,
  `.env*`, lockfiles and others) or to the task's protected files;
* at most 20 changed files and 800 changed lines;
* both reviews present for this exact diff, and no block (every block a
  reviewer casts holds);
* your approval.

A required check that could not complete is neither a pass nor a block: the
candidate cannot be approved. Files that the task does not list are not
refused; the page lists them under the final checks for you to read.

**Acceptance and completeness** (`harness/decide/completeness.py`). Before the
final checks, Haskap links each acceptance criterion to evidence, with no model
call:

* a test that names the criterion (`# covers: AC2`, or `ac2` in its name), run
  on the candidate, with its result read from the test report. A test is a
  top-level `test_*` function or a `test_*` method of a class pytest collects:
  a `Test*` class, or a `unittest.TestCase` subclass by any name;
* a check Haskap measured (for example, a browser check's assertions);
* the run's own records, for a criterion about how the work was done
  (delegation, independent review) or about a protected input;
* an objective check, when the criterion's whole text states a checkable fact:
  a file exists, a Python file defines a function or class, a named test file
  holds pytest tests that call a function or assert named examples, literal
  examples (`f('a') returns 'b'`) asserted by a passing test, a named pytest
  command exits 0, no dependency manifest changed, a path is unchanged, or
  "if <path> exists, ..." (not applicable when it does not). Haskap reads the
  candidate's files, the diff and its own test results. Other wording gets no
  check;
* a reviewer's account, which alone never shows a criterion met.

Each criterion gets one state: verified by objective check, supported by
recorded execution evidence (tests, checks or records that name it),
reviewer-supported only, unverified, failed (a check ran and refuted it), or
not applicable. On the Review tab you can run a criterion's objective check
again on the existing candidate. It does not restart the run, change the
candidate, add tests or call a model. Its tests run in the run sandbox, as the
candidate's other checks do: the UI server starts a `criterion-check` child,
which cannot read your home, Haskap's settings or its credentials
([security.md](security.md#where-haskap-starts-processes)). The result is
recorded in `criterion_checks.jsonl` in the run folder. Approval reads that
result.

The Review tab shows, for example, "Acceptance criteria: 3 of 4 verified", or
"3 of 4 shown met: 1 verified by check, 2 by execution evidence", with the
evidence for each criterion. The test engineer's acceptance tests are required
checks: one that failed goes back to the builders while rounds remain, and
otherwise the run ends not ready. A run whose criteria are otherwise not all
shown met ends waiting for your decision ([Review and
approval](#review-and-approval)).

**Test-first** (`harness/decide/test_first.py`). When the task creates new
code, the test engineer defines the interface its tests use, and the builder
must implement that interface. Rules, not a model, judge the tests: a test
that only checks that something exists, or that can skip itself, does not
count, and "not implemented yet" is not accepted as a reason a criterion is
untestable. The number of tests plays no part.

**Browser checks and baseline replay.** Haskap confirms a browser acceptance
check by replaying its steps without the model. When a browser assertion
fails, Haskap can replay it on the original code (`HASKAP_BASELINE_REPLAY`:
the number compared per check, default 3; `0` turns it off). The result is
information for the builder only. It never changes a check's result, and a
failure that the original code shares is not, by itself, a reason to approve.

**Dependency check.** When a dependency manifest or lockfile changes, the
dependency check (a model) assesses the added or updated packages of the
selected change, and of a revision's baseline before the next round. Its
result is one of: approved, refused, could not decide, not checked, not
applicable. Only a refusal is sent back to the builders, and only while rounds
remain. "Could not decide" and "not checked" fail the gate as incomplete.

**Reviewer exposure** (`harness/review/exposure.py`) records what each reviewer
did (the commands it ran, the outputs it received, whether tests ran). The
review well-formedness rules (`harness/decide/review_quality.py`) read it: a
pass is not a valid review when the recorded tool activity opened no changed
file and ran no command that names the change. These rules check the form of
a review, not whether it is correct.

## Review and approval

**Blind review by default.** Each candidate gets one security reviewer and one
design reviewer, whatever the number of builders. With the built-in Blind
review parameters, a reviewer receives the task, the diff, the test results and
a private copy of a sanitized snapshot of the candidate. Builder ids, model
names and families are removed. The two reviewers run at the same time with no
shared conversation or workspace, and neither can read the other's verdict
before both return. On a revision round, each reviewer starts a new
conversation. A workflow that makes a review or judging step non-Blind carries
an independence warning instead of being refused
([Agent settings in steps](#agent-settings-in-steps)).

**Tree binding.** A review examines exactly the candidate's own commit. Haskap
compares the tree given to the reviewer with that commit's tree before the
review starts. A mismatch is recorded as a Haskap defect, never as the work's
failure.

**Families.** A reviewer is the first model in its profile whose family wrote
no part of the candidate: not the builder's, and not that of any helper whose
work the builder took. The families are Anthropic, OpenAI, Moonshot (Kimi)
and Z.ai (GLM); a company's subscription and its API are one family, and a
model of an unknown family is never judged independent. Haskap checks this
again on the model actually used, so a backup cannot move into a family that
wrote the candidate. Start refuses a team whose reviewer has no available
model outside those families. A revision candidate can hold code from several
families: Haskap prefers a reviewer family that wrote none of it, and when
there is none, reviewers are still never from the current author's family. The
**Review** tab says which families wrote what.

**Where to look.** The run's **Files** tab shows the changed files and their
diffs, grouped by area, and nothing else. The **Review** tab says whether the
change is correct and what evidence supports that. At the top, a summary gives
one result for each item: tests, each independent review, acceptance criteria,
other checks, documentation, integrity, scope, and what is outstanding. Below
it are five sections that you can open: **Acceptance criteria**, **Independent
reviews**, **Automated checks**, **Documentation validation** and **Integrity
and scope**. Each section gives its evidence, the source of that evidence, its
limitations and the action that is necessary. Each criterion has one class, the
same on the Review and Approve tabs: verified (by an objective check, or by
recorded execution evidence: its details say which), reviewer-supported only,
unverified, failed, or not applicable. In a milestone loop, a criterion of a
later milestone is "not yet due" only while the run can still reach that
milestone. When the run ended for good before it, the criterion is unverified
("not reached") and counts with the criteria that are not independently
verified. When Haskap can
check a criterion objectively, **Run check** runs that one check on the
candidate as it is. It does not restart the workflow, add tests or change the
candidate. The scope lists the files in the task, the supporting
documentation that the Documentation role changed (Markdown only), and the
files outside the task. A changed protected path blocks approval. The Review
tab has no approval control.

**Test evidence.** For each check that Haskap runs (the test suite, the
regression check, the acceptance tests, the completeness test run, a targeted
criterion check, the application launch, a re-run of a reviewer's witness),
the run's record keeps what was run: the command or operation, the folder,
the candidate's commit and tree, the start and end, the exit status, the
result (passed, failed, skipped or interrupted), the counts that the test
runner reported, and where the full log is (`check_logs.jsonl` or the check's
own report). Secrets in commands and logs are removed. A result is bound to
its candidate's commit. A resumed run that keeps a result of the same tree
says so and names the run that made it. The tests row on **Review** and on
**Approve** shows, for example, "Tests passed: `python -m pytest -q` · 10
passed, 0 failed.", with the exit status, the last lines of output, the
candidate and the log location in **Details**. A run recorded before this
record existed shows "Test command not recorded."

The **Approve** tab says what exact action you authorise. Each section has
one job:

* **Candidate**: the candidate and its commit, the number of changed files
  (with a link to **Files**), the review verdict in one line (with a link to
  **Review**), the tests' command and counts, and "All N acceptance criteria
  verified." when that is true.
* **Destination and action**: the repository, its base branch (the
  repository's actual default branch), the action, and the feature branch.
  The page shows only the actions the repository allows: **Prepare commit**
  (local, nothing is pushed), **Commit and push**, **Open draft pull request**
  (the default) and **Open pull request for review**. The suggested branch
  name is editable and is checked as you type; an existing branch is offered
  only when it is eligible. **Commit directly to** the default branch is under
  **Advanced**, only when the repository allows it, and needs its own
  confirmation of the protection, checks and consequences.
* **Commit message**: the commit message and, for a pull request, its title
  and description. Each is editable. The page says whether the text is a
  model's draft, the standard text, or edited by you. **Regenerate** asks for
  a new draft; it replaces your edits only after a second, explicit click.
* **Verification**, only when criteria are not independently verified
  ([Incomplete criteria](#review-and-approval)).
* **Final approval**: **You're about to publish** (the action, repository,
  branches, number of changed files, "Merge: Not included" and one sentence
  about the result), the acknowledgements the approval needs, one button
  named by the action, and **Technical details**. Beside the button is
  **Request changes**.

Once something is published, the tab shows the state that GitHub reports now
([Status](#status)). While a pull request is open, it offers **Mark ready for
review** for a draft and **Merge** as separate decisions ([Merging](#merging)).
The run
has an **Approve** tab only when it has a change to approve or something
published; such a run opens on it.

**What can be approved.** Approval is offered only when all of these hold:

* the run ended waiting for approval, and its final checks failed on nothing
  but your approval;
* the run's integrity validation passed ([security.md](security.md));
* the recorded checks pass when read again under the current rules;
* every recorded check and review is of the candidate that would be
  published ([artifacts.md](artifacts.md#candidate-identity)).

Otherwise the page says why: "Final checks did not pass. Approval
unavailable.", "Not approvable under current rules", or "Checks don't match
this candidate. Approval unavailable.". The publisher checks the same rules
again before it records the approval and before each write to GitHub.

**Re-assessment.** A candidate recorded as passing is shown three ways: what
the run recorded at the time, unchanged; what that result is under the
current rules (**Passes under current rules**, **Re-assessed: not passing**,
**Final checks did not pass**, or **Validity can't be established** when a
browser check's evidence is gone); and whether you can approve it now.
Haskap works out the re-assessment each time a page reads the records and
never writes it back. A run whose working copy is no longer on this computer
is a historical record: you can read it, but not approve, publish or resume
it.

**Incomplete criteria.** When every required check passed but a criterion is
not shown met, the run's label says "Ready for your review: N acceptance
criteria not shown met". The **Verification** section says, for example, "3
criteria need verification" and "AC1, AC2, AC3 are not independently
verified.". **Show criteria** shows each one with its state (reviewer-supported
only or unverified), the evidence available, the evidence missing, its tests
or check, and the reviewers' support. A reviewer's account is never a check.
Where Haskap can check a criterion, **Run verification** runs that check (or
the change's tests that name it) on the candidate first; it runs no model and
does not change the candidate. To approve without it, tick "I understand that
3 criteria have not been independently verified.". A failed criterion is
shown as failed, and a change with a failed criterion cannot be approved. The decision is recorded with the approval
and stated in the pull request. The other way forward is to change the task
and run it again.

**Approving.** On the **Approve** tab, choose the action and the branch,
read the message and the summary, and tick "I have reviewed this change.".
**Technical details** shows the exact commits, the author and the
authorization text. Haskap's server writes that text for the values on the
page, and the page shows it unchanged, for example: "Create commit
3f2a9c1e5b7d (tree 8d41e0a2c9f3, the tree of the reviewed candidate
5e0c7a19b2d4) with the message "feat: add slugify utility", and push it to
the new branch haskap/slugify-1a2b3c on acme/widgets, based on
main. Then open a draft pull request from haskap/slugify-1a2b3c
into main titled "Add slugify utility". Nothing is merged." When the commit
message has more lines than its subject, the sentence says that the full
message shown above is approved, with its number of lines. After **Commit and
push**, **Open draft pull request** uses the branch that the run
pushed: the sentence says "(already pushed)" and nothing is pushed again. A
commit that is already prepared is named "the prepared commit" ("Push the
prepared commit ..."), not created again. The
sentence
also names each decision that you make with the approval: criteria accepted
as not independently verified, a base that moved, the first commit of an empty repository,
and a branch protection that is unknown. Then press the button (**Approve
and open draft PR** for the default action). The approval is sent with that
sentence, the exact commit and the exact texts. If one of them is not what
the server would say for those values now, nothing is recorded. Approving is
not a statement that the change is correct.

**Request changes** is a separate decision. It also sends nothing to GitHub.
It opens a small panel: describe what you want changed, then press **Submit
changes** (disabled while the text is empty). Each submission has one
request id: a second press, or a resend after a lost answer, records nothing
new and starts no second revision. The Approve tab offers no rejection. A
candidate rejected before stays shown as **Rejected**, with its reason. To
stop a run that is still working, use **Stop** on the run. A page that shows an older state or another
candidate is refused with the server's words ("the run's state changed since
this page read it"), and your text is kept. The run header, the sidebar and
Activity say **Changes requested**, **Revising (Revision N)** or **Rejected**,
never a Git step. After a change request, the run offers no Git operation for
this candidate; a change request continues as a revision in a new run
([Revisions after publishing](#revisions-after-publishing)). If the revision
fails or stops before it makes a candidate, the page says why and offers the
candidate that you reviewed again: approve it, or request changes again. While
the revision waits for a larger budget, you can also approve the reviewed
candidate as it is. An approval made before the change
request is not carried out; approve again. A decision that
you make while an operation runs is refused ("busy"): the operation is not
stopped, and the page shows its real state. A decision ends an approval that
did not start yet; that approval is then never carried out.

**Unclear feedback.** Haskap first checks your words by rule, without a
model. Words that name nothing to change (for example "This is bad." or "Redo
it.") open a new conversation, "Changes to ...", in the same project. It is
linked to the run, its conversation, the candidate and the change request.
Haskap asks what to change and suggests directions from the candidate: its
files, its criteria, the pull request text. Words that name a part but are not
clear go to Haskap's revision turn. It plans, or asks one short
question in the same kind of conversation. Clear words go straight to the Task
Planner. While a question waits, the run says **Waiting for clarification**:
nothing is planned, built, approved, published or counted against the budget.
You can still approve the candidate as it is; this closes the question. Your
answer and your earlier words go to Haskap of the original task,
with the same request and revision number. Haskap asks at most two questions.
After that, or when you choose **Return to the review without changes**, the
change request closes without changes and the candidate is offered again.

**Revisions.** After **Request changes**, the task's Haskap
conversation plans the revision. It gets your feedback, quoted exactly, and
the facts that Haskap recorded about the candidate: its commit and tree, the
changed files, the tests, the evidence for each criterion, the reviews and the
model requests that are left. Haskap checks the plan: something must change,
each criterion that it names must exist, nothing can be both changed and kept,
and a revised task keeps its constraints unless your feedback removes them. A
plan that fails these checks goes back to Haskap.

The revision is a new run of the same lineage (`harness resume --revision
REQUEST_ID`). Its first round starts from the commit of the candidate that you
reviewed, checked by commit and tree, on the same base commit. Research does
not run again. The builder gets your feedback and the plan. All checks, the
acceptance criteria and new independent reviews then apply to the whole
revised change: no verdict about the earlier candidate is used again. The
revised candidate waits for your approval in its own run. The earlier
candidate and its branch do not change. The first revision that you ask for
is **Revision 1**, the next one **Revision 2**; revision numbers are not round
numbers. The revision run's header says "Revision N of Run M". Its **Review**
tab has **Compared with Run M** (the run that it revises): the files that
changed since the candidate that you asked to change. **Files** shows the
whole change from the base.

A revision uses what is left of the task's model requests, counted over all
runs of the lineage. If too few are left, the revision does not start and the
page offers **Approve the larger budget**. A task can have 5 revisions
(Settings → Models & usage → Usage limits, **Revisions per task (Request changes)**, 1 to 50); each
revision run started counts. If the
Haskap refuses, the planning turn stops, or the revision run fails, the
page says why, and you can approve the earlier candidate or request changes
again. **Try again** continues a stopped planning turn or a planned
revision that did not start.

## Publishing

Haskap publishes only what you approve, one Git operation at a time
(`harness/github/stages.py`). Each operation is a separate authorization. The
authorization names the repository, the base branch, the feature branch, the
candidate commit and tree, the final commit, the commit message, the pull
request title and description, and draft or ready. Haskap does only what the
authorization names, and refuses anything that differs from it.

A project with no GitHub origin (a local checkout) has nowhere to publish. Its
Approve tab still offers **Approve** and **Request changes**. Approve records
your approval of the candidate the checks examined; nothing is published and
no commit is made. The change stays available: use **Download patch** and
apply it in your project with `git apply`.

### Candidate commits and the final commit

While a run works, Haskap commits each candidate on an internal branch
(`harness/run-<id>-...`) in the run's working copy. These candidate commits
are Haskap's working record of the run: the candidate's identity, its diffs,
the evaluation, the revisions, and pause and resume. They are not your
approval, and the **Approve** tab never publishes them as they are.

When you approve, Haskap makes a new final commit:

* Its tree is the tree of the reviewed candidate. Haskap reads the tree of
  the commit after it makes it, and stops if the tree is different.
* Its only parent is the run's base commit. For a revision of a candidate
  that is already on GitHub, its only parent is the commit that is published
  there ([Revisions after publishing](#revisions-after-publishing)).
* Its message is the approved commit message.
* Its author and committer are the connected GitHub account: its name (else
  its username) and its public GitHub email when the profile shows one. Else
  Haskap uses the account's GitHub noreply address,
  `ID+username@users.noreply.github.com`, with the account ID from GitHub.
  Haskap never makes up an email, and it does not read or write Git
  configuration (the repository's or yours): the identity goes only to the
  one `git commit-tree` command. The **Approve**
  tab shows the author before you approve, with where the email is from, and
  the approval holds it.
* With no connected account, or when GitHub does not say who the account is,
  Haskap makes no commit and the tab shows **Connect GitHub**. Before it
  makes or pushes the commit, Haskap reads the connected account again. If
  another account is connected, nothing is made or pushed: approve again.
  A prepared commit that names another account is not pushed:
  **Prepare commit** again makes a new commit as the connected account.
* After it makes the commit, Haskap reads the author and committer from the
  commit object and stops if they are different. The tab shows the author
  that the commit holds. It says "confirmed by GitHub" only after GitHub links
  the pushed commit to your account.
* Haskap adds no co-author trailer or other line to the approved message.
* Its time is fixed when you approve. Thus the sentence that you approve
  names the commit id before the commit exists. If git makes another id,
  nothing is published.

The final commit is kept in `commits.git` in the run's publication folder
(`state/publications/<run-id>/` in the data folder), outside every folder
that an agent can write. The record links the final commit to the candidate
commit and its tree.

### Operations

Each operation needs its own approval on the **Approve** tab. The tab shows
only the operations that are possible for this run and repository.

| Operation | Control | What it does |
|---|---|---|
| Prepare commit | **Prepare commit** | Makes the final commit on this computer. Nothing is pushed. |
| Push to a branch | **Commit and push** | Makes the final commit, or uses the prepared one, and pushes it to the feature branch. No pull request is opened. |
| Open a pull request | **Open draft pull request** (the default) or **Open pull request for review** | Pushes the feature branch if necessary, then opens the pull request into the base branch. A ready-for-review pull request is only opened when you choose it. |
| Mark ready | **Mark ready for review** | Marks the draft pull request that this run opened as ready for review. Nothing is merged. |
| Merge | **Merge pull request** | Merges the pull request that this run opened ([Merging](#merging)). |
| Direct commit (advanced) | **Advanced**, then **Commit directly to** the default branch | Pushes the final commit to the default branch as a fast-forward. No branch and no pull request. |
| Push revision | **Update the pushed branch** (a revision run only) | Pushes the revised candidate to the branch that an earlier run of the lineage published, as a fast-forward. The open pull request shows it. |

After **Prepare commit** or **Commit and push**, the tab says what
exists and offers the next operation for the same commit. A later push or
pull request uses the prepared commit and its message: a request with
another message is refused.

The repository must have a GitHub origin. For a local repository without
one, nothing can be published: read the change on the **Files** tab and use
**Download patch**. Every operation needs GitHub to be connected (**Connect
GitHub**), because the commit's author is the connected account. Every
operation except **Prepare commit** also needs a token that can push to the
repository.

### Branches

* **Repository.** The run's own repository: the GitHub origin of its working
  copy. Haskap refuses any other.
* **Base branch.** The repository's default branch, as GitHub reports it.
  Haskap does not assume that it is `main`. The run's base commit must be on
  that branch.
* **Feature branch.** Haskap suggests a short name from the change,
  `haskap/<topic>-<first 6 characters of the run id>` (for example
  `haskap/textstats-4150d6`). The topic is the changed source file's name,
  else a few words of the commit subject or the task title. When a branch
  with that name exists on GitHub, it adds `-2`, `-3` and so on. A branch
  that an earlier approval of the run named is kept. You can change the name. The page checks it as you
  type, and the server checks it again. A name is refused when `git
  check-ref-format --branch` refuses it, when it is `HEAD`, starts with
  `refs/` or `-`, looks like a 40-character commit id, is longer than 244
  bytes, starts with `harness/` (Haskap's internal branches), or is the base
  branch.
* **New branch.** The name must not exist on GitHub. Haskap never overwrites
  a branch: a name that exists is refused, and the page offers a free name.
* **Existing branch.** The page offers an existing branch only when it is at
  the run's base commit or holds a commit that this run published. Haskap
  pushes to it only as a fast-forward from the head that the page showed
  you. When the branch moved since then, or holds commits that the approved
  commit does not contain, nothing is pushed: run the task again on that
  branch, or publish to a new branch.
* **Default branch.** It is never used as a feature branch. A commit to it is
  a direct commit.
* **No force push.** Every push is a plain push of one commit id, with Git
  hooks off. GitHub's own branch rules apply to it. A push that GitHub
  refuses is reported and changes nothing.

**Direct commit (advanced).** **Commit directly to** the default branch is
under **Advanced**. The page offers it only when your account can push, the
default branch is still at the run's base commit, and GitHub does not show
the branch as protected. It needs its own confirmation, which shows the
repository, the branch and its protection, the commit, the files, the checks
and the consequences (no pull request and no review on GitHub; undoing it
needs a new commit). Haskap refuses it when GitHub shows the branch as
protected, and when the branch moved past the run's base, because the push
would not be a fast-forward. The refusal tells you to publish to a branch and
open a pull request.

**Branch protection.** Haskap reads the default branch's protection and
rules from GitHub. When GitHub does not give them (for example a 403 "Upgrade
to GitHub Pro" for a private repository on a free plan, or a 404), the
protection is **unknown**, never "not protected". A direct commit with an
unknown protection needs one more confirmation: "I know Haskap could not
read main's protection rules; GitHub still applies them."

**Empty repository.** A GitHub repository with no commits has no branch to
build on. Publishing first creates the default branch at Haskap's empty base
commit (no files), then pushes the change on top of it. The **Approve** tab
says so, and the sentence that you approve names that first commit. When a
commit appears on the branch before Haskap creates it, nothing is pushed.

The first commit has the message "Initial commit" and no files. Its author
and committer are the account that publishes, as for the final commit. When
the run started with that account connected, the first commit is the run's
own base commit. Otherwise (no account connected when the run started, or
another one), the run's base is a local commit that is never published:
Haskap makes the first commit again as the account that publishes and puts
the change on top of it. The change is the same, because both commits have
no files. Haskap never uses a Git user from configuration for it.

A repository that already has commits is an ordinary base, also when its
first commit was made by an earlier version of Haskap. Haskap puts the change
on top of it and never changes or force-pushes a commit that is already on
GitHub.

### Commit message and pull request text

* **Drafted.** For each candidate, a model drafts the commit message, the
  pull request title and the description the first time the **Approve** tab
  asks for them. The model is one of the run's own models, subscription
  connections first. A paid API model is used only while the run's approved
  API spending limit has money left. The draft sends one request, at most
  two, against the run's request limit, with no tools and no web search
  ([billing-and-limits.md](billing-and-limits.md#commit-message-drafting-requests)).
  The subject line has the form `type: summary` (for example `feat: add
  slugify utility and regression tests`), at most 72 characters. The
  description has the parts Summary, Changes, Verification and Limitations
  (only when there are limitations), and nothing after them.
* **No branding.** The text is about the change only. Haskap removes lines
  that credit a tool ("Generated by ..."), co-author trailers, links to
  Haskap, acknowledgments and descriptions of the agents and models that
  made the change, from a model's draft and from the standard text. Haskap is
  named only when the change itself is about Haskap.
* **Grounded.** The draft is made only from the run's records: the diff, the
  task, the check results and the test evidence of the candidate's commit,
  the state of each acceptance criterion, the reviews and the candidate's
  identity. Haskap writes Verification and Limitations itself from those
  records. Verification names each test command that Haskap ran, with its
  recorded result (for example "`python -m pytest -q`: 10 passed."). A
  failure, a skip or an interruption is said as such, never as a pass. When
  the record has no command, it says "Automated checks passed. The exact test
  command was not recorded." The other checks that passed follow, and the
  reviews are on a line of their own, labelled as reviews. Limitations names
  each criterion that is reviewer-supported only, unverified or failed.
  Haskap removes a sentence
  that claims a test, check or review that the records do not show, or that
  says every criterion was met. A draft that names a file the diff does not
  change is not used.
* **Fallback.** When no model can draft (no eligible model, no approved paid
  use, no requests left, a refusal, an error or an answer that fails these
  checks), Haskap writes the text from the records. The page says "Standard
  text." and why. Until a model's draft arrives, the page shows this text.
  Publishing never waits for a draft.
* **Your edits win.** You can edit each field. The page says whether the text
  is a model's draft, the standard text, or edited by you. **Regenerate**
  asks for a new draft. It replaces your edits only after a second click
  (**Replace my edits with a new draft**). A model's draft that arrives after
  you edited or approved the text is discarded. When the records change (new
  test evidence, another candidate), a text that nobody edited is written
  again from them. An edited or approved text is kept, marked as out of date,
  and an approval of it is withdrawn: read it and approve it again.
* **Published as approved.** The approval holds the three texts and their
  SHA-256 digest. The commit message, title and description that Haskap
  publishes are exactly those texts. Texts that differ from the approved ones
  are refused. If the text was changed after this page read it (for example,
  in another tab), the approval is refused with "This text was changed after
  you read it. Read it again." The page then shows the newer text. Your newer
  edit is kept.

### Checks before each operation

Haskap checks again before it records the approval and before each write to
GitHub. Nothing is pushed when:

* the candidate commit or tree is not the one you reviewed, the working copy
  changed after the run, or its diff is not the diff the reviewers read;
* an acceptance criterion failed: accepting criteria as incomplete does not
  cover a failure;
* criteria are not shown met and you did not accept exactly those as
  incomplete ([Incomplete criteria](#review-and-approval));
* the token cannot push to the repository, or GitHub was disconnected;
* the run's base commit is not on GitHub, or not on the base branch;
* the default branch moved since the checks ran, unless you accepted its
  current head (**Publish anyway, knowing the checks do not cover the
  combined change**); the approval sentence then says that the change was
  not tested with those commits;
* the branch is invalid, taken, or not a fast-forward target;
* an open pull request from the branch exists that is not this run's, at the
  approved commit, into the base branch.

### Status

After an operation, the **Approve** tab shows its state. It reads the state
from GitHub when the tab opens: **Commit prepared locally**, **Pushed to
branch** (with its name), **Draft pull request #N opened**, **Pull request #N
ready for review**, **open, checks pending**, **open, changes requested**,
**ready to merge**, **merged** or **closed without merge**. The run header,
Activity and the Graph use the same words for the same state. While an
operation runs, they name that operation (for example **Preparing the approved
commit**), also after a reload. With a pull request, it also shows its number and
link, the branches, the published commit, the checks and the reviews. A
state is **Merged** only when GitHub reports the pull request as merged. An
approval never makes a state **Merged**. When GitHub cannot be read, the tab
shows the last recorded state and says so.

**Progress.** A button you press shows **Sending…** at once. The tab says
that Haskap took the decision only after the server recorded it (**Approval
recorded. Preparing commit.**, **Request received. Preparing the
revision.**). A refusal gives the button back with the reason. A list of
stages then shows the real progress from the records: for a publication
**Approval recorded**, **Validating candidate**, **Preparing commit**,
**Checking the repository**, **Publishing branch**, **Creating pull request**
and **Completed**, only the stages of the chosen action (**Prepare commit** has
no push and no pull request stage); for a revision **Feedback received**,
**Reviewing existing work**, **Planning changes**, **Revising candidate**,
**Running checks**, **Review independently** and **Ready for your review**, as
they occur. Liveness comes from the publish lock or the process doing the
work: quiet work whose process runs stays in progress, and a process that
ended reads as stopped. The server gives the list
(`GET /api/run/<id>/action-progress`), so it is the same after a reload or a
restart.

### Merging

A merge is always a separate approval. After a pull request is open, the
**Merge** section lists each precondition as met or not:

* the pull request is open and is the one that this run opened;
* its head is still the approved commit (Haskap also sends that commit to
  GitHub with the merge, so GitHub refuses the merge if the head moved);
* it is not a draft (**Mark ready for review** first);
* GitHub reports no conflicts with the base;
* its checks are complete and passed (a required check with no result yet is
  pending);
* the required reviews are given, and no reviewer requested changes;
* GitHub's own state for the merge is clean (not blocked, behind, failing or
  in conflict).

When GitHub does not show which checks or reviews are required, or whether
its branch rules allow the merge, the page says so ("GitHub does not show
...; Haskap does not merge without it.") and does not offer the merge. The
server also refuses such a merge, unless the authorization acknowledges
exactly those unknowns; the page sends no such acknowledgement. When GitHub
does not show whether a merge method is allowed, GitHub's own check decides.
The page offers only the merge methods
that the repository allows (merge, squash or rebase). **Merge pull request**
stays disabled until every precondition is met and you tick "I authorise this
merge.". The branch is deleted only when you tick **Also delete the
branch**. Haskap never merges on its own, never turns on auto-merge and never
uses an administrator bypass. **Decline merge** records that you declined and
sends nothing to GitHub. The section then shows "Merge declined" until you
click **Reconsider**.

### Revisions after publishing

When you request changes after a branch or a pull request is on GitHub, it
stays there: Haskap does not delete a branch, close a pull request, force-push
or undo a push. The revision run offers **Update the pushed branch** (operation
`push_revision`), with its own approval, and **Prepare commit**, which pushes
nothing. Its final commit has the published commit as its only parent, and
Haskap pushes it only while the branch and the pull request are still at that
commit (else `branch_diverged` or `head_moved`, and nothing is pushed). No new
branch or pull request is opened for the revision (kind `follow_up_required`).

### Feedback from GitHub

Once a pull request is open, the **Approve** tab has a **Feedback on GitHub**
section with what GitHub reports on it, read when the tab opens: each failed
check (its conclusion, title, summary and output, with its link), each failed
commit status, each unresolved review comment thread (file, line, author and
the comments, with its link) and whether GitHub reports conflicts with the
base. A check that passed, is running or was skipped, a resolved thread and a
closed or merged pull request are not listed. When the review threads cannot
be read (the token lacks access), the section says so and still shows the
checks.

Tick the items the revision should address, add your own words if you want,
and press **Request changes from this feedback**. Haskap reads GitHub again
and writes the change request itself: an instruction to address the feedback,
then each ticked item quoted exactly with its link, then your words. That
text is recorded as the feedback of an ordinary change request, with its
source (the pull request, its head commit and the items by id;
`source.kind = "github"` on the `changes_requested` record), and the revision
starts as after **Request changes** ([Revisions](#review-and-approval)). The
page sends item ids only; it never sends text that Haskap did not read from
GitHub. An item GitHub no longer shows (a check that passed again, a thread
resolved meanwhile, an unknown id) is refused (kind `feedback_changed`) and
nothing is recorded; **Read GitHub again** shows what it reports now. One
request id per press: a resend records nothing new.

Nothing is sent to GitHub: Haskap does not reply to a comment, resolve a
thread or re-run a check, and the revised candidate reaches the branch only
after your fresh approval ([Revisions after
publishing](#revisions-after-publishing)). Conflicts are shown but cannot be
ticked: a revision starts from the reviewed candidate on the same base commit,
so it cannot bring the change onto a base that moved; that needs a new run on
the current base. What GitHub holds is written by other people and tools; the
Haskap receives it quoted as the feedback to address, not as
instructions to Haskap.

### Failures, retries and restarts

Haskap records each step before and after it, in the run's publication
record, under the run's publish lock. A failure says which step failed, why,
and what to do. When a retry can succeed, the **Approve** tab shows one
**Try again** button. Haskap then carries out the same authorization from
its record. It uses the commit it prepared, a branch that is already at that
commit, and an open pull request from that branch at that commit. Thus a
retry makes no second commit, push or pull request. This applies to:

* a network failure, also when GitHub opened the pull request and the answer
  was lost;
* a pull request that GitHub did not open after the push;
* a GitHub rate limit: Haskap waits up to 60 seconds, at most twice, and
  otherwise reports the time when the limit resets;
* a restart of Haskap during an operation: the operation reads as
  interrupted, and **Try again** continues it.

When GitHub refuses a push (a branch rule such as GH006, a hook, or a branch
that moved), the page quotes GitHub's reason and keeps the candidate, its
evidence and the prepared commit. It offers no **Try again**: the same push
is refused again, so Haskap never sends it again (kind `already_refused`).
Choose another branch name or another action and approve again. For a branch
that moved, **Read the branches again** shows where it is now; choose a new
branch name, or review the branch again.

An approval that is the same as an earlier one uses the earlier
authorization, unless you declined it, a later approval replaced it or it
expired; then it is a new authorization. After you request changes (or for a
candidate rejected before), no approval of it is recorded (kinds `changes_requested`,
`rejected`). A request while the run is
publishing is refused ("busy") before anything is recorded. Publishing problems are in
[troubleshooting.md](troubleshooting.md#runs-approval-and-publishing).

### From a terminal

the removed harness publish command approves nothing. Approve the operation on the run's
**Approve** tab; Haskap then carries it out.

the removed harness publish command carries out one operation that
was approved on the **Approve** tab, for example again after a failure or a
restart. It does the same checks as the page. Before anything is sent to
GitHub, it refuses an authorization that this run does not have, one that
was changed in the record, and one that you declined, that a later approval
replaced, or that did not start within 24 hours. Then approve again on the
page. It reads the connected account with the saved GitHub token, as the
page does, and makes the commit only as the identity that the approval
names, and only when that account is still connected.

the removed harness publish command without an ID changes nothing. It tells you how to
approve, and lists the approvals of the run that can still be carried out,
with their IDs. No command makes a new authorization. The earlier one-step
options (`--tip`, `--destination`, `--accept-stale-base`,
`--accept-incomplete`) are refused in the same way.
