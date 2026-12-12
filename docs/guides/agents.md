# Agents

An **agent** in Haskap is a model-backed participant in a conversation or a workflow step. There
are three kinds:

* **Haskap**, Haskap's own planner agent, which talks with you in the conversation, plans the
  task with catalog entries and makes the workflow that runs it
  ([entries.md](entries.md#haskaps-own-agents)).
* **Built-in guests**, which join a conversation when you @mention them: the Critic, the Red
  team, the Assumption auditor, the Reviewer, the Explainer and the Researcher.
* **Your own agents** ([Custom agents](#custom-agents)), made in a conversation with Haskap.

Every agent and every saved workflow is a card on **Agents and workflows** in the sidebar. Each
agent card has two buttons: **View agent** (its models) and **View details** (what it does and
what it can touch). A guest that searches the web (the Researcher) says on its card and in its
View agent which plans can search for it, which connected one does, or which of your keys a search
would bill ([research.md](research.md#paid-search)), in the Catalog's line for what a feature needs.
The **@** list says it under the agent too, when it cannot search now or its search bills a key, and
so does the chat as it joins. Every install size installs the entries the guests need
(`harness/haskap_agents/agent_entries.py`).

## Guests

A guest is a host agent given one skill from the catalog: the Critic runs Premortem's
premortem skill, the Red team and the Assumption auditor run Plan Critique's red-team-review
and assumption-audit, the Explainer runs Explain Simply's explain-simply
(`harness/haskap_agents/groupchat.py`). A guest comes in when you @mention it (or type
`/invite Critic`) or when Haskap invites it, and stays until it leaves: × on its chip,
"@critic you can go" or "everyone can go".

Guests advise only. Each turn is a new session that sees the task, its plan and the
alternatives, the facts Haskap verified about the project, who is on what in the chat, and your
message, never the whole conversation. Its tools read the catalog, claim a topic and give one
verdict card (agree, concerns or disagree). Haskap proposes any change to the plan as a card,
and you apply it. One speaker talks at a time, and your message stops a guest's reply still
being written.

### How an agent looks

Each agent has a **mark**: its first letter in a ring of its own color, beside its messages, on
its chip in **In this chat**, on its card in **Agents and workflows** and on its tile in a voice
call. The first eight agents get eight different named colors; agents past those are given hues
of their own around the color wheel, so no two of them share one however many you make. In its
**View agent**, under **How it looks in group chats**, you can pick another named color, or
**Custom** (the system's color picker, or a hex code such as `#7c3aed`). Every color is mixed with
the theme's ink, so it stays readable in light, dark and custom themes.

**Upload a picture** (a PNG, JPEG or WebP of at most 5 MB) puts it in the mark in place of the
letter; the color stays as its ring and its message's edge. Haskap keeps a 160-pixel square
copy, re-encoded, with nothing else from the file (no metadata), in your settings folder; it is
not sent to crew teammates or put in an agent's export. **Remove picture** brings the letter back.

## Agent profiles

An agent's **profile** is its ordered list of models (its roster). To change it:

1. Open **Agents and workflows**.
2. Select **View agent** on the agent's card.
3. Beside **Model**, select **Change**, or reorder, add and remove models in its list. The model
   menu is the same as the model picker under the message box. A model Haskap cannot use is
   dimmed, with the reason in its tooltip.

Haskap's model is the same choice as the model picker under the message box: changing one
changes the other. A built-in guest starts with a default list built from your connected plans
and local models (never a pay-per-use model); once you change it, **Use the default list**
puts it back.

### Backups

Without Spread models, an agent uses the first model of its list that is available; the later
ones are its backups. Haskap never replaces a saved choice: a model whose connection is later
disconnected, at a limit or withdrawn stays in the list and is skipped while it cannot be used.
Saving a profile authorizes no spending ([billing-and-limits.md](../models/billing-and-limits.md)).

### Spread models

Each agent has a **Spread models** pill on its View agent, beside its list. With it on, the
agent takes the first model of its list (then of the other connected plans and local models)
whose model family no other agent in the conversation uses now. The toolbar of Agents and
workflows has one **Spread models** button that sets every agent's pill at once, and says the
state in words ("On for all", "Off for all", "On for 3 of 7")
(`harness/haskap_agents/spread.py`).

### Recommended setup

**Apply recommended setup** (in the ▾ beside **New agent**) shows the whole recommended setup
as a preview first: each agent's primary model and backups after Apply, from your connected
plans (`harness/runtime/profile_defaults.py`). **Restore previous models** puts back the
profiles saved before the last Apply.

## Custom agents

A custom agent is an agent you make: a name, a purpose, instructions, the tools it may use, its
models and its limits. It runs in the same sandbox and under the same controls as every other
step. It has no runtime, billing or permissions of its own.

To make one:

1. On **Agents and workflows**, select **New agent**. A conversation with Haskap opens.
2. Describe the agent. Haskap asks what it needs, then proposes it: its name, description,
   purpose, instructions and tools. Ask for a change in the conversation, and it proposes it
   again.
3. Select **Save agent**. The agent gets a card on Agents and workflows.

**View agent** for an agent of yours has **Edit with Haskap**, **Duplicate**, **Export** and
**Delete**. **Edit with Haskap** opens a conversation with the agent loaded as saved; Haskap
proposes the changes (**Proposed changes**), and **Save agent** saves them as a new version.
**View details** shows what it does, its tools, the skills it carries, what it sees, its
limits, what it can touch, its instructions (editable there) and where it is used.
**Import** (in the ▾ beside **New agent**) reads an exported agent file.

Where a custom agent works:

* **In a conversation.** An agent of yours can be @mentioned like a guest; it answers in the
  conversation with its own instructions and limits.
* **In a workflow step.** A workflow can have a step that is your agent. The step runs it as a
  host agent's turn, with its purpose, instructions and skills given as the turn's notes, its
  tools narrowed to the ones it has, and its limits lowering the step's limits, never raising
  them (`harness/host/saved_agents.py`). The workflow pins the agent's version it was made
  with.

### Tools

Tools are chosen in groups (`harness/catalog/enforcement.py`, `CAPABILITIES_SELECTABLE`):

| Group | Tools |
|---|---|
| Read | Read files (on by default), Search code, Read git history |
| Change | Edit files |
| Run | Run commands, Run tests |
| Web | Web access (Haskap's web search and page reader) |
| Project | Project context (on by default), Run records |
| See | See images, Use the app in a browser |
| Documents | Read documents, Query data, Make charts |

A tool that needs another has it too (Edit files and Run commands need Read files).

What is enforced:

* **Tools decide.** The agent gets only the tools it has. Tools, permissions, paths and network
  come from code, never from its name or instructions.
* **Instructions grant nothing.** Haskap adds them after its own instructions, marked as the
  words of the person who made the agent.
* **Limits can only be lower.** An agent's limits can lower a step's time limit and requests,
  never raise them.
* **An import gains nothing.** An imported agent has no model, no Project context and no Web
  access, whatever its file lists.

Each custom agent is a file in Haskap's settings folder, `custom-agents/<id>.json` (mode 600).

### Deleting an agent

Every agent except Haskap can be deleted: your own agents and the built-in guests. Select
**Delete** in its View agent, or **Delete agent** in the **⋯** on its card. It moves to
**Trash** (Settings → System), with **Undo** for a few seconds. **Restore** brings it back;
**Delete permanently** removes it, and is refused while one of your workflows uses it. A
deleted built-in guest leaves the @ list and Haskap's invitations for you only.

## Web search

Web search has no per-agent setting: it is on for every agent whose tools can search, with no
search limit (`harness/runtime/search_settings.py`; see [Web research](research.md)).

## Attachments

A conversation message can carry files: up to 5 per message and 20 MB each, 200 pages, and
150,000 pasted characters per message (`harness/documents/attachments.py`). Haskap gets them as
reference material, never as instructions. A short PDF or text file (up to 20,000 characters)
is pasted into its message; anything else it reads with its read-only tools, `read_document`,
`query_data` and `inspect_archive`, each call a confined process that reads only copies of the
conversation's files. Word, OpenDocument and Excel files need the document readers, which
`./setup.sh` installs by default.
