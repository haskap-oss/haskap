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
work must do), **Stop if** (when to stop trying) and its assumptions. Haskap's
checks use them; the plan card shows the goal.

**Licences.** Before a plan uses an entry whose licence limits its use, such as
one free for non-commercial use only, Haskap asks whether the work is within
it. In a conversation on a project, **Yes, and remember for** the project keeps
that answer for the project's later conversations. The plan then says so on
one quiet line with **Forget**; after **Forget**, **Start run** waits and
Haskap asks again. A "No" answer is never remembered. See
[Free and non-free entries](entries.md#free-and-non-free-entries).

**The proposed plan.** When the task is ready, the conversation shows the
**Proposed plan**: the goal, the steps (each a catalog entry with its credit),
the **Workflow** with its graph, and one line on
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
was proposed. A version is shown once the turn that proposed it is over, also one
that was stopped or failed; until then Haskap's line says it is writing the plan.
When a new one comes, the card before it collapses to one line
(its title, how many steps it has, and its version) and the new one opens below.
The card's header opens or collapses any of them. Only the newest has **Start
run**; an earlier one is the same card, to read, with its own graph. A version a
run was started from stays above that run. A conversation keeps its last 20
earlier versions.

**Workspace.** **Workspace**, in the bar at the top of a conversation with
Haskap, opens one panel beside the chat: **Activity**, what the owner, Haskap and
its guests did, where **Commands** shows only what was run and what it printed;
**Changes**, what Haskap changed in its own notes; and **Haskap's notes**, the files it keeps for itself
(never part of the project). Once Haskap has proposed a plan, **Plan** comes first:
the graph of its workflow as it is now, then the plan's versions, newest first, each with when it was proposed, the steps it added,
changed or left out, and **Open in chat**, which opens its card
(`harness/haskap_agents/plan_versions.py`). When a run starts, that is **Workflow**, the
earlier proposals at its end. The panel is there from the start, says
"working" while a turn runs and then how many files there are. Once a run is
started it says how the run is doing as well ([Execution](#execution)). Where there is
more of the conversation above or below, its edge fades out softly under that bar
or over the message box.

**Guests.** Typing @ and an agent's name brings that agent into the
conversation: Haskap's guests (the Critic, the Reviewer
and others) and the owner's saved agents. There is no limit on how many; past four, the chat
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

* **Make one.** On **Agents & workflows**, the **Workflows** tab, **New
  workflow** opens a conversation with Haskap. Haskap shows the workflow with its
  graph and **Each time, it asks for**; **Save workflow** keeps it. The owner can
  also ask for a reusable workflow in any conversation.
* **From a plan.** **Save as workflow** on a **Proposed plan** keeps that plan's
  workflow. The questions Haskap asked become what it asks for each time. Asking
  Haskap in the conversation to save it shows a card that does the same.
  A step that uses a [custom entry](custom_entries.md) shows as missing while the
  [Experiments](experiments.md) are off, and the workflow does not start without it.
* **The Workflows tab** lists only saved and imported workflows. **View graph**
  opens a workflow's graph; **View workflow** lists its steps, Haskap's checks
  and what it delivers. **Rename** and **Delete** are there too; a deleted
  workflow moves to Trash.
* **Use one.** The owner asks Haskap in a conversation, for example "Use Build
  and scan until clean on my login bug". Haskap fills the inputs, asks for any
  that are missing and shows a **Proposed plan** marked **From your workflow**.
  It runs like any plan.

### Before merging

**Run before merging…**, in the **⋯** on a workflow's card, has the workflow run on
every pull request of a GitHub project before Haskap merges it. The owner can also
ask Haskap for it in a conversation of that project. One workflow can be chosen for
each project.

* **When it runs.** Once GitHub's checks have passed, not on every push. It starts
  from the pull request's newest commit and is told which files changed; when it ran
  on the pull request before, only what changed since. A newer push ends a round begun
  on an older commit.
* **What it makes** goes to the same pull request after the owner approves the round.
  The project's own files stay the source: a workflow that translates Python to Rust
  writes the Rust beside it. A round that finds nothing to change lets the merge go on.
* **What it makes is checked** as any change is. Its tests go in test files of their
  own (for Rust, the crate's `tests/` folder), and dependency lockfiles such as
  `Cargo.lock` stay out; Haskap tells each step so. Haskap runs the project's own test
  command, and [the tests of Rust code](#rust-beside-a-project) that command does not run.
  A package it adds or updates is [looked up first](#packages-a-change-adds).
* **Files it may not change.** What the run that made the pull request may not change, the
  workflow may not change either, together with what the owner writes in this box. On a pull
  request the owner pushed, the box counts; where it never was filled in, the owner's last list
  for the project does ([what such a list holds](entries.md#workflows-on-the-langgraph-host)).
* **The merge waits.** Haskap's **Merge**, and a standing "merge it when it's green",
  wait until the workflow finished on the newest commit. When it fails or cannot
  start, the card says why, with **Run it again** and **Skip it this time**. The merge
  button on GitHub itself does not wait.
* **Pull requests the owner pushes themselves** are included while **Also on pull
  requests I push myself** is ticked: open ones that are not drafts, by the connected
  account, on a branch of the same repository. Haskap looks for them every two minutes
  while it is running, and gives GitHub time to list a new commit's checks. A commit the
  owner pushes while a round is under way ends that round, and nothing of theirs is
  overwritten; the workflow runs again on the new commit once its checks pass. Closing or
  merging the pull request ends the round too. A round goes on the model, machine and
  spending limit of the owner's last run on that project, or on the model of their last
  conversation when there is none.
* **Where those stand.** The workflow's card on the **Workflows** tab lists the ones it is
  working on, failed on or could not start on, with **Run it again**, **Confirm and run it**
  and **Skip it this time**. One it could not start on is also in the notifications. The
  owner merges these on GitHub, which does not wait; once a round has pushed what it made,
  its card offers Haskap's own **Merge** as well, after the checks on that pass.
* **Haskap knows about it**, so its plans leave out steps this workflow does anyway.

### At set times

**Run at set times…**, in the **⋯** on a workflow's card, has the workflow run by itself. The
owner can also ask in a conversation ("run this every weekday at 8"): Haskap shows the schedule
on a card, and **Schedule it** keeps it. In Full auto Haskap sets it itself and says so, unless an
entry of the workflow needs the owner's own confirmation: the card then waits for them.

* **When.** Every day, on chosen days of the week, every month, every few hours or minutes,
  once on a date, or by a cron line. Times are in the computer's time zone and stay right when
  the clocks change; a schedule of every few hours counts the hours that passed. In a month
  without the chosen day it runs on the last day.
* **What it runs on.** Each schedule has its own inputs, project, model, **Spread models** (off
  unless ticked), spending limit for each run and keys for runs. It always runs on the model
  chosen for it. A workflow can have any number of schedules.
* **Files it may not change** begins with the owner's last list for the project and is then the
  schedule's own; an emptied box protects nothing. A schedule that never was given one (made
  before there was this box, or set by Haskap in a conversation) follows the owner's last list for
  the project, as it is at each run.
* **A run is a run like any other**, with its page, **Stop**, result and the approval mode in
  force. What needs the owner waits for them and is in the notifications. A run may find
  nothing to do and end without a change. The latest one is in the sidebar's **Background**
  group.
* **The list of schedules** opens from the line on the card. It shows each one's next time and
  last times, with **Run now**, **Pause**, **Change** and **Delete** (with **Undo**). Deleting
  the workflow keeps its schedules, which do not run until it is restored.
* **Haskap has to be running.** In a browser, Haskap goes on after the page is closed; on Linux
  it also goes on after the desktop app's window is. The Mac and Windows apps end it with
  their window unless **Keep running in the tray when the window is closed** is on. **Start
  Haskap when I log in** (**Settings > Notifications**, off by default) starts it again after
  the computer restarts ([desktop app](../install/desktop-app.md#start-at-login)). When Haskap
  was not running, or the computer was off or asleep, a missed time runs once when it is back,
  however many were missed, and Haskap says so. **Run a missed time once when Haskap is back**
  turns that off.
* **Never two at once.** A time that comes while the schedule's last run is still going, or
  waits for the owner, is skipped, and the list says so.
* **When it cannot run**, because the workflow, the project's folder, an entry or the model's
  sign-in is not there, it says what to fix, on the card and in the notifications, and tries
  again at its next time. It notifies again only when the reason changes.
* **What an entry has the owner confirm** is confirmed once for the schedule: saving it on the
  form, or **Schedule it** on the card, confirms the words shown there, and its runs then start
  by themselves. When the schedule, the workflow's steps or an entry's words change, the
  schedule waits and asks again, on the card and in the notifications; **Confirm it** confirms
  it for all its runs. Only the owner's own press does, also in Full auto. Each run's record
  keeps what was confirmed and when.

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
steps, and workflows that run at set times) are listed in their own **Background** group.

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
(always confirmed) removes its messages and attached files, and what Haskap could
search or had summed up of it; the records of its runs are kept. A conversation with unfinished work (Haskap answering, or a run
still going) cannot be deleted. **Move inactive ones to Trash** (Never by
default, Settings, System, Conversations) moves conversations after a chosen
number of days without activity; pinned conversations and ones with unfinished
work are never moved.

## Execution

A run lives in the conversation it was started from. The **Workspace** button at
the top of the conversation says how it is doing and what it has spent of its
limit: "Workspace · Running 2 of 4 · $1.84 of $5.00", with **Stop** beside it,
"Needs you" in amber while it waits for the owner, "Paused", "Run failed" or
"Run done". It opens the panel beside the chat, with four tabs:

* **Workflow**: how long the run has taken and what it has spent of its limit,
  with **Pause**, **Stop** or **Resume** as the run allows; why it failed, with
  what can be done; and its steps as a live graph. **Text** lists them instead (the
  choice, **Graph** or **Text**, is the same on every plan and run, and the browser
  keeps it): each with a short name that says what it is
  for, who does it, its state, its model, its time, what it is doing now and what it
  made; press one to read its instructions whole. Haskap's checks and your decision
  are said in a line after the steps, and become steps once they are reached. Steps
  that run at the same time, and the team an agent leads, are indented under a heading
  that says so.
* **Deliverables**: what the run made, read from the first step to the last. Each
  step that made something is a section: what it was for, who did it, what it says
  it made, then the thing itself on the page: the report, the pictures, the video or
  3D model, the files a code change touched. Press one to open it whole; each has
  **Download**. Where a step built a web page, the page itself is there, running, as
  that step left it: press it to use it, as on a computer or a phone, or open it in
  your browser (see below). The steps still to come, or that made nothing, follow by name. With
  more than eight there is a search. Last, folded, are **Haskap's notes**, the files
  it keeps for itself.
* **Activity**: everything that happened, oldest first as the chat reads, from the
  owner's first message through the run. Each turn and each step is one line
  that opens to show everything in it. It filters to commands, searches, model
  requests and problems, and has a search. **Commands** shows what each step ran,
  and what Haskap refused, with why; and the commands run in the chat, with what they
  printed. A run's commands are recorded without their output.
* **Changes**: what changed in the code so far, file by file, with the step that
  changed each; then what Haskap changed in its own notes.

Nothing long opens by itself. A change of more than three files starts as the list
of its files, with a search once there are more than eight; with many deliverables or
commands, only the latest are open. Press a heading to open or fold it, or use **Expand all** and
**Collapse all**; what you open or fold stays so while the run goes on. Drag the
panel's edge to make it wider or narrower (or focus it and use the arrow keys);
double-click the edge to reset it. While you arrange the page (hold a part of it, or
press Ctrl+Shift+Space), drag the **Workspace** button or the agents' button to the
other side of the top bar, or use the arrow keys: what each opens then opens on that
side. This browser remembers it.

**The page a step built.** When a step ends, Haskap looks in the run's copy of the
project for a page a browser can open: a build's folder (`dist`, `build`, `out` and
the like) or a plain site's `index.html`. If the step changed it, a copy is kept with
the run. Haskap builds nothing for it, so a project whose agent did not build it shows
its files alone, and a site that needs a server or a database of its own may show only
in part. The page runs in your browser on an address of its own on this computer, sealed
off: it can load its own files and nothing else, so fonts and pictures it takes from the
internet are missing, and it can reach neither the internet nor Haskap. It is shown on the
computer Haskap runs on, not through remote access.

Each step that ends is a short line in the chat.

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

### Routes, and how long it takes

Parts of a plan that do not wait for each other run as **routes**, at the same time, each on a copy
of the project of its own; Haskap then brings what they made together (`harness/host/routes.py`).
The plan card names each route, and the graph draws them over each other, the line parting before them
and meeting again after. Up to eight run side by side, and a route can hold routes of its own.

**The graph** reads from left to right and goes on in the next row (`harness/ui/page/graph.js`). Its
cards say only the name of each step. A card and the lines to it have the colour of what the step is part of: one step after
another, work at the same time (one colour, whoever leads it), an agent that leads others, and steps that repeat, with a line back
from the last to the first. No entry has a colour of its own. A team inside a team is one card on a pile until you open it. Beside the drawing, or under it where the
place is narrow, are a small map, what each colour means, what Haskap did, and every step with who does it
and how long it takes; **Hide side panel** puts all of it away. An arrow on a step's card opens the step's own steps in
place, in the same colours. A line on the way to a step that has not started shows a small plus when you point at it or reach it with
Tab, with only what can be done there: **Add a step here** in a plan, or in a run **Leave a note for
the next step** and **Stop here and ask me**. When Haskap did something between two steps, such as
passing a note on or sending work back, its mark stands on that line; a line with no mark means
that it did nothing there.

In a run, a card that is at work, waits for you, has failed or is blocked has the colour of that state instead, beside its mark; a finished one has
a check mark. The
next step of a route that waits for room on its machine, or for what another route leaves of the spending limit,
says **Queued**, and its details say why. A card at work says how long it has worked and what it is doing now.
Press a card, or its step beside the drawing, for its details; they open in the side panel, so no card is covered.

The colours come from your theme. Every built-in theme has a set of its own, light and dark, that reads on its
background and that people with red-green colour blindness can tell apart. A theme you create, in **Settings >
Appearance**, has a page for them, **Graphs**: a colour for each way steps run (one after another, at the same time, an agent
that leads others, repeating) and for each state (working, finished, needs you, failed), with a graph beside
it that shows each change. **Pick these for me** lets Haskap choose them; a theme Haskap makes from your description
comes with all of them. **Change colors**, beside any graph, opens that page for the theme you use: a theme of
your own is changed, and of a built-in one a copy is made.

Each step on the plan card says about how long it should take, and below the steps the plan says how
long the whole should: routes at the same time take as long as the longest of them. A running plan
says about how long is left. These come from Haskap's own estimate of each step, corrected by how
long your earlier steps really took against what was expected of them, once there are three of the
same entry (or six of any); hold the pointer on a time to see which. A step Haskap gave no estimate
says what that entry usually takes, from your runs or from Haskap's tests of it
(`harness/host/step_time.py`).

**Each route can have a machine of its own.** Once you have [added a machine](machines.md), the first
step of each route, and every other step, says where it runs, and you can choose another machine
there; one it does not fit on says why. When this PC has too little memory for every route at once,
Haskap puts the routes that do not fit on the machine with the most room and says so. A place you
chose is kept when the plan changes. Steps that share a machine without room for all of them take
turns (`harness/machines/beside.py`).

**One route can wait while the others work.** When a step of a route needs your decision, its question
is asked at once on the run's page, and only that route waits for the answer. The same goes for a
change Haskap would make to a route: it looks at every step of a route as the step ends, and changes
that route's plan, or asks you to, without stopping the others.

**Each route has its share of the spending limit.** What is left when the routes start is divided
equally between them, so one cannot use up what the others need. What a route leaves when it ends goes
to those still at work. A route that has used its share waits for that, and the run pauses for you only
when nothing is left to wait for. Calls that cost nothing, on a subscription or a model on this computer,
are not held to a share (`harness/record/budget.py`).

**The project's tests run on what the routes made together.** Two routes can each be right and still
break each other. When two or more changed files, Haskap runs the project's own tests on their work
together. If they fail, it finds the route since which they do and has an agent put it right once. If
they still fail, the run goes on, and says so; the checks at the end judge the result as always.

**A long step is split.** When a step should take 30 minutes or more, Haskap splits it into routes
before it shows you the plan. One that cannot be split says why on its line. A step of a workflow
you saved is left as you made it.

### Two agents on one hard step

A step can be tried by **two agents at the same time**, and Haskap's checks help pick the winner
(`harness/host/race.py`). Ask for it in the chat ("have two agents try the login fix"), or let Haskap
propose it for a step that is really hard. The plan card says who the two are and that the step costs
about twice as much. To turn it off, tell Haskap to use one agent for that step.

* **Who tries it.** The step's own agent, and by default the same agent on a model of another family
  that Haskap picks from those you have connected. You can name another catalog project, one of your own
  agents, or a model.
* **The same start.** Each works on a copy of the project of its own, made from the same point, and sees
  nothing of the other. A note you give the step reaches both.
* **How the winner is picked.** An attempt that did not finish loses. Then Haskap runs the step's checks
  and the project's own tests on each: one that fails never beats one that passes. When both pass and
  their changes differ, a reviewer of another model family compares them. It is not told who made which,
  and it gives its reasons. If no model can compare them, the step's own agent's work goes on.
* **Who decides.** In **Ask** you see both, with what the checks said and which one Haskap would take,
  and you pick. In **Checks pass** you are asked only when the better one did not pass its checks. In
  **Full auto** Haskap picks and says why.
* **The other one is kept.** The run's page and its graph show both attempts inside the step. **See what
  it changed** opens the change, and **Take this one instead** goes on with it in a new attempt: neither
  agent tries again, and the steps after it are done again. The run as it was stays.
* **In the graph** it is one step, its card saying that two agents try it, with the two attempts beside
  it, as work at the same time. Once one is picked, the card says whose work went on; the other is quiet and marked **Kept, not used**.
* **If one fails**, the other's work goes on. If both fail, the step has failed, with both reasons.
* **What it costs.** Both attempts count against the run's spending limit. A limit you set on the step
  itself is split in half, one half for each. An attempt already done is not run again when you stop
  and continue the run.

It works inside a route, on another machine, for an agent that leads a team (each attempt then leads a
team of its own), and in saved workflows and their schedules, which keep the choice. What either agent asks
you to confirm is confirmed once for the schedule, as for any step. A step that acts outside the project,
such as one that sends or publishes something, is better done once: both agents would do it. A step that is
a check cannot be raced, since it makes nothing to pick from.

### An agent leads a team

A step's agent can **lead a team**: Claude Code, Codex, OpenCode, Gemini CLI, Copilot CLI, Qwen Code,
Kimi CLI, Roo, or one of your own agents that may edit files. It works in the project itself, and
while it works it starts the steps on its team, each a catalog project run as it always is. It tells
them what to do, waits for them, looks at what they made, brings their changes in, or starts them
again with what to do differently (`harness/host/lead.py`). Ask for it in the chat ("have Claude Code
run these"), or let Haskap choose it when who has to do what only shows as the work goes. When the
parts are known from the start, routes cost less, because nobody has to lead them.

The plan card says who leads whom, and the graph draws the leader in a colour of its own, with its members beside it. A
member works on a copy of the project as its leader's is when it starts it; what the leader does not
bring in is left out. Where both changed the same place, the leader settles it. A team has up to eight
members, and a leader starts them at most 24 times.

Haskap stays above it. It runs every member with the same sandbox, checks and spending limit as any
other step, all within the run's one limit. It looks at what each member made as it ends, and can leave
the leader a note while it works. A member's question to you is asked on the run's page, and pausing or
stopping the run holds the whole team. The leader works on this computer; each member can have a
machine of its own.

### Haskap drives the run

A plan is a good first guess. While it runs, Haskap looks at what came of each step before the next
one starts, and judges it by the goal, **Done when** and **Stop if**. Then it does one of these:

* lets the run go on, which is the usual answer; the chat shows a quiet line saying what it saw;
* leaves the next step a note with something that step would not see by itself;
* changes what is left of the plan: does a step again with what to do differently, adds one, leaves
  one out, splits a long one into routes, or changes what a later one does or the model it runs on;
* stops, when a **Stop if** is met or the goal cannot be reached.

Your approval mode decides how much it does alone. In **Full auto** it makes the change itself, says
so in the chat, and the run goes on. In **Ask** and **Checks pass** the run pauses and a card in the
chat asks you: **Change it** or **Keep the plan**. A step that can act in the real world (rated
very high risk), or that asks you to confirm its use, is asked about in every mode. So is anything
that would need something from you: Haskap adds only steps whose entry is installed and connected.

What never changes: the goal, Haskap's checks at the end and your decision, and a step that has run.
Every plan the run had is kept in its folder (`host/workflow-v1.json` and on).

Haskap may change a run's plan five times. In Full auto it raises that number itself when it needs
to and says so; it also raises the run's spending limit when it finds the rest worth it. In the other
modes both wait for you. One step is done at most three times, and your daily spending cap for keys
holds in every mode.

It also looks in on a step that has given no sign of life for ten minutes, and on one that has made 60
model requests, or run 60 commands, without ending (and again at 120, 240 and on), which may be going round in circles.
A step that takes more than twice as long as expected, and at least ten minutes longer, gets one look too. It
lets it work on, gives it a note, or tells you; in Full auto it then holds the step where it is until
you let it go on. If Haskap's window is
closed, or a look fails, the run is never held: it goes on as planned. Each look is one short session
on the conversation's model (`harness/haskap_agents/driving.py`). On the plan card, a step marked
**May change** is one that depends on what the earlier ones find.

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
What it is for is refused if it holds a key or password, since the agents read it. Haskap takes a
key's value out of every text it gives a model itself: the task and what one step hands to the next,
what a reviewer reads, and what the model that drives the run is told. Where an agent of Haskap's
reads one of its own files, it sees `[redacted secret]` there, and cannot write that over the key. A
value you have since removed stays known until Haskap is closed. The steps' own agents can read
`.env`, and so can send a key to their model provider, and an agent that wants to hide a key from
Haskap can, by writing it in pieces or backwards: use test or limited keys. A key for a model provider's address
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

### Going back to a step

When a run is not at work (it finished, failed, was stopped or paused, or waits for you), each step it
finished offers **Go back to here**: in **Steps** (press the step to open it) and in the graph's step
details. It says what is kept and what is done again, and takes two things you may leave empty: what to
do differently ("use SQLite instead") and another model for that step. **Start from here** starts it.

It starts a new attempt, a run of its own, and changes nothing in the one you went back in: that run,
its result, its branch and a decision it still waits for stay as they were. Each names the other in its
Workflow panel, and in a conversation the new attempt is the next round. The project is exactly as it
was when the step began, uncommitted and ignored files too, and nothing done before that step is run or
paid for again.

| The step | What happens |
| --- | --- |
| In a route that ran beside others | Only that route goes back. The others stay as they ended; one that failed or was not done goes on from where it was |
| The routes themselves | All of them are done again |
| In a team led by an agent | What the team did before that step is kept. The leader starts its turn again, told where its team stands |
| The agent that leads a team | The whole team works again |
| Ran more than once | You choose which time |
| On another machine | It runs there again; when that machine cannot be reached, the attempt waits and you can choose another |
| Before Haskap changed the plan | The attempt follows the plan as it was at that step. It never moves to a newer version of your plan |

**Spending.** The attempt keeps the run's limit. What was spent before the step counts against it, and
what was spent after it does not.

**Pull requests.** Haskap never rewrites a branch it pushed. An open pull request stays as it is and the
attempt opens one of its own; so it does when the first one was merged, and the two may then conflict.
A round that fixes a pull request is different: what the attempt changes goes to that same pull request,
as one more commit when the round had pushed already.

**When it cannot.** To go back, Haskap keeps the project's changed files as each step begins, each
version of a file once, in the run's folder; deleting the run deletes them. A run from before
Haskap did this, or one whose disk was full, has nothing to go back to, and says so. A large ignored
folder, such as `node_modules`, is not copied: when it has changed since, it starts empty and the page names it.

From a terminal: `harness host back <run id> --step ID [--visit N] [--note TEXT] [--model route/model]`.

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

**Approval mode.** The chip by the send button chooses the mode for every run. The same mode decides
what the agents in your chats do on their own ([Who joins and who speaks](agents.md#who-joins-and-who-speaks)):

| Work rated | **Ask** (default) | **Checks pass** | **Full auto** |
|---|---|---|---|
| Low, Medium, High | asks | kept if checks pass | kept |
| Very high (posts, pays or cannot be undone) | asks | asks | asks |
| Pushing to GitHub | asks | asks | asks |

### Rust beside a project

A project's test command, such as `pytest`, does not run Rust kept beside the project. When a change
touches the code of a Rust crate, Haskap also runs that crate's own tests (`cargo test`), in the
same sandbox and with the same time limit. Both have to pass, and each part of the change is held to
its own tests: with the change to the Rust taken out, a Rust test has to fail, and with the change to
the project taken out, one of the project's has to. A new crate has nothing to take out; its tests
have to run and pass. The result names both, for example "The project's tests and the Rust tests
passed."

* **Only crates the change touches** are built. Rust elsewhere in the repository, or kept as test
  data, decides nothing. When the project's own command already runs Rust (`cargo test`,
  `maturin develop && pytest`), that command stays the only one. When it is a script or `make`
  whose files name such a tool, it decides first, and the crate's tests are run where it shows no
  test that catches the change.
* **The Rust is Haskap's own**, the pinned one that Rust Anything installs, never one on your
  computer. Without it the check does not pass, and says to install Rust Anything.
* **Crates it needs** are fetched from crates.io first, each checked by its hash. The build and the
  tests then run without a network. One that cannot be fetched is named, and the check does not pass.
* **Settings in the change are not used**: a `.cargo/config.toml`, a test runner of the crate's own
  (`harness = false`) and ignored tests count for nothing, and each test file in a crate's `tests/`
  folder that the change adds or edits needs a test that ran and passed.

### Packages a change adds

When a change adds or updates a package in one of its dependency files, Haskap checks that package
before you are asked to approve the change. It asks the package's public registry which release would
be installed, then runs two catalog entries on that release:
[OSV-Scanner](entries.md) for known vulnerabilities and [GuardDog](entries.md) for malware. One
that is not installed yet is installed first. No model is asked.

| What it finds | The change |
| --- | --- |
| The public registry has it, and no known problem | passes, with what was looked up |
| The registry has no such package or release, or withdrew it | fails: the name may be made up |
| Known malware, a package GuardDog rates high risk, or a known vulnerability above low or not rated | fails, naming the release that fixes it where there is one |
| The package first appeared less than 14 days ago | fails: too new for others to have looked at it |
| It comes from Git, a web address or a registry of your own, or a registry or scanner did not finish | is held: Haskap could not tell |

**You decide about what is held.** The run stops and asks you: **Allow it** lets that package through
for this run, and **Leave it out** fails the check. When a step of the workflow can fix a package that
failed, it does that first, and you are asked only if that did not help. Known malware cannot be
allowed.

It covers Python, JavaScript, Rust, Go, Ruby and Gradle projects. It looks at the packages the change
names, not at the ones those bring with them. A `pom.xml` is held. GuardDog does not read Maven
packages and does not run on every computer; the check says so when it was left out.

## Publishing

For a project on GitHub, **Approve** pushes the change to a new branch (named
`haskap/...`) and opens a pull request, unless **When you approve, open a pull
request** (Settings, Machines & keys) is off: then the change stays on a branch on this
computer, and a pull request can be opened later from Deliverables. Nothing is
pushed to the default branch, and nothing is force-pushed.

**Commit author.** The author and committer of a commit pushed to GitHub are the
connected GitHub account: its name (or username) and its public GitHub email, or
else its noreply address (`ID+username@users.noreply.github.com`). Haskap never
makes up an email for it and does not read Git configuration. With no GitHub account
connected, nothing is pushed.

The commit on the branch in your own repository, and the first commit of a project
Haskap creates for you, are yours too: by the connected GitHub account (remembered,
so approving works offline), else by the name and email in your Git configuration,
else by the name of your account on this computer. The commits a step made itself are
kept, each with its files, its merges, its author date and its message, less any line that
names an AI, Haskap or a co-author; what the step left uncommitted is one last commit. A
change with no commits of its own is one commit on the state the run started from. A
commit's message is about the change. Haskap never writes a name to your Git configuration.

Every one of these commits is read for passwords and keys, its message too, not the finished
change alone: a key that one commit adds and a later one takes away would still be in the
branch's history. Such a change does not pass its checks, and Haskap says which file and
commit it is, never the key. Commits that were in your repository before are not looked at.

An entry whose own Git pushes with your account commits as you too: Qwen Code, Hermes
Agent, gstack, Claude Skills, Sentry Skills, Trail of Bits Skills and Matt Pocock Skills. A
name you set in Qwen Code's own settings (`env`) wins.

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
