# Agents

An **agent** in Haskap is a model-backed participant in a conversation or a workflow step. There
are three kinds:

* **Haskap**, Haskap's own planner agent, which talks with you in the conversation, plans the
  task with catalog entries and makes the workflow that runs it
  ([entries.md](entries.md#haskaps-own-agents)).
* **Built-in guests**, which join a conversation when you @mention them: the Critic, the Red
  team, the Assumption auditor, the Novelty analyst and the Reviewer.
* **Your own agents** ([Custom agents](#custom-agents)), made in a conversation with Haskap.

Every agent and every saved workflow is a card on **Agents & workflows** in the sidebar. Each
agent card has two buttons: **View agent** (its models) and **View details** (what it does and
what it can touch). When the
agents' web searches bill a key ([research.md](research.md#paid-search)), the chat says so once, as
the first agent joins. Every install size installs the entries the guests need
(`harness/haskap_agents/agent_entries.py`).

## Guests

A guest is a host agent given one skill from the catalog: the Critic runs Premortem's
premortem skill, the Red team and the Assumption auditor run PM Claude Skills' red-team-review
and assumption-audit, the Reviewer runs Scientific Skills' scientific-critical-thinking
(`harness/haskap_agents/groupchat.py`). The Novelty analyst runs Scientific Skills' paper-lookup
to find the closest published work, with a short role of Haskap's own
(`harness/haskap_agents/skills/guests/novelty.md`): what the work adds to that, whether it clears
the bar it is aimed at, and the strongest case against it. A guest comes in when you @mention it
(or type `/invite Critic`) or when Haskap invites it, and stays until it leaves: **Remove** beside it
under **In this chat**, "@critic you can go" or "everyone can go". Haskap invites a guest by itself only in Full auto;
in the other approval modes it suggests one in the chat, with its reason and **Invite**, and the
guest comes only if you choose it.

Guests advise only. Each turn is a new session that sees the task, its plan and the
alternatives, the facts Haskap verified about the project, who else is in the chat with each
one's area (what it does, such as the Critic's failure modes; never a topic claimed in the chat),
and your message, never the whole conversation. Its tools read the catalog and give one verdict
card (agree, concerns or disagree). Haskap proposes any change to the plan as a card, and you
apply it. Agents you name together answer at once, and your message stops a guest's reply still
being written.

`@all` asks every agent in the chat, built-in guests and your own, as if you had @mentioned each
one: the same turns, limits, **Stop** and records, and one answer each even when you name some of
them too. It comes first in the **@** list once another agent is in the chat.

* It invites no one. With no other agent in the chat (or in a new chat's first message), Haskap
  answers as usual and a line under your message says no one else is here yet. Agents you name in
  the same message join and answer.
* Haskap takes the turn it takes after any @mentions: it replies to the points of the guests that
  gave a verdict, not to your own agents' answers.
* It is yours to say. An agent or Haskap writing `@all` asks no one, nor does an `@all` in the
  output of a run quoted in **Fix it and try again**. "@all you can go" lets every agent go.
* The word is the same in every language and is no agent's handle: an agent you named All answers
  to `@all-agent`.

### Who joins and who speaks

Your [approval mode](workflows.md) decides what the agents in chats do without being asked; the
same mode covers every chat and run, and its menu by the send button says so
(`harness/haskap_agents/acting.py`). The mode in force when something happens counts.

| Mode | An agent in the chat with something to add | An agent not in the chat whose area comes up | Haskap, after the agents' points |
|---|---|---|---|
| **Ask** | "Critic has something to add": **Let it speak** or **Not now** | "Critic would like to join": **Let it in** or **Not now** | Asks: **Let Haskap reply** or **Not now** |
| **Checks pass** | Speaks | Joins, with a line that says so | Asks |
| **Full auto** | Speaks, and the agents talk to each other | Joins, with a line that says so | Replies, and revises the plan |

An agent you @mention always answers.

In **Full auto** the agents talk things over: after the first answers, each one that has
not read the others' newest replies gets a turn with the round so far (the latest messages in
full, earlier ones in short) and replies only when it has something to add from its area, until
no one does. When more than three have something new to read, the turn goes to the ones the
latest replies most concern; the rest have heard it and speak when it is their area or when
someone @mentions them, so a large group costs about what a small one does. After twelve of
their replies the chat asks whether they go on.

### Open to join

**In this chat**, the button at the top of every conversation, lists Haskap and each agent there
with its model, and says who else may come in (`harness/haskap_agents/places.py`):

* A chat has 4 **places** for agents besides Haskap and starts **Open to join**. Change the places
  with − and +, or turn **Open to join** off, in that chat. Settings, System, Conversations sets
  how many a new chat starts with; chats already started keep theirs.
* While it is open and a place is free, a guest or an agent of yours that is not there joins, or
  is offered in Ask mode, when the talk clearly reaches its area. At most one comes for a message,
  and none for a message in which you @mention agents yourself. **Not now** on its card means it is
  not offered again for that matter, and after a second **Not now** never again in that chat.
* Choosing it calls no model: its area is matched by the search model on your computer, or by its
  words when that is not installed.
* An agent you @mention or `/invite` always comes in, even when the chat is full or closed; the
  count then reads, for example, 5 of 4 places.
* In **Full auto** Haskap may open or close the chat and change its places, up to the most you
  allow in Settings (8), and a line says each change. Once you have set them in a chat, it leaves
  them alone.

In a chat shared with a [crew](crews.md) only the host's Haskap decides who joins.

### How hard they think

The agents in a chat follow the effort you choose for Haskap in its chat box. On **Default**, each
keeps what its kind of work calls for: high on Claude models and medium on ChatGPT models for
critique and review, medium for your own agents' answers (`harness/haskap_agents/effort.py`). It
is sent where the agent's connection takes an effort setting (Claude Code, Codex, the Copilot
CLI); a level the agent's model does not take is sent as the nearest lower one it does, and Kimi
Code and the GLM Coding Plan use their own default. A run's steps are not changed by it: each
step's tool uses its own settings, as it does without Haskap.

### @ names

An agent's **@ name** is what you type to call it: `@critic`, or an agent's name in lower case
with dashes, such as `@security-reviewer` (`harness/haskap_agents/handles.py`). The **@** list
shows it beside each name, and finds an agent by either.

* To change it, select **Change** beside it in **View agent**; an empty name goes back to the
  agent's own. Haskap has none to change.
* It is one word of letters of any language, digits, dashes and underscores, up to 60
  characters; capitals make no difference. No two agents share one, and `all`, `haskap` and
  `you` are taken.
* The full name, `@Security Reviewer`, works whatever the @ name is.
* Two agents of yours whose names give the same @ name do not share it: the later one gets a
  number, such as `@tester-2`. An exported agent keeps its @ name; if it is taken where you import
  or duplicate it, the copy gets its own.

### A chat of its own for another goal

A chat holds one goal, however long it gets. When you bring up another one that shares nothing
with it, Haskap suggests a new chat: a card with its reason and, under **What it starts with**,
everything the new chat would be given.

* **You decide, in every approval mode.** Even in Full auto the new chat starts only when you
  choose **Start the new chat**. **Keep it in this chat** has Haskap go on with it where it is, and
  it does not suggest that chat again.
* **What goes along**: Haskap's brief of what matters there, the decisions and attached files the
  new goal needs, and every standing request. It uses the same model, effort and project. The two
  chats link to each other, and Haskap can search the first one for a detail.
* **Parts of one goal stay together.** They run as routes of the same plan, or a large one goes to
  an entry that leads its own work, such as Claude Code.

### Helpers

Haskap and every agent in the chat can ask **helpers**: up to four at once, each looking at one
question from its own point of view (an accessibility specialist, a first-time user, a skeptic of
the evidence), at most twice in a reply. Each helper is a short session of its own on the model of
the agent that asked, for at most seven minutes. It sees the task, the plan and its question, never
the conversation. It can read the catalog and search the web, and it reports what it found, what
that rests on and what stays uncertain. It changes nothing, speaks to nobody else, and asks no
helpers of its own. Its use counts on that model's plan, or toward the conversation's spending
limit.

A page a helper names is kept as its source only when a search or a page read in the conversation
returned it. What helpers find is evidence for the agent that asked: it says in its reply what it
used and what it set aside.

While they work, each has a line under the agent's name saying what it does now. Afterwards the
agent's message has one folded line, "Asked 2 helpers", which opens to each one's question, finding
and sources. Stopping the agent stops its helpers (`harness/haskap_agents/helpers.py`).

Every agent in a chat also searches the web and reads pages itself, and can have a cited report
made ([Web research](research.md#research-in-a-conversation)). An agent of your own does only when
it has **Web access**, and its helpers neither without it.

### How an agent looks

Each agent has a **mark**: its first letter in a ring of its own color, beside its messages, on
the **In this chat** button at the top, on its card in **Agents & workflows** and on its tile in a voice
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

1. Open **Agents & workflows**.
2. Select **View agent** on the agent's card.
3. Reorder, add and remove models in its list. **Add a model** opens the same menu as the model
   picker under the message box. A model Haskap cannot use is dimmed, with the reason in its
   tooltip.

Haskap's model is the same choice as the model picker under the message box: changing one
changes the other. A built-in guest starts with a default list built from your connected plans
and local models (never a pay-per-use model); once you change it, **Use the default list**
puts it back.

### Backups

Without Spread models, an agent uses the first model of its list that is available; the later
ones are its backups. Haskap never replaces a saved choice: a model whose connection is later
disconnected, at a limit or withdrawn stays in the list and is skipped while it cannot be used.
Saving a profile authorizes no spending ([billing-and-limits.md](../models/billing-and-limits.md)).

When a model declines to answer in a conversation, a quiet line says so. If it says it is not able
to, the next model on that agent's list answers. If it declines under its safety rules, one model
of one other family is asked, once, with the same message; if that one does not answer either,
Haskap asks no other and tells you. The agent stays on the model you chose
(`harness/haskap_agents/declined.py`). Runs follow the same rules
([entries.md](entries.md#when-a-model-does-not-do-a-step)).

### Spread models

The steps of a plan run on the model you picked. To run them on models of other families, turn
on **Spread models** on the plan's card: it is off until you do, and is for that plan only.
Haskap's reviews then use models of other families too. You can also ask for it in the chat.

For the agents in a conversation, turn on **Spread models** under **In this chat**, the button at
the top. It is off until you do, and is for that chat only. With it on, each agent but Haskap
takes the first model of its list (then of the other connected plans and local models) whose model
family no other agent in the conversation uses now, and the list there shows the models they
moved to (`harness/haskap_agents/spread.py`).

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

1. On **Agents & workflows**, select **New agent**. A conversation with Haskap opens.
2. Describe the agent. Haskap asks what it needs, then proposes it: its name, description,
   purpose, instructions and tools. Ask for a change in the conversation, and it proposes it
   again.
3. Select **Save agent**. The agent gets a card on Agents & workflows.

In any conversation you can also just ask Haskap to save something: one card says whether it becomes an
agent or a workflow, and why. With the [Experiments](experiments.md) on, it can become a
[custom entry](custom_entries.md) too.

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

With the [Experiments](experiments.md) on, an agent can also have
[custom entries](custom_entries.md) of yours as tools ("give it my CSV script").
It calls them itself, in a conversation and in a workflow step; each call runs in the entry's own
sandbox, with the accounts you connected for that entry. While the Experiments are off, an agent with one
says that it is missing, and does not answer or run without it.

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
