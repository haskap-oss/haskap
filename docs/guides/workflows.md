# Conversations, workflows and runs

This page describes how a conversation with Haskap becomes a plan, how a run
of that plan executes, and how the result is approved and published. The plan's
steps are [catalog entries](entries.md): pinned, unmodified open-source
projects, each run through an adapter with the same controls. For the model of
each agent, see [agents.md](agents.md). For spending and usage limits, see
[billing-and-limits.md](../models/billing-and-limits.md).

The path of one piece of work:

1. The owner says what they want in a conversation.
2. Haskap reads the project, asks what it needs and proposes a plan made of
   catalog entries, with the workflow that runs it.
3. The owner checks the plan and chooses **Start run**.
4. The run works in the same conversation. Every entry runs inside Haskap's
   controls: the sandbox, the connections, the spending limit, the risky-command
   check and Haskap's checks of the result.
5. The owner approves the result, asks for changes or rejects it. Approving a
   change to a GitHub project opens a pull request; nothing is pushed to the
   default branch.

## Haskap

Haskap is the agent the owner talks to. It reads the project with read-only
tools, asks what it needs and proposes a plan. It changes nothing in the
project: a run does the work, after **Start run**. It runs on the model chosen
for it ([agents.md](agents.md#agent-profiles)).

**Attached files.** **Attach files** (the paperclip) by the message box offers
**Upload files** or **From Library**. Haskap reads pictures, PDF, Word and
OpenDocument text, spreadsheets, SQLite databases, archives and plain text
files, up to 20 MB a file and 5 files a message. Any other file is refused when
it is attached. See [agents.md](agents.md#attachments).

**The task.** A proposed task holds its goal, **Done when** (what the finished
work must do), **Stop if** (when to stop trying) and its assumptions. The plan
card shows them under **The full task**.

**Licences.** Before a plan uses an entry whose licence limits its use, such as
one free for non-commercial use only, Haskap asks whether the work is within
it. In a conversation on a project, **Yes, and remember for** the project keeps
that answer for the project's later conversations. The plan then says so on
one quiet line with **Forget**; after **Forget**, **Start run** waits and
Haskap asks again. A "No" answer is never remembered. See
[Free and non-free entries](entries.md#free-and-non-free-entries).

**The proposed plan.** When the task is ready, the conversation shows the
**Proposed plan**: the goal, the steps (each a catalog entry with its credit),
the **Workflow** with its graph and **The workflow in words**, and one line on
how it runs: the model and its connection, where it runs, what it works on and
the spending limit. Haskap may propose the owner's own agents for steps, by what
their tools allow.

**Before it can start.** What must be done first is on the card, and **Start
run** waits for it: an entry to install (**Install** on that step), a sign-in
with a step's vendor, an account a step needs (**Connect**), or a confirmation
for an entry that could be misused. Accounts that bill outside the spending
limit are named on the card.

**Changing the plan.** The owner says what to change in the same conversation,
for example "No web research" or "Keep it under $5". Haskap proposes a new
version. A plan changed meanwhile is never started unseen.

**Versions of the plan.** Each version's card stays in the conversation where it
was proposed. When a new one comes, the card before it collapses to one line
(its title, how many steps it has, and its version) and the new one opens below.
The card's header opens or collapses any of them. Only the newest has **Start
run**; an earlier one is the same card, to read, with its own graph. A version a
run was started from stays above that run. A conversation keeps its last 20
earlier versions.

**Workspace.** **Workspace**, in the bar at the top of a conversation with
Haskap, opens Haskap's own workspace beside the chat: what it and its guests
did, its files, its changes and its commands. It is there from the start, says
"working" while a turn runs and then how many files there are. Where there is
more of the conversation above or below, its edge fades out softly under that bar
or over the message box.

**Guests.** Typing @ and an agent's name brings that agent into the
conversation: Haskap's guests (the Critic, the Reviewer, the Researcher, the
Explainer and others) and the owner's saved agents. There is no limit on how many; past four, the chat
says once that more agents make replies slower and dearer, as each turn reads
what they all said. Guests only suggest: a change to the run comes from Haskap
as a card. See [agents.md](agents.md#custom-agents).

**Idle conversations.** After 30 minutes with no turn, Haskap closes the
conversation's session on this computer to free its memory. Nothing is lost:
the next message opens a new session with the conversation so far.

## Custom workflows

A saved workflow is a recipe used again: catalog entries, skill packs and the
owner's own agents chained into steps, with Haskap's checks and the owner's
decision at the end, and the inputs it asks for each time. It has no goal and no
**Start run** of its own.

* **Make one.** On **Agents and workflows**, the **Workflows** tab, **New
  workflow** opens a conversation with Haskap. Haskap shows the workflow with its
  graph and **Each time, it asks for**; **Save workflow** keeps it. The owner can
  also ask for a reusable workflow in any conversation.
* **From a plan.** **Save as workflow** on a **Proposed plan** keeps that plan's
  workflow. The questions Haskap asked become what it asks for each time.
* **The Workflows tab** lists only saved and imported workflows. **View graph**
  opens a workflow's graph; **View workflow** lists its steps, Haskap's checks
  and what it delivers. **Rename** and **Delete** are there too; a deleted
  workflow moves to Trash.
* **Use one.** The owner asks Haskap in a conversation, for example "Use Build
  and scan until clean on my login bug". Haskap fills the inputs, asks for any
  that are missing and shows a **Proposed plan** marked **From your workflow**.
  It runs like any plan.

### Import and export

**Export all workflows** and **Import a workflow** are in the menu beside **New
workflow**. The file holds each workflow's steps, checks and inputs, never what
a run sets (models, machines, Library items, project notes). An import is
checked first and writes nothing until **Import** is chosen; nothing runs from
it.

## Projects and the conversation list

A project groups conversations in the sidebar. **＋** (**New project**) beside
Projects makes one. A conversation's **⋯** menu has **Rename**, **Pin**, **Move
to project** and **Delete conversation**. A project's **⋯** menu has **New
conversation here**, **Project context**, **Rename project** and **Delete
project**; deleting a project moves its conversations to **Ungrouped**.

Haskap groups a conversation into a project only on a clear sign: the same
GitHub repository or the same local folder. A conversation the owner moved
stays where it was put. Automatic grouping can be turned off in Settings,
System, Conversations.

Above the list, **Needs your attention** lists the conversations that wait for
the owner and the ones where Haskap is answering or a run is running. Runs
Haskap starts on its own (an entry's service, its scheduled jobs and setup
steps) are listed in their own **Background** group.

## Project context

**Project context**, in a project's **⋯** menu, lists facts taken from the
records of the runs started from the project's conversations, each with its
source and how sure it is: the task each run was given (its goal, what a
finished result shows, when to stop, its steps), how it ended, Haskap's checks
and the reviews by another model family, what each step made, the owner's
decisions with the reasons given, answers to a step's questions and notes to a
running step, and whether the result was approved or published. A later run of
the same conversation replaces the earlier run's task. Nothing is read from
outputs' contents, model requests or keys, and no model is asked.
**Share context between conversations** turns it off for the project;
**Correct**, **Exclude**, **Mark outdated** and **Remove** change one item, and
**Restore** undoes it. Haskap's conversations do not read it today: what
Haskap carries from run to run is its memory, in Settings, Memory.

## Deleting conversations and Trash

**Delete conversation** moves a conversation to Trash at once, with **Undo**.
Trash keeps it for 30 days; **Restore** puts it back. **Delete permanently**
(always confirmed) removes its messages and attached files; the records of its
runs are kept. A conversation with unfinished work (Haskap answering, or a run
still going) cannot be deleted. **Move inactive ones to Trash** (Never by
default, Settings, System, Conversations) moves conversations after a chosen
number of days without activity; pinned conversations and ones with unfinished
work are never moved.

## Execution

A run lives in the conversation it was started from. A strip at the top of the
conversation says where it is ("step 2 of 4"), the agent and model of that
step, how long it has taken and what it has spent of its limit, with **Pause**,
**Stop** or **Resume** as the run allows. The strip turns amber while the run
waits for the owner.

**Workflow**, **Deliverables** and **Activity** open from the strip beside the
chat: the live graph, what the run made, and what each step did, in order. Each
step that ends is a short line in the chat.

Each entry runs as its makers published it, at its pinned version, under the
same controls ([What every entry gets](entries.md#what-every-entry-gets)):

* the sandbox ([security.md](../reference/security.md#sandbox));
* model requests only through the run's connections, via Haskap's proxy;
* the run's spending limit
  ([billing-and-limits.md](../models/billing-and-limits.md#api-spending-limit));
* the risky-command check, always on for a run's steps;
* Haskap's checks of the result, and the owner's approval.

**When it waits.** A browser step stopped at a sign-in or a payment asks
**Allow** or **Decline** (**Watch its screen** shows what it sees). A run at its
spending limit offers **Raise to $X and go on**, **Another amount** or **Stop
here**. A plan at its usage limit offers to go on at its reset time or to
finish on another connection. An account a step needs offers **Connect**. A
step that failed says why, with **Fix it and try again**, **Show me what it
printed** and **Stop here**.

### Keys for runs

Some work needs a run's own code to call a service with your key: a data-collection script
calling an AI provider, or a site under test calling a payment service in test mode. Save such
keys once in **Settings > Machines & keys**, on the **Keys for runs** card, each with the name
its code reads it by (`OPENAI_API_KEY`), the address of its service (`api.openai.com`) and, in
your own words, what it is for ("deploys to Lambda, test account only"). **Edit** changes the
address or what it is for; leave **Key value** empty to keep the saved value. Haskap keeps them in one
file only your user can read (`run-keys.json` in Haskap's settings folder), hidden from every
run's sandbox, and scrubs their values from what the page shows: conversations, and a run's
Activity, Workflow, change and page. A step that prints a key (say, by showing `.env`) shows
`[redacted]` there. The files a run makes are kept as it made them, and a change holding a key
is never published (below).

A plan's Start lists the saved keys, none ticked. A run gets only the ones you tick:

* **In its working folder.** They are written as `NAME=value` lines to `.env` before its first
  step, kept out of Git through the folder's `.git/info/exclude`, and taken out when the run
  ends (a `.env` the folder had of its own is put back). The run's records keep only the
  keys' names. A step working in its own folder (a read-only saved agent's copy) gets no
  `.env`.
* **Their services' addresses.** Each step that works in the run's working copy may reach
  those addresses on port 443, through the same single way out as everything else it
  reaches, each connection recorded.
* **Never published.** A change that holds one of your keys' values fails Haskap's secrets
  check, which names the key and never shows its value, and the reviewer from another model
  family sees the key's name in its place. Before anything is pushed, the change is scanned
  for the values again.

Haskap's agents are told the saved keys' names, services and what each is for, never their
values, so a plan can name the key a step's code reads and keeps to what you said it is for.
What it is for is refused if it holds a key or password, since the agents read it. The steps' own agents can read `.env`, and so can send a
key to their model provider: use test or limited keys. A key for a model provider's address
(OpenAI, Anthropic, Gemini and the like) is allowed and marked **AI provider**: what the run's
code spends on it is billed to that key, outside Haskap's spending cap and records. Haskap's
own agents still reach models only through your connected models.

Keys are given only to runs on this computer: not to a run on a machine, a plan with a step
placed on a machine or run by a teammate's Haskap, or (for now) a run on macOS.

## Stopping, pausing and resuming

**Pause** and **Stop** are on the run's strip. **Resume** runs the step the run
stopped at again; the steps before it are kept. A run cut off when Haskap
stopped offers to run that step again. A run paused at a plan's usage limit is
described in
[Plan-limit pauses](../models/billing-and-limits.md#plan-limit-pauses).

## Review and approval

When a run that changed code finishes, Haskap's last card says whether
everything passed, what changed (the files, with lines added and removed), its
checks and its review. It offers **Approve**, **Ask for changes** and **See the
change**; its **⋯** holds **Reject** and **Explain this**. A run that changed
no code ends with **Look at what it made**.

* **Approve** keeps the change ([Publishing](#publishing)).
* **Ask for changes** opens a box under the card. The run takes the words as the
  next round, marked "Round 2" and so on, with the same checks, and the result
  needs approval again.
* **Reject** ends the run and keeps nothing. The run's record stays.
* **Explain this** explains the result with a small model on the run's
  connection, within its spending limit.

**Approval mode.** The chip by the send button chooses the mode for every run:

| Work rated | **Ask** (default) | **Checks pass** | **Full auto** |
|---|---|---|---|
| Low, Medium, High | asks | kept if checks pass | kept |
| Very high (posts, pays or cannot be undone) | asks | asks | asks |
| Pushing to GitHub | asks | asks | asks |

## Publishing

For a project on GitHub, **Approve** pushes the change to a new branch (named
`haskap/...`) and opens a pull request, unless **When you approve, open a pull
request** (Settings, Machines & keys) is off: then the change stays on a branch on this
computer, and a pull request can be opened later from Deliverables. Nothing is
pushed to the default branch, and nothing is force-pushed.

**Commit author.** The commit's author and committer are the connected GitHub
account: its name (or username) and its public GitHub email, or else its
noreply address (`ID+username@users.noreply.github.com`). Haskap never makes up
an email and does not read or change Git configuration. With no GitHub account
connected, Haskap makes no commit.

**Pull request text.** The description says what was asked, who did the work
(each catalog entry with its credit and pinned version), what Haskap's checks
found and what it cost. Haskap adds no "Generated by" line and no co-author
line.

### Merging

After the pull request opens, the same card follows it on GitHub: its checks
running, waiting for a review, ready to merge with **Merge**, or a failed check,
a requested change or a conflict. **Merge** is offered only when GitHub reports
the pull request ready. When GitHub does not show which checks or reviews its
rules require, the card says so before the merge.

### Feedback from GitHub

A failed check, a reviewer asking for changes or a conflict with the base shows
on the card with **Fix it** and **Show me**. **Fix it** runs a small next round
that pushes to the same pull request once the fix is approved. **Show me** opens
the check's log, the review or the pull request on GitHub. Problems with
publishing are in
[troubleshooting.md](../install/troubleshooting.md#runs-approval-and-publishing).
