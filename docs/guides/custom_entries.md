# Custom entries

A custom entry is a tool of your own that Haskap can use like a [catalog entry](entries.md): in plans,
in chats and by your saved agents. It is a program, a service or an MCP server, in any language. It can
do everything a built-in entry can, under the same controls. It has a folder of its own, apart from the
built-in catalog, and is always shown as custom, with who made it.

Custom entries are one of Haskap's [Experiments](experiments.md), with Crews and voice calls: they show
only once the Experiments are turned on, in **Settings > System > Experiments**.

## When to make one

Make one when the same job comes back and should be done the same way each time: "Rename my scans by date
and client", "Check every export for missing columns". It is made and checked once; after that it does the
job the same way every time, and any agent or plan can use it.

For anything else, ask in a chat and let an agent do it. A job you need once is done sooner that way, and
a job that needs judgement each time is better left to an agent, which can be [saved](agents.md) too. When
a job sounds like a one-off, Haskap says so and offers to do it in the chat instead. You can still have
the entry: say so, and Haskap makes it.

## Entry, agent or workflow?

One question tells them apart: **without a model, is there still something that runs?**

| What you have | It is saved as |
| --- | --- |
| Instructions for a model: "review the way I do", "lead these agents" | a [saved agent](agents.md) |
| Steps in a fixed order to repeat | a [saved workflow](workflows.md) |
| A program that runs by itself: a script, a service, an MCP server | a custom entry |
| Instructions and a program | a saved agent that has the program, a custom entry, as its tool |

You do not have to choose. Ask in the chat to save something, in your own words, and one card says what it
will be saved as and why, with its name. You can change both on the card; when it cannot be one of the
three, the card says why. **Save** keeps it where that kind is always kept, and after **Not now** the card
does not come back. Haskap suggests saving only when you ask, or when a run you kept made a program that
nothing in the catalog covers.

The program of an agent is used by that agent alone, unless you choose **Plans and other agents can use the
program too** on the card, or later ask Haskap in the chat to let others use it.

## Making one

When a plan has a step nothing in the catalog fits, a coding agent does that step, as before. Once the
run ended well and you kept its result, and the result is a program that can be used again, one card in
the chat offers to save it as a custom entry, or **Not now**. You can also:

- choose **New entry** in the Catalog, under **Custom**. It opens a chat where Haskap asks what the entry
  should do. Give it a folder on this computer, a public GitHub repository, or only an idea;
- ask in any chat: "add my script in ~/tools/rename to the catalog", "make me a tool that checks
  every export for missing columns, and keep it".

If something in the catalog already does it, Haskap says so and offers that instead; you can still have
your own. Then one card shows the name, what it does, what it is made from, and which agent and model make
it. Nothing is made, and nothing of the folder or repository is read, before you choose **Start**. From an
idea, the agent writes the program first; everything after that is the same.

A folder is refused when it is your home folder, or holds Haskap's own data or saved keys. Files that
usually hold secrets, and links, are left out of the copy the agent works on.

The card names the agent and the model that make it; **Other agent or model** changes them
(Claude Code, Codex, or an agent you saved). The making is a normal
run: you can watch it and stop it, and your usual spending limit for a run applies. The agent gets a kit
with the exact contract, written from the code Haskap itself uses to check it, a small worked example
(`harness/custom_entries/example/word-count`), and what will be checked.

## What Haskap checks

Haskap runs these itself; what the agent says about them counts for nothing.

1. Only the allowed files are there, and none holds what looks like a secret.
2. The manifest is valid, and its name is not a built-in entry's or close to one.
3. What it needs installs, every package and download by its hash. What must be built from its own
   source is built in a sandbox.
4. Its own tests pass in the sandbox, with no network.
5. Its MCP servers start and have the tools the manifest names.
6. Each entry point runs in the sandbox on its own small sample, and really makes the outputs it
   declares. One that needs an account you have not connected yet is not tried: the entry says so, and
   Haskap tries it by itself once you connect it.

What fails goes back to the agent with the exact reason, three times at most. After that the card says plainly
what is wrong, and nothing is put in your folder.

When everything passes, the card shows what it can access. It is used only after you choose **Add**.

## Its folder

All of them are in `haskap-custom-entries` in your home folder:

```text
haskap-custom-entries/
  word-count/
    README.md             what it does, how to use it, what it may access
    tool/                 the program
    adapter/
      manifest.yaml       what it takes, makes and may access
      runner.py           how Haskap starts it (the same contract as a built-in adapter)
      requirements.lock   its Python packages, pinned by hash (package-lock.json for Node)
    tests/                its own tests, and a sample for each entry point
```

**Open folder** in the Catalog shows it (**Show their files**, in the arrow beside **New entry**, shows all
of them), only in a browser on the computer Haskap runs on. Haskap's own
records (what you approved, its hash, where it came from, a copy of the last versions) are in Haskap's
private data, not in this folder. Nothing of a custom entry is written into Haskap's own folders, and the
built-in catalog never reads this one.

**What you approved is what runs.** Your approval is for the hash of the whole folder, and Haskap runs
its own copy of that version. What happens when a file changes depends on whose entry it is:

- One **you made here** goes on working as it was while you edit it. A few moments after your last
  change Haskap checks the new version by itself and uses it once it passes. It asks you only when the
  new version can access more than the one before, and then shows what.
- One **you were sent**, or that you put in the folder by hand, waits as "Changed since you approved it"
  after any change. **See what changed** shows the difference and **Approve this version** accepts it.

