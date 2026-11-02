# Agents

An **agent** is a purpose, instructions, tools, models and limits. In a
conversation or a run, each agent is one model-backed participant. A step
gives an agent a **role**: the responsibility it has there, for example writer,
reviewer or coordinator. Each built-in agent has one role, with fixed tools
and authority (`Role` in [`harness/models.py`](../harness/models.py)); your
own agents have the tools you choose ([Custom agents](#custom-agents)). A run
with two builders has two builder agents, and each candidate gets its own
reviewer agents.

In the app, an agent uses the model saved in its [agent
profile](#agent-profiles) and nothing else. A run started from the command
line (`harness run`) uses `config/agents.yaml` for a role with no saved
profile. That file also holds each model's settings (temperature, output
limit, timeouts).

The final checks and the owner's approval are not agents. The final checks
are code in `harness/decide/` and make no model request
([workflows.md](workflows.md#review-and-approval)). How a run creates files,
selects a candidate, plans a revision and handles failures, timeouts and Stop
is in [workflows.md](workflows.md#execution).

## Roles

The [catalogue](catalogue.md#agents) gives the generated detail of each agent:
its instructions, inputs, outputs, tools and limits. This table is a summary.

| Agent | What it does | Tools | Can stop approval |
|---|---|---|---|
| Task Planner | Talks with the owner and writes the task ([workflows.md](workflows.md#task-planner)). It sees attached pictures itself, so its models must read images ([Attachments](#attachments)). It can send a [repository reader](#repository-reader). | File viewer (`view` only), code search and git history on the target repository; document reading and data queries on the repository and the conversation's attached files. | No. |
| Objective splitter | Splits a command-line objective into tasks (`harness run "objective"`). The app always starts from a task. | File viewer. | No. |
| Research | Investigates the task and returns approaches with sources, one for each builder. In an investigation, its approaches are the report. | File viewer on the working copy; web tools when the run allows them. | No. |
| Builder | Implements the task and adds tests in its own working copy. | Terminal, file editor, task list, test runner, code search, git history, document reader, data queries, charts. | No. |
| Documentation | Keeps the project's Markdown documentation true to the candidate ([below](#documentation-role)). | Terminal without network, file editor limited to Markdown, code search, git history. | No. |
| Author | Writes standalone papers and reports from recorded results in local LaTeX templates. | Terminal, file editor, task list, code search, git history, `notify_person`. | No. Haskap compiles the PDF offline with SyncTeX and checks every result and figure reference. |
| Illustrator | Makes method diagrams and data figures from recorded run outputs. | Terminal, file editor, task list, code search, git history, charts. | No. Haskap renders SVG/PDF offline and keeps element and data provenance. |
| Test engineer | Writes acceptance tests from the task before the build. | Terminal, file editor and test runner in its own working copy; it may add test files only. | Its tests are required checks. |
| Security reviewer | Examines the candidate for security problems. | Terminal and file editor in a blind snapshot; code search, git history. | Yes: any block. |
| Architecture reviewer | Examines correctness, structure and maintainability. | Terminal and file editor in a blind snapshot; code search, git history. | Yes: any block. |
| Coordinator | Selects among eligible candidates, or plans a revision. | None. | No. It cannot make a blocked candidate eligible. |
| Dependency check | Assesses the dependencies a change adds or updates. | None; web search when allowed. | Yes: a refusal or no answer fails the final checks. |
| Escalation summary | Explains why a run stopped without a change to approve. | None. | No. |
| Evaluator | Scores an artifact against protected criteria in a loop workflow, from another model family than its producers. Haskap applies the thresholds. | File viewer, code search, git history; the run's records (`run_records`), except in a confirming evaluation. | No. |
| Browser acceptance | Checks the candidate in a browser against the acceptance criteria. | A browser on the application under test. | Yes, only for an assertion that fails and fails again in Haskap's replay. |
| Visual inspector | Examines screenshots that Haskap takes. | Closer views of the screenshots. | No: advisory. |
| Designer | Designs a custom workflow with you in a conversation, and drafts an agent's text from your notes ([Custom workflows](workflows.md#create-a-workflow-with-designer)). Haskap checks every proposal; you approve what is saved. Subscription models only. | None. | No. |
| CAD Builder | Builds a CAD model as editable parametric source and tests it; exports STEP files into the repository when the task asks ([Design a CAD part](workflows.md#cad-design)). | Terminal, file editor and the CAD tools (run, measure, render, export, the CAD reference) in its own working copy. | No. |
| CAD Reviewer | Reviews the checked CAD export in 3D against the task, with exact measurements. | The 3D viewer of the checked export; the file viewer. It cannot change the model. | Yes: changes it still asks for, or a requirement it cannot verify. |
| Attacker | Tests the copy of your application Haskap starts for one class of weakness ([Test security](workflows.md#security-testing)), and returns each finding with an executable proof. | Terminal reaching only the started copy, file viewer and code search in its own copy. It changes no file. | No. |

The Attacker is a built-in agent of the Test security workflow. Its terminal
reaches only the copy of the application Haskap starts, in a sealed network
namespace (see [security.md](security.md), "The sealed target"); it cannot reach
the internet, your other services, the local network, DNS or the cloud metadata
address. It reads the code and probes the started copy live, changes no file, and
is offered only inside Test security.

The CAD Builder and the CAD Reviewer are built-in agents made of
tools, as a custom agent is: their tools are listed on their page, and
**Duplicate** copies one into **My agents**. The CAD agents use the CAD tools
that `./setup.sh` installs; the CAD Reviewer also needs a model that reads
images. The Task Planner can give these agents steps where their tools fit.

The test runner, code search, git history, document reader, data queries and
charts of the built-in agents are the tools of the same names in
[custom agents](#custom-agents): the reading tools only read their own copy,
and the test runner's result is the agent's own, never Haskap's check. The
document reader needs the document readers that `./setup.sh` installs. When
they are missing, the Builder still runs without the document reader, and its
instructions say so; data queries and charts need nothing installed.

### Repository reader

The Task Planner can send a repository reader when the repository is large or
a question needs many files read. The reader reads the repository in a
conversation of its own, with the file viewer, code search, git history and
the conversation's project context. It has no terminal, no file editor and no
web access. It returns a short report and findings with `path:line`
references to the Task Planner, so the Task Planner's conversation stays
small. For a small, direct question the Task Planner reads the files itself.

* It is part of Haskap, not an agent of a workflow. You do not configure it.
* It uses the Task Planner's model and connection, with the same subscription
  and API rules. A paid connection needs the conversation's spending limit.
* Its model requests count against the conversation's model requests, and
  its spending is the conversation's spending.
* One reader makes at most 12 model requests. One Task Planner turn sends at
  most 2 readers. A third is refused, and the Task Planner is told why.
* The conversation shows "Task Planner asked a repository reader:" with the
  question and the result. The turn's records keep the question, the result
  and each tool call, and Troubleshooting shows them.

Haskap's own tools (these, the document and CAD tools and the archive reader)
take a path relative to the agent's copy, or an absolute path inside it. A
path outside the copy, also through `..` or a link, is refused, and the
refusal says what to give.

The leads (Lead Builder, Lead Researcher, Lead Reviewer) and the helpers are
in [Team tree](#team-tree).

The workflows of the task decide which roles take part
([workflows.md](workflows.md#composition)). Every role of a chosen workflow
takes part; there are no optional agents.

### Specialists

The test engineer, Browser acceptance, the Visual inspector and Documentation
are specialists. The test engineer runs with Build's **Write tests
first** option, and the Visual inspector with Test in a browser's **Check
appearance** option, which is experimental and advisory
([Options](workflows.md#options)). The Simulated user agent was removed with
its workflow: a saved custom agent made from it, or a workflow that names it,
is refused with one sentence. Each specialist is a versioned profile in
`harness/catalog/profiles/` ([extending.md](extending.md) shows how to add
one). A specialist's spending comes from its own stage threshold, a share of
the run threshold stated in its profile. Adding a specialist does not raise
the run threshold. Its results go to the Coordinator, and to a builder or a
reviewer only when the team shares that profile's results with it.

Browser checks have these rules:

* Every browser assertion must name the acceptance criterion it checks.
  Haskap replays each session without the model. A failure must hold in the
  replay to go to the builder. An assertion that no criterion explains, or a
  replay that cannot run, leaves the check incomplete, never passed.
* An assertion whose selector matched no element is given back to the agent
  once, with the page's accessible names. The agent may correct the
  selector, and Haskap replays it. The agent cannot remove an assertion that
  is tied to a criterion.
* Comparison with the original code (experimental): for a failed assertion,
  Haskap replays the recorded steps on the run's base revision. The result
  (for example "also fails" or "only on this change") is information only and
  never a reason to approve. `HASKAP_BASELINE_REPLAY` sets how many failed
  assertions per check are compared (3 when unset; `0` turns it off). It
  makes no model request.
* No one is asked how to start the application. The builder states the
  launch in its completion; without that, Haskap reads the project's own
  declaration (for example a `Procfile` web process or a `package.json`
  `start` script). A launch that fails fails Browser acceptance on that
  candidate.
* Recorded browser results are read again under the current rules wherever
  they are shown, approved or published ([artifacts.md](artifacts.md#evidence)).

## Documentation role

The Documentation role is experimental. It runs inside the build stage of
Build (Alone, As a team or Competing), Build in milestones and
Fix a bug, after a builder commits and before Haskap's tests and reviews.
So the tests, checks and reviews see the candidate with its documentation.

**When it runs.** Code evaluates the documentation rule (`documentation-rule/1`)
on what the build changed and on the task. The rule holds when the change
adds, removes or changes a public interface, adds a source module, changes
setup or configuration, changes a command line or an entry point, or when the
task mentions documentation. It does not run for a change to tests, private
code or Markdown only. It does not run when the task's acceptance criteria
name the only files that may change and no Markdown file is among them; the
record says "not applied: the task limits changes to ...". When a Markdown
file is among them, Haskap takes only the Markdown files within them. Each
evaluation is recorded (`documentation_rule`).

**What it may change.** It works in its own copy of the candidate, without
git history. Its file editor may change Markdown files (`*.md`) only. Its
terminal has no network, and the path guard refuses a command that writes
another file (`HARNESS_DOCS_ONLY`). Haskap takes back only the Markdown files
it created, changed or removed. A change to an existing file that is not
Markdown rejects its whole contribution.

**What Haskap checks.** In each Markdown file it changed, Haskap checks the
relative links and the file references. Haskap classifies each documented
command (safe to run, requires credentials, external access, consequential,
runs until stopped, unknown). It runs only the safe commands of code blocks,
each block in a scratch copy with no network and a 60-second limit. It checks
the other commands without running them (`bash -n`, `make` targets and
variables against the `Makefile`, provider CLI options against the pinned
`--help`). A broken link or a failed safe example goes back to the role once.

**Output limits.** On an API connection, `documentation_output_per_request`
(32,000 tokens), `documentation_output_per_call` (128,000) and
`documentation_output_continuations` (2) in `config/pipeline.yaml` limit what
it writes.

**Independence.** Its model family counts as one of the candidate's authors,
so the reviewers are chosen outside it ([Reviewer routing](#reviewer-routing)).

**Authoring policy.** Every agent that creates or changes code or
documentation (builders, their leads and helpers, the test engineer and the
Documentation role) gets one text, `prompts.AUTHORING_POLICY`. The task's
instructions come first. Haskap checks Python file headers as advice on each
candidate (`authoring_check`); this check never blocks a candidate.

The result is recorded as `documentation_update` ([artifacts.md](artifacts.md#run-records)).

## Author and Illustrator

Author and Illustrator are ordinary profiles in **Building**, directly after
Documentation, and can be used by hand or by Designer in any workflow.

Author uses a local IEEE, Elsevier, ACM, Springer LNCS or arXiv LaTeX template
and writes only from recorded results and supplied figures. Haskap compiles
with the pinned Tectonic engine and its prefilled cache, with `--only-cached`,
`--untrusted` and SyncTeX. It refuses numbers absent from recorded run values
and missing figure files. The PDF and exact source-line map are viewable in
Preview. Author's defaults are Web search Auto, Hand-offs and Notifies.

Illustrator writes Graphviz or Mermaid source and figure specifications.
Haskap renders offline to SVG/PDF and maps nodes and edges to source lines.
Data figures use only recorded run outputs; every plotted point carries its
run or measurement id, series, x and value. Vector output, a colour-blind-safe
palette, labelled axes and readable legends are checked before the artifact is
accepted. Illustrator's defaults are Web search Off, Hand-offs and Silent.

In Research by computation, **Make figures and diagrams** adds
Illustrator and **Write a paper** adds Author. The recorded study
flows to Illustrator first, then the report and illustrations flow to Author.
`./setup.sh install writing` installs the pinned tools and compiles every
template once to pre-fill the offline cache.

## Agent profiles

An **agent profile** is the saved choice of model and connection for one
agent: a **primary** and up to five ordered **backups**. Each model-driven
agent has one profile. The **Agent profiles** page has two tabs, in the same
order as on the Workflows page: **Built-in agents**, grouped as Planning,
Building, Review and Checks, and **My agents**
([Custom agents](#custom-agents)). The page opens on **Built-in agents**.

To set an agent's profile:

1. Open **Agent profiles** in the sidebar.
2. Select the agent's row.
3. In the primary picker, type part of a model or connection name, then
   select a choice.
4. Optional: select **+ Add backup**, then choose a backup. Repeat for up to
   five backups. Use the arrow buttons (or Alt+Up and Alt+Down) to change the
   order.
5. Optional: set **Web search**, **Downloads**, **Communication**, **Interrupts**
   and **Context management**. For a built-in agent, **Profile default** removes
   its saved Downloads, Communication or Interrupts override.
6. Select **Save**.

**Cancel** discards the unsaved changes. **Clear profile** clears the draft;
a saved cleared profile is removed.

### What the page shows

* The overview row: the purpose, the primary as *model · connection* with a
  **Subscription** or **API** badge, the backups in order, and the state:
  *Saved*, *Unsaved changes* or *Not set*.
* Four labels after the model line: **Web search**, **Downloads**,
  **Communication** and **Interrupts**. Hover or keyboard focus opens an
  explanation of the value, the full scale and where the value comes from.
* The status: **Available** when an entry of the profile can be used,
  **Unavailable** only when none can. When the agent runs on a backup, the
  row names it ("Using backup 1") and says why the primary is unavailable.
  Status comes from local records and the [model registry](providers.md#model-registry),
  never from a model request ([providers.md](providers.md#availability)).
* The pickers list every subscription choice first, then every paid API
  choice. A choice that cannot work for the agent is shown with its reason
  and cannot be picked.
* **Web search: Auto, On or Off**: whether this agent may search
  ([research.md](research.md#who-may-search)). It belongs to the agent, not to
  a model. A workflow can override it for one step, and a run can disable
  search for itself.
* **Downloads: Offline, Registries only or Open**: what the agent's commands
  may download. Offline allows no downloads, Registries only allows the
  configured package registries, and Open also allows other hosts. Haskap's
  own services and cloud metadata addresses stay closed in every mode.
* **Context management: Auto, Favor quality or Conserve usage**
  ([Context management](#context-management)).

An unsaved draft stays while you move around Haskap. Reloading or closing the
page asks first.

### Web search, Downloads, Communication and Interrupts

These four settings belong to each agent. A custom agent saves its own
values. Every built-in, variant and Haskap-owned agent can edit and save
Downloads, Communication and Interrupts on its own profile; **Profile default**
removes that exact profile's sparse override. The catalogue profile declares
the default, and a variant without its own override uses its base profile's
declared values. A workflow can override any of the four settings for one step;
an unset workflow parameter inherits the agent profile's current value
([Agent settings in steps](workflows.md#agent-settings-in-steps)). Duplicating
a built-in copies its effective Downloads, Communication and Interrupts into
the custom agent, including saved overrides.

**Downloads** controls what the agent's terminal may reach for downloads. It
is separate from Web access and Web search. Documentation and the CAD Builder
declare **Offline**; every other catalogue profile defaults to **Open**. A
custom agent with no Downloads value inherits its template or home profile.
The retired Network in commands values migrate once: On becomes Open, Off
becomes Registries only, and a profile with no saved value keeps its catalogue
default. Legacy custom-agent imports without a Downloads field remain
Registries only rather than gaining Open.

**Communication** controls what the agent can see from other agents:

| Value | Meaning |
|---|---|
| **Blind** | Receives a scrubbed task packet. Who made the work, which model made it and other agents' reasoning are removed. |
| **Hand-offs** | Reads the typed results that earlier steps pass to it, not their conversations. |
| **Shared board** | Reads and posts typed artifacts on the run's shared board, with every post recorded. |

**Interrupts** controls how far the agent may interrupt the owner. Each level
includes the levels below it:

| Value | Meaning |
|---|---|
| **Silent** | Works and reports at the end. Never interrupts. |
| **Notifies** | May raise a notice without stopping. |
| **Asks** | May pause to ask the owner a question and wait. |
| **Requests approval** | May pause and request a decision with consequences, such as more resources or network access. |
| **Approve everything** | Haskap also pauses for approval before every download or install, each new host and each hand-off from this agent's step. |

Blind and Hand-offs use the packet paths. Silent grants no interruption tools.
Notifies grants `notify_person`; Asks also grants `ask_person`; Requests
approval also grants `request_approval` for budget, time, compute, network or
an online source. Approve everything grants that tool as well, and its enforced
requests offer Approve once, Approve this kind for the rest of the run (one host
for a host request), and Decline. Notices open a corner toast, and important notices stay in
**Needs your attention** until acknowledged. Questions and approvals pause the
run without a process waiting, and the person's decision resumes the same
conversation. Task Planner and Designer questions keep their existing durable
conversation semantics. Haskap's own spending checkpoints pause runs regardless
of an agent's Interrupts value.

The declared defaults preserve existing behaviour: build workflow review steps
and the Security and Architecture reviewer profiles use Blind; the Task Planner
and Designer use Asks; the CAD Reviewer uses Hand-offs; other agents use
Hand-offs and Silent. A Blind default is not a lock. A workflow can choose a
non-Blind review or judging step, with a recorded independence warning
([Agent settings in steps](workflows.md#agent-settings-in-steps)).

### Rules

* Haskap refuses a choice that cannot work when you save it, with one reason
  (for example "Visual inspector needs image input; this model does not offer
  it").
* Haskap never replaces a saved choice. If its connection is later
  disconnected, turned off, at a limit or its model withdrawn, the profile
  keeps it and shows it **Unavailable** with the reason. Routing then uses the
  next usable entry.
* Saving a profile authorizes no spending. A paid API entry is only a
  possible paid route; a run that may use it asks for an [API spending
  limit](billing-and-limits.md#api-spending-limit).
* A run needs a saved primary for each agent it uses. The setup page names an
  agent with none and links to its profile. The Task Planner's profile is
  needed to start a conversation.
* Kimi Code is available for every agent (experimental)
  ([providers.md](providers.md#kimi)).

The profiles are kept in `haskap-data/config/agent-profiles.json` (mode 600,
no credential). Web search, built-in Downloads, Communication and Interrupts
overrides, and context settings are kept apart from the models, in
`web-search.json` and `context-management.json` in the same folder. The
`profile_settings` object in `web-search.json` holds only explicitly saved
Downloads, Communication and Interrupts values, keyed by exact profile id;
custom agents keep those values in their own files.

## Custom agents

A **custom agent** is an agent that you make: a name, a purpose,
instructions, tools, models and limits. It runs in the same runtime and
sandbox as every agent. It has no runtime, billing, context store or
permissions of its own.

To make one:

1. Open **Agent profiles** and select **Create agent**.
2. Give a **Name** and a **Short description**. In **Start from**, choose
   **Blank** or a built-in agent; the new agent gets the tools and the purpose
   of that agent. Select **Create**. Its editor opens.
3. Write its **Purpose** and **Instructions**. The Task Planner and Designer
   use the purpose to decide when to use the agent, and the agent gets it as
   its job. The instructions are added to the agent's prompt; they never
   change its tools or permissions. The **Short description** is the one
   line shown for the agent in agent lists and pickers. To get a first
   version, select **Draft with Designer** and type notes: Designer drafts
   the three fields from the notes,
   the name and the tools, in one request on its subscription models (never a
   paid API). The draft fills the fields but is not saved; change it, or
   select **Undo draft**. Without a model for Designer, the editor says why,
   and you write the text yourself.
4. Under **Tools**, turn on what it may do. The tools are in groups: Read,
   Change, Run, Web, Project, See, Documents and CAD.
5. Choose its models. Optional: under **More**, choose its expected inputs and
   outputs, lower its limits per call, and set **Web search**, **Downloads**,
   **Communication**, **Interrupts** and **Context management**. The editor
   previews the four agent-setting labels. An unset Downloads, Communication
   or Interrupts value inherits the template or home profile's default.
   Designer can propose Communication and Interrupts when it drafts a custom agent.
6. Select **Save**.

To copy a built-in agent, open it and select **Duplicate**. The copy gets its
purpose, instructions, tools, saved models, Downloads, Communication and
Interrupts; the built-in agent does not change. **Import** reads an agent file
([Import and export](workflows.md#import-and-export)). A new, copied or
imported agent is in **My agents**, and a workflow step can use it. The **⋯**
menu of a custom agent has **Duplicate**, **Disable** (or **Enable**),
**Export** and **Delete**. Haskap refuses to delete an agent that one of your
workflows uses, and names the workflow.

The editor also shows:

* **Tools**: a switch for each tool, with one line about it. A tool that
  needs another tool turns it on too (**Edit files** and **Run commands** need
  **Read files**), and the editor says so. The line of a tool says what it
  needs, except **Read files**: the editor says once that the tools that use
  files need it. A tool that needs a program that this computer does not
  have says what is missing.
* **Web access** (Web group): Haskap's web search and web page reader. It is
  off for a new agent. It works only when the run, the workflow and the
  agent's **Web search** setting allow it. It does not change what the agent's
  commands reach. Downloads is an agent setting, not a tool switch.
* **Search code** and **Read git history** (Read group): search the agent's
  copy for text or a pattern (file, line and text of each match), and read
  its git log, blame and past commits. They change nothing. They skip links
  and files that can hold credentials. History is only that of the agent's
  own copy (HEAD and its ancestors).
* **Run tests** (Run group): runs the repository's test command (the one
  Haskap's checks use), or some of its tests, confined like Haskap's own test
  runs. The agent gets the counts and, for each failure, the test, the file
  and line, the message and a short trace. This is the agent's own run:
  Haskap still runs its own checks on the candidate. A step gives it only to
  a role that can run commands.
* **Read documents**, **Query data** and **Make charts** (Documents group):
  * **Read documents** reads PDF text (the pages that the agent names, at
    most 50 in one call), Word files (.docx: headings, lists and tables), and
    the cells of spreadsheets (.xlsx, .xlsm, .ods) and CSV files (a cell
    range, at most 1000 rows and 100 columns in one call). Text in images is
    not read. Formulas are not run: the agent gets the values that the file
    keeps.
  * **Query data** runs one SQL query (SELECT or WITH) over CSV files and
    SQLite databases in the agent's copy. A database is opened read-only. A
    query that writes, attaches a database or loads an extension is refused.
    A query stops at its time limit and returns at most 5000 rows.
  * **Make charts** draws a line, bar, scatter or histogram chart from data
    that the agent gives, as a PNG or SVG file in its working copy. The same
    data gives the same file. It needs **Edit files**.
  * Each call is a new confined process: no network, no access to Haskap's
    data, the home folder or other agents' copies, and limits on size, CPU
    time, memory and time. The files must be in the agent's own copy.
    ./setup.sh installs the PDF and Excel readers with Haskap.
* **Roles it can take**: the roles of a workflow step that the agent can
  fill, from its tools only. **Why not** gives the reason for each other role.
* **What holds it**: the limits that Haskap enforces for the agent, and any
  limit that it does not enforce.

What is enforced:

* **Tools decide.** The agent gets only the tools that it has, and in a step
  only those that the step's role allows (`harness/catalog/protocols.py`).
  Its **Downloads** setting separately decides whether commands are Offline,
  limited to package registries or Open, also when it has **Web access**.
* **Instructions do not give privileges.** Haskap adds them after its own
  instructions for the role, marked as the words of the person who set up the
  agent. Tools, permissions, paths and network come from code, never from
  text.
* **Roles come from tools, not names.** An agent of yours can fill a role,
  a lead role included, when its tools fit the role. A lead keeps the
  workflow's rules for delegation. Haskap's own functions (the Task Planner,
  the dependency check, the escalation summary and Designer), the final
  checks, approval and publishing are never an
  agent's.
* **Limits can only be lower.** Requests per call and time per call cannot be
  more than the limits of the role.
* **Project context** is a tool in the Project group: the project items that
  the task holds, only when the task uses project context
  ([Project context](workflows.md#project-context)). An imported agent has it
  off.
* **An import gains nothing.** An imported agent has no **Project context** or
  **Web access**, whatever its file lists. A legacy import with no Downloads
  field stays **Registries only**, never gaining **Open**.
* **A run keeps a copy.** At Start, the run saves each custom agent it uses
  in its definition. A later edit, disable or delete does not change a run
  that started, or its resume.
* **Saved is not eligible.** Each call checks the connection, its limits and
  spending authorization again, as for every agent ([Backups](#backups)).

Each custom agent is a file in `haskap-data/config/custom-agents/` (mode 600).
A file that Haskap cannot read is kept aside and listed in **My agents** with
**Delete**. An agent that an earlier build of Haskap made is listed as **Made by
an earlier build: recreate it.** Haskap does not use it: delete it and create
it again.

## Recommended setup

The recommended setup is the set of profile defaults Haskap proposes for the
connected subscriptions. It proposes up to six positions for every agent: a
primary and up to five backups. One engine makes it (`harness/runtime/profile_defaults.py`).

### How the positions are chosen

* **Eligibility.** Only choices that availability allows are proposed
  ([providers.md](providers.md#availability)). A model the plan does not
  include, a connection that is off or not signed in, or a connection whose
  provider's terms do not allow the role is never proposed. A connection at a
  usage limit that stands is placed lower, and the preview says so.
* **Primary and Backup 1: quality.** Each kind of role has an order of
  models (`ORDERS`), from published evidence: the independent Artificial
  Analysis Intelligence Index, the providers' own benchmark tables, and runs
  that Haskap accepted. Backup 1 is a suited model on another subscription
  when there is one, so it also covers a used-up plan.
* **Backups 2 to 5: resilience.** Other quota accounts first. Two models on
  one subscription are one account. A second model on a subscription already
  in the list comes after every other account and is marked "Shares the
  primary's usage limit": it covers a model failure, not a used-up plan.
  Among the other accounts, one whose last usage reading shows a window at
  90% or more comes later. An unknown reading changes nothing. Diversity never
  changes the Primary or Backup 1.
* **Paid API last.** A paid API position (OpenAI API, Anthropic API, Kimi
  Platform) comes after every subscription position, at most Backup 5 while
  subscription positions remain. A reviewer whose only independent model is
  on a paid API gets it as its primary. It is marked "Used only if enabled and
  approved": Haskap uses it only when its connection's **Use this connection**
  switch is on and the run's spending is approved
  ([billing-and-limits.md](billing-and-limits.md#api-spending-limit)).
* **Review independently.** Reviewers, review helpers and the Evaluator begin
  on a family outside every primary of the roles that write the candidate.
  The writers' lists never hold the reviewers' primary family. The Research
  helper may hold it last, because it also serves a Lead Reviewer.
* **Images.** A role that works from images gets a model only on a
  connection that sends images: Claude Code, Codex, the Kimi Code CLI and the
  paid APIs. The GLM Coding Plan sends none.
* **Reasoning.** The reasoning setting belongs to the role
  (`harness/runtime/role_setup.py`), whatever model the profile holds. Haskap
  sends it on the ChatGPT plan and the Claude subscription. Kimi Code and the
  GLM Coding Plan use their own default.

### Recommended models

The first tier of each order (the full orders and their sources are in
`ORDERS` and `SOURCES`; the preview cites them under each agent's
**Sources**):

| Kind | Agents | First tier, in order |
|---|---|---|
| Deep | Research, Lead Researcher, Lead Builder, Security reviewer, Architecture reviewer, Lead Reviewer, Evaluator | Opus 5.5, GPT-6.1 Sol, Sonnet 5.5, GLM-5.3, K3 (Kimi Code) |
| Conversation | Task Planner (models that read images only) | Opus 5.5, GPT-6.1 Sol, Sonnet 5.5, K3 (Kimi Code) |
| Code | Builder, Documentation, Test engineer, CAD Builder | Sonnet 5.5, GLM-5.3, Opus 5.5, GPT-6.1 Sol, K3 (Kimi Code) |
| Split | Objective splitter | GPT-6.1 Sol, GLM-5.3, Sonnet 5.5, Opus 5.5, K3 (Kimi Code) |
| Light | Builder helper, Research helper, Review helper, Coordinator, Dependency check, Escalation summary | GLM-5.3-Flash, Haiku 5.5, GPT-6 Luna |
| Vision | Browser acceptance, Visual inspector, CAD Reviewer | GPT-6.1 Sol, Sonnet 5.5, Opus 5.5 |

The independence rule can move a model out of its tier position for a role.
The preview marks a choice as provisional when its evidence is
vendor-reported only, or when Haskap has no accepted run on it (every GLM
choice, for example).

Designer is light work. A custom agent uses the kind it declares
(`work_kind`), else the kind of the built-in agent it was made from, else the
kind its tools give it.

### One eligibility rule

One rule (`harness/providers/eligibility.py`) decides if a model on a
connection can serve a role now. The recommendation and the run suggestion use
it. It is made of the same two checks a run makes before each request, and
nothing overrides it:

* availability ([providers.md](providers.md#availability)): connected, turned
  on, allowed by the provider's terms, in Haskap's catalogue, supported by the
  pinned runtime, in the plan, not at a usage limit, and with what the role
  needs;
* spending: a saved key is not spending approval. A paid API entry runs only
  when its connection is turned on and the run's API spending is approved.

### Suggested for this task

The Task Planner can describe what a task needs (kinds of work, routine or
hard, long inputs, images) in the same turn that writes the task. No extra
request is sent. Haskap uses it only to choose which order a seat uses for
this run: for example, a builder on scientific analysis or on hard work uses
the deep order. When the saved list of such a seat starts outside the first
tier of that order, run setup shows one line, "Suggested for this task", with
the reason. **Use for this run** changes this run only; the profile is not
saved. A paid API or a connection that is turned off is never suggested. Without the description, or
for a seat the task does not change, nothing is suggested and the saved list
is used.

### What Haskap learns from its runs

After each run, Haskap keeps counts per connection, model, kind of work and
task class (routine or hard) in `<state>/model-evidence.json` (mode 600). It
keeps no prompt, answer, task text, file name, finding, conversation or
repository name, and it sends nothing anywhere.

* Limits, used-up plans, refused keys, outages and Haskap's request bound
  never count against a model.
* A routine success never counts for hard work. A run of unknown difficulty
  moves nothing.
* A model moves at most one place, only inside its tier, and only when it and
  the model before it each have at least 20 results and its result is clearly
  better.
* The preview shows a **Confidence** word for each agent's primary:
  **Not measured yet** (no result), **Low** (under 20 results) or **Medium**
  ("Haskap runs: 23 of 30 succeeded."). A later position with results shows
  its own word. Confidence is about this computer's runs only. Published
  comparisons are not proof that a model is better for your task, and the
  preview never says "best".

### When Haskap fills profiles

When a subscription connects (a sign-in finishes or a key is saved), Haskap
fills the profiles that are empty, or that still hold an earlier automatic
fill that you did not change, with the recommended setup, and the
**Agent profiles** page says so in one line. The line shows one time: after a
reload it is gone. Select **Dismiss** to remove it before then. Haskap does the same when it
starts and finds a subscription connected that it has not seen before (on a
new data root: each subscription that is already signed in). A profile you
saved, applied or restored is not changed. A filled profile can end in a paid
API backup ("Paid API last", above); the line then says that it is used only
within a run's approved API spending.

### Apply recommended setup

1. On **Agent profiles**, select **Apply recommended setup**. The preview
   shows one line for each agent: its name, the primary it gets, how many
   backups and what Apply does. Select a line to see the agent's current list,
   the recommended positions with their billing, the reasoning setting, the
   confidence and the reason. Showing it writes nothing. A custom agent is
   listed too, ranked as the built-in agent it was made from.
2. Untick **Apply this change** for an agent you want to keep as it is. Or
   select **Apply only this** on one agent: it changes that profile only,
   after a backup, and keeps the preview open.
3. Optional: tick **Replace** for a profile you chose yourself, or for a
   profile with no record of who chose it. Without the tick, these profiles
   are kept.
4. Select **Apply**.

Haskap applies exactly what the preview showed. It never changes a
connection's switch or a spending approval. If the setup or the profiles
changed in between, it shows the preview again. Before it writes, it backs up
the saved profiles to `haskap-data/config/agent-profiles-backups/` (folder
mode 700, files mode 600).

To undo, select **Restore previous profiles** and choose a backup. Restoring
also backs up the profiles it replaces.

**Connections** at the top of the preview shows each connection as
**Available** or **Unavailable**. A connection that is turned off is
Unavailable and is in no recommended list; its entries in a list you chose are
marked "(Unavailable)" and are skipped by runs. A paid API is only a last
backup, used when a run's spending is approved. **Refresh availability** reads
the connections' model lists again and shows one line per connection. It
sends no model request
([providers.md](providers.md#refresh-availability)). When the page opens,
Haskap reads only the lists that are due.

From the command line:

```sh
harness profiles apply-defaults --dry-run
harness profiles apply-defaults
harness profiles apply-defaults --replace builder
harness profiles restore
harness profiles restore <backup>
```

`--dry-run` prints the mapping and changes nothing. `--replace PROFILE` also
replaces one customised profile. `restore` without a name lists the backups.

## Backups

A call runs on its agent's primary. It moves to the next entry of the saved
list, in order, only when the entry it is on has become:

* **unavailable**: its connection was disconnected, its key or sign-in was
  refused or ended, its plan expired, or the model is not offered or not in
  the plan; or
* **limited**: a usage limit the provider confirmed, a balance used up, or a
  rate limit or an outage that persists after the call's retries.

It never moves because of the task: a role that could not finish, an answer
in the wrong form, a tool action the guard refused, failing tests, the request
bound, a content refusal or a spending stop. Those end the call on the entry
that ran it. A model outside the saved list is never used.

### What is checked before a move

Haskap checks the next entry with the same check the pages and Start use
(`availability.entry_check`): the capability the role needs, the connection
connected, turned on and not at a limit, the provider's rules for the role,
the context the task needs against the model's window, web search when the
task requires it of the agent, and reviewer independence. A paid API entry
also needs the run's [API spending limit](billing-and-limits.md#api-spending-limit),
and the ledger must admit the call. A run with no API spending limit never
moves to a paid API entry ("No API spending limit was set for this run.").
An entry that fails a check is skipped with its reason, and nothing is sent
to it.

Entries on the same subscription share its allowance. When one stops at the
plan's usage or rate limit, or its sign-in is refused, Haskap skips the other
entries on that subscription without a request. A failure of one model only
leaves the subscription's other models usable.

### What happens on a move

* The call continues where the previous entry stopped: the same message, a
  hand-off of what that entry did, and the same working copy. Completed tool
  actions are not repeated.
* When an agent that writes the candidate (a builder, the Documentation
  role, or a helper of one) moves to another family, Haskap checks the
  reviewers and the Evaluator again against the families that wrote the
  candidate. A move that would leave a reviewer with no independent model is
  not made. Every entry that worked on the call counts as an author.
* The run does not try a left entry again until the provider's reset time
  (ten minutes for a rate limit or outage that gave none; the rest of the run
  for a refused key or sign-in, or a confirmed usage limit without a reset
  time).
* Whether the agent may search does not change. Which search it uses is
  worked out again for the new entry ([research.md](research.md#search-routes)).

When no entry is left, the call stops. If a limit is among the reasons, or a
connection needs you to sign in again, the run pauses with its work saved ([billing-and-limits.md](billing-and-limits.md#plan-limit-pauses)).
If only the API spending limit is in the way, the run stops at a spending
checkpoint. Otherwise the call fails and says why each entry could not take
it.

### What is said and recorded

* The Activity of the run says each move, and the agent's status names the
  backup in use.
* `chain_transition` records the agent, the role, the entries it moved from
  and to, the cause, the result of each check and whether the API spending
  limit admitted the call. `chain_exhausted` records a list with no entry
  left. Both are in the audit log ([artifacts.md](artifacts.md#run-records)).
* A conversation's Task Planner follows its profile's list the same way. A
  paid API backup takes a turn only after you select **Allow paid backups for
  this conversation**.

## Reviewer routing

Every candidate gets one Security reviewer and one Architecture reviewer, whatever
the number of builders. Each reviewer runs on the first entry of its profile
whose **family** wrote no part of the candidate (`select_reviewer_models`):
not the builder's family, not the family of a helper whose work the builder
took (at any depth), and not the Documentation role's. Haskap checks the
separation again on the model that answers, so a backup cannot move into a
writer's family.

* A different model of the same family, or the same provider's subscription
  and API, gives no independence. GLM on the GLM Coding Plan is the `zai`
  family, also when it runs through Claude Code.
* Start refuses a team whose reviewer has no usable model outside the
  writers' families.
* A revision candidate holds code from more than one author. Its `lineage`
  lists every author family. Haskap prefers a reviewer family that wrote none
  of it; when there is none, reviewers are still never from the current
  author's family. The Review page says which families wrote what.
* A Lead Reviewer's helpers are evidence for its one verdict. They never
  count as additional independent reviews.
* **Spread reviewers** is an option on the Agent profiles page, shown only
  when you have two or more connections. When on, Haskap prefers a *different
  connection* — a subscription or an API — for the reviewers than for the
  builder, and, when they must share one, a different model on it. It is
  best-effort and never weakens the family rule above: independence is always
  kept. It is off by default.

## Context management

Context management decides how much of each model's context window an agent
uses, and when its conversation is compacted. Haskap keeps the run's
essential state across a compaction.

### Per-profile strategy

The per-profile strategy is experimental. Each agent profile has one
setting (`harness/runtime/context_strategy.py`):

* **Auto**: the role's own policy, by the task's complexity.
* **Favor quality**: each model's whole window; compaction only near it.
* **Conserve usage**: compacts earlier and sends less. Reviewers, review
  helpers and the Evaluator get the standard behaviour, never lean.

**How each model is handled** on the profile shows what the setting means for
each model of the list. The overview row says "Context: Favor quality" or
"Context: Conserve usage" when the setting is not Auto.

Auto chooses one of three behaviours for each call:

| Work | Standard task | Large task |
|---|---|---|
| Planning (Task Planner, Objective splitter) | lean | standard |
| Research (and its lead and helpers) | full | full |
| Building (builders, Lead Builder, helpers, test engineer) | standard | full |
| Review (reviewers, Lead Reviewer, Review helper, Evaluator) | full | full |
| Documentation | lean | standard |
| Coordinator | standard | full |
| Browser acceptance | standard | standard |
| Short checks (Dependency check, Escalation summary, Visual inspector) | lean | lean |

A task is large for Build in milestones, Build or Plan a
change with **Use helpers**, Research by computation or
Improve a measured result, for more than one builder, with delegation turned on
(the default), or with four or more workflows. Otherwise it is standard. The
code also has a small-task behaviour, for Build or Fix a
bug alone, but no task's workflow is ever that small: both run with
the independent reviews.

The behaviours use only settings that the provider documents, as the [model
registry](providers.md#model-registry) records them:

* **full**: the whole window the connection gives the model (for example the
  `[1m]` window on the GLM Coding Plan). On an API connection, Haskap's
  condenser keeps twice the usual recent tool output.
* **standard**: the connection's window, compacted by the runtime near it.
* **lean**: Claude Code holds a 1M model to 200K
  (`CLAUDE_CODE_DISABLE_1M_CONTEXT`); the GLM Coding Plan gets no `[1m]`;
  Codex compacts at `model_auto_compact_token_limit` and the Kimi Code CLI at
  `reserved_context_size`, at half the window; on an API connection the
  condenser runs for every agent with tools, at half width. The agent is also
  asked to read in a targeted way.

Where no documented setting compacts earlier, the runtime's own compaction
applies and the strategy says so. An unknown window is never guessed. The
per-run [task token limit](billing-and-limits.md#token-limits) does not
change with this setting.

### Compaction observation

Haskap does not prevent a runtime's own compaction; it observes it. Codex,
Claude Code (Claude subscription and GLM Coding Plan) and the Kimi Code CLI
each report a compaction in their own records. Haskap records each one as a
`context_condensed` event, with the token figures only where the runtime gave
them. It records the context size of the last request as the runtime
reported it, or an estimate labelled as such. The run's Activity and each
agent's **Context** details show these records.

After a reported compaction, the next turn Haskap sends starts with a state
card: the agent's role, its write permission, its web search permission, its
connection, the run and stage, and the task exactly as first given. In a loop
run it also has the current brief. The card asks the agent to read exact
evidence again where exactness matters.

### Loop briefs and run records

In a [loop workflow](workflows.md#execution), each increment, revision and
repair starts a fresh session with a brief built from the run's state
(`harness/context/brief.py`). The brief lists the goal, the accepted scope,
every constraint verbatim, the assignment, what is verified, open problems,
what was tried, decisions, artifacts, references and bounds left. The scope
and the constraints are never shortened. The six sections from what is
verified to the references share a budget of about 12,000 characters (the
section titles and the "more not shown" lines can take it slightly past);
what does not fit is replaced by a count and a reference. What was tried
shows at most 8 attempts. The goal, the assignment and the bounds
left are not capped.

A loop's agents and their helpers have the read-only `run_records` tool
(`list`, `read`, `find`). It reads only the run's own records and those of
the runs it continues, from an allow-list. Request logs, billing and
authorisation files are refused. Output passes through record redaction. In a
writer's `run_records`, the reviewers' and the Evaluator's searches, answers
and helpers' records show as hidden lines; a loop's producer still reads the
Evaluator's scores and evidence, which are the loop's feedback. A security or
architecture reviewer reads only its own of them. A confirming evaluation in Refine
against a rubric gets no `run_records`.

Before a loop continues from a checkpoint (a fresh session, a model change, a
restart or a resume), Haskap checks that the goal, scope, constraints,
pending work, artifacts, protected inputs and bounds survived. If the check
fails, the loop does not continue.

### Project context

In a project, each Task Planner turn gets a short **PROJECT CONTEXT** section
before the conversation: a few items from the other conversations in the
project, each with its source and how sure it is
([workflows.md](workflows.md#project-context)). The size of the section
depends on the model's context window. The Task Planner treats the items as
data, and the current conversation wins. It names the items it relied on,
and Haskap puts those items in the task, each for the roles that need it.
A run's agents get only the items for their role, in the task. No agent gets
whole conversations, and no run agent can search the project.

### Masking

On an API connection, Haskap's own condenser masks the output of old tool
calls (`harness/review/masking.py`). It applies to builders always, and to
every other agent with tools under the lean behaviour. It never masks the
system prompt, the opening message with the task, the tool calls themselves
or the latest test output. Reviewers and the Evaluator are never condensed:
a reviewer whose context reaches 90% of the window fails the call instead.
Subscription runtimes use their own compaction, described above.

## Team tree

The **team** is the agents of one run, with who leads whom.

### Leads and helpers

A **lead** is a Lead Builder (in a builder's place), a Lead Researcher (in
Research's place) or a Lead Reviewer (in a reviewer's place). A lead runs as
the role it replaces, with that role's tools, working copy or snapshot,
output and authority, plus lead instructions ([catalogue](catalogue.md#variants)).
A lead starts **helpers** with Haskap's `delegate` tool only; delegation
must be on for the run ([workflows.md](workflows.md#delegation)).

* **Lead Builder**: splits the work into bounded tasks for builder helpers,
  each in its own working copy. It integrates their work one helper at a time
  and runs the tests on the combined tree. The checks and reviews judge the
  combined candidate.
* **Lead Researcher**: splits a research question among research helpers and
  combines their findings into the approaches.
* **Lead Reviewer** (experimental): divides a large review among review
  helpers, each in its own copy of the snapshot. It returns one verdict under
  the same blocking rules. Its helpers add no verdict of their own.

Each agent has its own profile, so a lead and its helpers can use different
models, providers and connections. A helper never takes its lead's model or
connection. A vendor's own sub-agents are never used.

### Who may lead whom

One rule decides what may sit under a lead: **an agent has its lead's
permissions or fewer** (`allowed_children` in
`harness/workflow/agents.py`).

* Builders (builder helpers, Lead Builders) may sit under a Lead Builder.
* Reviewers (review helpers, Lead Reviewers) may sit under a Lead Reviewer.
* Readers (research helpers, Lead Researchers) may sit under any lead.
* Nothing that edits files may sit anywhere under a reviewer, at any depth: a
  review must not change the candidate it judges.

A helper may itself be a lead, to the run's depth limit (nested leads are
experimental). The setup page
offers only the valid choices and says why it offers no others.

### Run-only edits and saved profiles

The Task Planner proposes the structure (the workflows, who leads whom, the
helper kinds, the delegation limits), not the models. In the team
(**Agents, models and settings** in the Proposed plan, or **Plan details**),
each agent shows the primary and backups of its own saved profile. For this
run you can:

* change any agent's model, connection and backups (**Model and backups for
  this run**);
* make an agent a lead (**Make this agent a ...**) or return it to the plain
  role (**Stop leading: make this agent a ...**);
* add a helper under a lead, move one under another lead, or remove one;
* set the delegation limits (**Delegation limits**).

The server checks each edit and refuses one that breaks a rule, with the
reason. An edit applies to this run only and marks the agent *Changed for this
run*. It reaches the saved profile only through **Save to profile**. **Undo my
changes to this agent** returns it to what was proposed.

**Save this team** keeps the whole setup under a name, to use again
(`harness/runtime/saved_teams.py`). A saved team is checked again when it is
used; one that no longer validates says what is wrong.

The team is frozen at Start, with each agent's list. A lead can start only the
helper kinds declared under it, within the approved limits. Anything else is
refused ("no helper is configured for this agent").

## Tools

Each role gets a fixed set of tools (`harness/agents/roles.py`). An agent gets
Haskap's own tools, the SDK's confined terminal where its role has one, and
for some roles the SDK's think and task-list tools; on a subscription runtime, the runtime's
own web search only in a session granted search. The SDK's and the runtimes'
own sub-agent and delegation tools are never given.

* **File viewer** (Task Planner, Objective splitter, Research, Evaluator,
  reader helpers): the file editor with every command but `view` refused by
  the path guard, and an archive reader. No terminal.
* **Terminal and file editor** (builders, test engineer, reviewers, builder
  and review helpers, Documentation): the terminal runs in a confined shell.
  It and the file editor may write only the agent's own working copy or
  snapshot and a scratch directory. The path guard refuses paths outside them
  or on the denylist. Provider keys are blanked in the tool environment.
* **Reviewers** work in a blind snapshot of the candidate: no `.git`, no
  branch name, no author. They may run the tests and write a witness test in
  their own snapshot. Nothing they change reaches the candidate.
* **No tools** (Coordinator, Dependency check, Escalation summary): each
  answers with one structured result. The Dependency check may get web search.
* **Browser** (Browser acceptance): a browser on the
  sandboxed application under test, and no other network.
* **Web search and the page reader** reach an agent only as the run's search
  permissions allow ([research.md](research.md#who-may-search)).
* **Terminal network**: the agent's **Downloads** setting decides it.
  Documentation and the CAD Builder declare **Offline**, with no network.
  **Registries only** reaches only the package registries; **Open** also reaches
  other hosts. All other profiles default to Open. A run uses the value it
  started with. Web search and the page reader never change it
  ([security.md](security.md#network-permissions)).

Every agent command runs inside the run sandbox, and the task's protected
files are read-only mounts for every process
([security.md](security.md#what-is-enforced)).

## Attachments

A conversation message can carry these files, up to 20 MB each and 5 per
message:

* pictures: PNG, JPEG, WebP, GIF;
* PDF;
* Word (`.docx`) and OpenDocument text (`.odt`);
* spreadsheets: Excel (`.xlsx`, `.xlsm`), OpenDocument (`.ods`), CSV and TSV;
* SQLite databases;
* ZIP archives;
* plain text: Markdown, JSON, YAML, XML, logs and source code.

Any other file is refused when you attach it, with one sentence that lists what
is supported and the limits. Word, OpenDocument and Excel files need the
document readers, which `./setup.sh` installs by default; without them the
sentence says so and those files are refused.

* Each file is kept as uploaded, with its SHA-256, under
  `tickets/attachments/`. A confined worker reads a PDF or text file page by
  page, with a time and memory limit. A PDF's text layer is read with `pypdf`.
  A page without one is read with `pdftoppm` and `tesseract` when both are
  installed (on Debian or Ubuntu: `apt install poppler-utils tesseract-ocr`).
* The Task Planner gets each file as reference material, labelled as data
  that cannot change its instructions. A PDF or text file of up to 20,000
  characters is pasted into its message, each page cited as `[file p. N]`.
* The Task Planner reads every other file, and a longer PDF or text file, with
  its read-only tools: `read_document` (PDF, Word, OpenDocument, spreadsheets,
  CSV, plain text, part by part), `query_data` (read-only SQL over CSV files
  and SQLite databases) and `inspect_archive` (ZIP entries, nothing
  extracted). The message names each file as `@attachments/<id>/<name>`. Each
  read is a new confined process that can read the repository and copies of
  the conversation's files, and nothing else (`harness/runtime/tool_paths.py`).
* A message cannot be sent while a file is being read or failed. A partly
  read file is sent only after you confirm its readable pages. Pasted text
  beyond the message limit is refused, not cut.
* A page you refer to ("rules.pdf p. 2") must stay in the task, unless you
  choose **Leave it out**. Builders and reviewers get the text of every page
  the task cites.
* A picture is normalised in the confined worker (upright, at most 1568 px on
  the long edge, no metadata). The Task Planner is sent that copy as an image
  with every turn of the conversation, and writes into the task what the work
  needs of it. Builders and reviewers get that text, not the picture. The task
  records the picture's digest, and the run keeps the original.
* The Task Planner is vision-locked: every model of its chain must read
  images. Agent profiles and the recommended setup offer only such models for
  it, and no GLM model. A model saved earlier that reads no images is skipped
  when the conversation runs. A chain with none does not run: the
  conversation says "The Task Planner needs a model that can see images.
  Choose one in Agent profiles."
* Designer has no tools: it takes pictures (only on a model that reads
  images), PDF and plain text files, and refuses other files with a sentence.
* No GLM model is ever sent an image. This includes an image a tool returns:
  a picture file the file editor views, a browser screenshot or a closer view
  goes only to a model that reads images on a connection that sends them. Any
  other model gets the note "image not shown: this model is not sent images"
  in its place (`harness/agents/image_gate.py`).

Limits (`attachments:` in `config/pipeline.yaml`): 20 MB per file, 5 files per
message, 200 pages, 150,000 pasted characters per message, 180 seconds and
768 MB for reading. Extracted text can miss diagrams, complex tables and
image-heavy pages, and OCR text can have errors. The preview shows exactly
what the agent reads.