A folder you put there yourself is listed as "Not approved yet", and nothing else is done with it until
you approve it.

**Update** has an agent change it; the new version goes through the same checks, and waits for you when it
can access more.
**Remove** asks first, then moves the folder to Trash, or leaves it where it is.

## Turning them off

Turning the Experiments off hides custom entries and stops their use. It changes nothing of yours: the
folders, what you approved, the accounts you connected and what is in Trash all stay, and are back at once
when you turn the Experiments on again.

- A run that is already going finishes with them.
- A saved agent or workflow that uses one shows that step as missing, with the reason. It does not run
  without it.
- A service of a custom entry stops, and starts again when you turn them on.
- You can still save agents and workflows by asking in a chat.

## What it can do

The same as a built-in entry, each said in its manifest and shown to you before you add it:

| | |
|---|---|
| Accounts and keys | Any account Haskap knows, and ones of its own (a name, what it is for, which variables it reads). You connect them in the entry's **Setup**. A run gets only the ones it declared and you connected. They are never in its folder and never sent when you share it. |
| Internet and network | The hosts it names, web search and the open web through Haskap, ports of this computer, servers its accounts or its task name, and your own app's address. |
| What it keeps between runs | A folder of its own. In an entry with an account, each project has its own of it, so that a run on a project you do not trust cannot say where a run on another sends your key. An entry can name folders that all projects share (a downloaded model, a cache) with `sandbox.shared_home`, or say that all of it is shared (`"."`). A run on any project can then change what is shared for all the others. The entry says which it is before you add it. What an entry kept before each project had its own is copied to a project only when Haskap's records name no run of the entry on another one, and to runs without a project only when they name none on any. Otherwise it begins with nothing, and **Use it here** in the entry's Setup, under what it keeps, gives it to that project after all. |
| Risk | Worked out by the rules built-in entries follow, Low included. |
| Where it runs | This computer, a machine, a VM, a container, with a GPU, a display or a browser. A teammate's Haskap in a [crew](crews.md) runs a step of it when they have added the same version. |
| Language | Python of any version Haskap installs, Node, a program its project publishes, Go, Rust, C and others built from source, containers, and MCP servers. |
| How it is used | A step of a plan or a saved workflow, a check, a tool the agents in a chat call, and a tool of a saved agent. The tools of its MCP servers can be called with or without an agent. |
| A run with keys saved for runs | As for a built-in entry. |

What stays the same for every entry, custom or not: it runs in the sandbox, with your spending limits, the
risky-command check, the checks on its result and your approval of what it made.

Some things Haskap does itself, so a manifest cannot say them: its id, its pin (the folder's hash), its
place in the Catalog, and the controls above. A Claude plan's own sign-in is given to Claude Code alone;
an entry that calls a model on that plan does so through Haskap.

Its adapter code (`runner.py` and the rest) is somebody's code too, so Haskap never loads it into itself:
it calls it in a helper in the sandbox with no network, and checks the answer like any untrusted input. If
the sandbox cannot be set up, the run does not start.

Its name, summary, readme and tool descriptions are its maker's words: Haskap's
planner is told so, and gets them apart from Haskap's own fields. It is told only about entries you
approved and that passed.

Custom entries need the sandbox Haskap uses for catalog entries. On a computer where it does not start, a
custom entry does not run, and Haskap says why. Building one from its own source needs Linux.

## Sharing

**Share** in the Catalog sends one to the other people of a [crew](crews.md), or saves it as one file
(`.haskap-entry`) that somebody else opens with **Add one someone sent you**, in the arrow beside **New
entry**. Only the folder's files are sent. Haskap
shows them first, and sends nothing while one holds what looks like a secret or names a folder of your
computer.

One you were sent waits, in the crew's chat and in the Catalog, with who sent it and what it can access.
Until you choose **Add and check it**, nothing of it is run, installed or imported, it is not in your
folder, and Haskap's planner does not know of it. Haskap then checks it here again: that it passed on the
sender's computer is not even part of the file.

## For contributors

The code is in `harness/custom_entries/`:

- `manifest.py`: what a custom manifest may hold, and why the rest is refused
- `harness/entries/project_homes.py`: what an entry keeps between runs, apart for each project
- `folder.py`, `store.py`: the folder, its hash, approvals, versions, Trash
- `confined.py` and `adapters/_shared/injail/custom_runner.py`: the runner's helper, and the check of its answer
- `kit.py`, `making.py`, `checking.py`: the kit, the runs that make and check one, the checks
- `accounts.py`: the accounts an entry declares of its own
- `locks.py`, `steps.py`: its locks, written by Haskap, and its build steps, each in a sandbox
- `tools.py`, with `harness/host/given_tools.py` and `harness/haskap_agents/entry_tools.py`: an entry as a
  tool of a saved agent and of the agents in a chat
- `archive.py`, `sharing.py` and `harness/crews/entries.py`: the file, and sending it
- `registry.py`: the only way the rest of Haskap gets a custom entry (`harness.entries.registry.get`), and
  where the Experiments switch is asked (`on()`). Off hides entries and refuses to run them; it never
  changes how one is confined, approved or given an account

`harness.entries.registry.entries()` stays the built-in catalog alone. Code that should also know custom
entries asks `custom_entries.registry` for them. The tests are in `tests/custom_entries/`: the safety
rules in `test_safety.py`, what an entry can do in `test_abilities.py`, and that every entry of the catalog
could be a custom one in `test_custom_manifest.py`. What the switch does is in
`test_custom_entries_off.py`.
